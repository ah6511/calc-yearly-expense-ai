"""GCP Cloud Run Functions entrypoints wrapping the ExpensePipeline."""

import argparse
import json
import logging
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar, cast

from expense_ai import config as expense_config
from expense_ai import pipeline as expense_pipeline
from expense_ai.logging_config import configure_logging
from expense_ai.pipeline import VALID_PIPELINE_MODES

logger = logging.getLogger(__name__)

F = TypeVar("F", bound=Callable[..., Any])
_FOUR_DIGIT_YEAR_RE = re.compile(r"^\d{4}$")
VALID_VISUAL_REPORTS: tuple[str, ...] = ("broadsheet", "dashboard")
VALID_RESPONSE_FORMATS: tuple[str, ...] = ("html", "json")

_functions_framework: Any
try:
    import functions_framework as _functions_framework
except ModuleNotFoundError:  # pragma: no cover - allows importing handlers without gcp extra
    _functions_framework = None


def _http_decorator(func: F) -> F:
    if _functions_framework is not None:
        return cast(F, _functions_framework.http(func))
    return func


def _cloud_event_decorator(func: F) -> F:
    if _functions_framework is not None:
        return cast(F, _functions_framework.cloud_event(func))
    return func


class _LocalHTTPRequest:
    """Minimal request adapter matching the surface used by `_extract_request_options`."""

    def __init__(
        self,
        *,
        method: str = "POST",
        args: dict[str, str] | None = None,
        raw_body: str = "",
    ) -> None:
        self.method = method
        self.args = args or {}
        self._raw_body = raw_body

    def get_data(self, as_text: bool = False) -> str | bytes:
        return self._raw_body if as_text else self._raw_body.encode("utf-8")

    def get_json(self, silent: bool = False) -> Any:
        if not self._raw_body.strip():
            return None
        try:
            return json.loads(self._raw_body)
        except json.JSONDecodeError:
            if silent:
                return None
            raise


def _parse_threshold_value(raw: Any, source_label: str) -> tuple[float | None, str | None]:
    if isinstance(raw, bool):
        return None, f"'{source_label}' must be a number between 0.0 and 1.0."
    if isinstance(raw, int | float):
        val = float(raw)
    elif isinstance(raw, str) and raw.strip():
        try:
            val = float(raw.strip())
        except ValueError:
            return None, f"'{source_label}' must be a number between 0.0 and 1.0."
    else:
        return None, f"'{source_label}' must be a number between 0.0 and 1.0."
    if not (0.0 <= val <= 1.0):
        return None, f"'{source_label}' must be a number between 0.0 and 1.0."
    return val, None


def _parse_year_value(raw: Any, source_label: str) -> tuple[str | None, str | None]:
    if isinstance(raw, bool):
        return None, f"'{source_label}' must be a 4-digit year string (e.g. '2025')."
    if isinstance(raw, int):
        text = str(raw)
    elif isinstance(raw, str):
        text = raw.strip()
    else:
        return None, f"'{source_label}' must be a 4-digit year string (e.g. '2025')."
    if not _FOUR_DIGIT_YEAR_RE.fullmatch(text):
        return None, f"'{source_label}' must be a 4-digit year string (e.g. '2025')."
    return text, None


def _parse_bool_value(
    raw: Any,
    source_label: str,
    *,
    allow_string: bool,
) -> tuple[bool | None, str | None]:
    if isinstance(raw, bool):
        return raw, None
    if allow_string and isinstance(raw, str):
        normalized = raw.strip().lower()
        if normalized in {"true", "1", "yes"}:
            return True, None
        if normalized in {"false", "0", "no"}:
            return False, None
    return None, f"'{source_label}' must be a boolean."


def _parse_choice_value(
    raw: Any,
    source_label: str,
    allowed: tuple[str, ...],
) -> tuple[str | None, str | None]:
    if not isinstance(raw, str) or raw.strip().lower() not in allowed:
        return None, f"'{source_label}' must be one of: {', '.join(allowed)}."
    return raw.strip().lower(), None


def _extract_request_options(
    request: Any,
) -> tuple[str, str | None, float, str | None, bool, str, str, tuple[dict[str, str], int] | None]:
    """Parse pipeline, analytics, and visual response options from an HTTP request."""
    def _err(message: str, status: int = 400) -> tuple[
        str, str | None, float, str | None, bool, str, str, tuple[dict[str, str], int]
    ]:
        return "calculate", None, 0.80, None, False, "json", "broadsheet", ({"error": message}, status)

    method = getattr(request, "method", None)
    if isinstance(method, str) and method.upper() not in {"GET", "POST"}:
        return _err(f"Method '{method}' not allowed. Use GET or POST.", 405)

    args = getattr(request, "args", None)
    query_mode: str | None = None
    query_pdf: str | None = None
    query_threshold: float | None = None
    query_year: str | None = None
    query_ai_images: bool | None = None
    query_format: str | None = None
    query_report: str | None = None

    if args is not None:
        if "mode" in args:
            parsed_qmode, qmode_err = _parse_choice_value(
                args.get("mode"), "mode query parameter", VALID_PIPELINE_MODES
            )
            if qmode_err is not None:
                return _err(qmode_err)
            query_mode = parsed_qmode

        raw_qpdf: Any = None
        if "pdf" in args:
            raw_qpdf = args.get("pdf")
        elif "pdf_name" in args:
            raw_qpdf = args.get("pdf_name")
        if raw_qpdf is not None:
            if not isinstance(raw_qpdf, str) or not raw_qpdf.strip():
                return _err("'pdf' query parameter must be a non-empty string.")
            query_pdf = raw_qpdf.strip()

        if "confidence_threshold" in args:
            parsed_qth, qth_err = _parse_threshold_value(
                args.get("confidence_threshold"), "confidence_threshold"
            )
            if qth_err is not None:
                return _err(qth_err)
            query_threshold = parsed_qth

        if "year" in args:
            parsed_qyr, qyr_err = _parse_year_value(args.get("year"), "year")
            if qyr_err is not None:
                return _err(qyr_err)
            query_year = parsed_qyr

        if "enable_ai_images" in args or "ai_visuals" in args:
            raw_qai = (
                args.get("enable_ai_images")
                if "enable_ai_images" in args
                else args.get("ai_visuals")
            )
            parsed_qai, qai_err = _parse_bool_value(
                raw_qai, "enable_ai_images", allow_string=True
            )
            if qai_err is not None:
                return _err(qai_err)
            query_ai_images = parsed_qai

        if "format" in args:
            parsed_qfmt, qfmt_err = _parse_choice_value(
                args.get("format"), "format query parameter", VALID_RESPONSE_FORMATS
            )
            if qfmt_err is not None:
                return _err(qfmt_err)
            query_format = parsed_qfmt

        if "report" in args:
            parsed_qrep, qrep_err = _parse_choice_value(
                args.get("report"), "report query parameter", VALID_VISUAL_REPORTS
            )
            if qrep_err is not None:
                return _err(qrep_err)
            query_report = parsed_qrep

    body_mode: str | None = None
    body_pdf: str | None = None
    body_threshold: float | None = None
    body_year: str | None = None
    body_ai_images: bool | None = None
    body_format: str | None = None
    body_report: str | None = None

    get_data = getattr(request, "get_data", None)
    raw_body = get_data(as_text=True) if callable(get_data) else ""
    if isinstance(raw_body, str) and raw_body.strip():
        get_json = getattr(request, "get_json", None)
        body = get_json(silent=True) if callable(get_json) else None
        if not isinstance(body, dict):
            return _err("Request body must be a valid JSON object.")

        if "mode" in body and body["mode"] is not None:
            parsed_bmode, bmode_err = _parse_choice_value(
                body["mode"], "mode", VALID_PIPELINE_MODES
            )
            if bmode_err is not None:
                return _err(bmode_err)
            body_mode = parsed_bmode

        if "pdf" in body or "pdf_name" in body:
            raw_bpdf = body.get("pdf") if "pdf" in body else body.get("pdf_name")
            if raw_bpdf is not None:
                if not isinstance(raw_bpdf, str) or not raw_bpdf.strip():
                    return _err("'pdf' must be a non-empty string.")
                body_pdf = raw_bpdf.strip()

        if "confidence_threshold" in body and body["confidence_threshold"] is not None:
            parsed_bth, bth_err = _parse_threshold_value(
                body["confidence_threshold"], "confidence_threshold"
            )
            if bth_err is not None:
                return _err(bth_err)
            body_threshold = parsed_bth

        if "year" in body and body["year"] is not None:
            parsed_byr, byr_err = _parse_year_value(body["year"], "year")
            if byr_err is not None:
                return _err(byr_err)
            body_year = parsed_byr

        if "enable_ai_images" in body or "ai_visuals" in body:
            raw_bai = (
                body.get("enable_ai_images")
                if "enable_ai_images" in body
                else body.get("ai_visuals")
            )
            if raw_bai is not None:
                parsed_bai, bai_err = _parse_bool_value(
                    raw_bai, "enable_ai_images", allow_string=False
                )
                if bai_err is not None:
                    return _err(bai_err)
                body_ai_images = parsed_bai

        if "format" in body and body["format"] is not None:
            parsed_bfmt, bfmt_err = _parse_choice_value(
                body["format"], "format", VALID_RESPONSE_FORMATS
            )
            if bfmt_err is not None:
                return _err(bfmt_err)
            body_format = parsed_bfmt

        if "report" in body and body["report"] is not None:
            parsed_brep, brep_err = _parse_choice_value(
                body["report"], "report", VALID_VISUAL_REPORTS
            )
            if brep_err is not None:
                return _err(brep_err)
            body_report = parsed_brep

    resolved_mode = body_mode or query_mode or "calculate"
    resolved_pdf = body_pdf or query_pdf
    resolved_threshold = (
        body_threshold
        if body_threshold is not None
        else (query_threshold if query_threshold is not None else 0.80)
    )
    resolved_year = body_year or query_year
    resolved_ai_images = (
        body_ai_images
        if body_ai_images is not None
        else (query_ai_images if query_ai_images is not None else False)
    )
    explicit_format = body_format or query_format
    explicit_report = body_report or query_report
    resolved_format = explicit_format or ("html" if resolved_mode == "visualize" else "json")
    resolved_report = explicit_report or "broadsheet"

    if resolved_mode in {"analyze", "visualize"} and resolved_pdf is not None:
        return (
            resolved_mode,
            resolved_pdf,
            resolved_threshold,
            resolved_year,
            resolved_ai_images,
            resolved_format,
            resolved_report,
            ({"error": f"'pdf' cannot be used when mode is '{resolved_mode}'."}, 400),
        )

    if resolved_mode != "visualize":
        if explicit_format == "html":
            return _err("'format=html' can only be used when mode is 'visualize'.")
        if explicit_report is not None:
            return _err("'report' can only be used when mode is 'visualize'.")

    return (
        resolved_mode,
        resolved_pdf,
        resolved_threshold,
        resolved_year,
        resolved_ai_images,
        resolved_format,
        resolved_report,
        None,
    )


@_http_decorator
def cloud_run_handler(
    request: Any | None = None,
) -> tuple[dict[str, Any], int] | tuple[str, int, dict[str, str]]:
    """GCP Cloud Run HTTP function supporting `calculate`, `analyze`, and `visualize` modes.

    Accepts GET or POST requests with optional parameters via JSON body (takes precedence)
    or query string:
    - `mode`: `"calculate"` (default), `"analyze"`, or `"visualize"`
    - `pdf` / `pdf_name`: optional single-statement PDF override (calculate mode only)
    - `confidence_threshold`: optional float in `[0.0, 1.0]` (analyze/visualize modes, default `0.80`)
    - `year`: optional 4-digit year string (visualize mode)
    - `enable_ai_images` / `ai_visuals`: optional bool (visualize mode, default `False`)
    - `format`: `"html"` (default for visualize mode) or `"json"` (default for calculate/analyze)
    - `report`: `"broadsheet"` (default) or `"dashboard"` (visualize mode only)
    """
    mode = "calculate"
    pdf_override: str | None = None
    confidence_threshold = 0.80
    year: str | None = None
    enable_ai_images = False
    response_format = "json"
    report = "broadsheet"

    if request is not None:
        (
            mode,
            pdf_override,
            confidence_threshold,
            year,
            enable_ai_images,
            response_format,
            report,
            error_response,
        ) = _extract_request_options(request)
        if error_response is not None:
            return error_response

    if mode == "visualize" and response_format == "html":
        result = expense_pipeline.run_expense_pipeline(
            mode=mode,
            pdf_name=pdf_override,
            confidence_threshold=confidence_threshold,
            year=year,
            enable_ai_images=enable_ai_images,
            include_html=True,
        )
        html_map = result.get("html")
        if not isinstance(html_map, dict) or not isinstance(html_map.get(report), str):
            return {"error": f"HTML report '{report}' was not generated."}, 500
        return html_map[report], 200, {"Content-Type": "text/html; charset=utf-8"}

    result = expense_pipeline.run_expense_pipeline(
        mode=mode,
        pdf_name=pdf_override,
        confidence_threshold=confidence_threshold,
        year=year,
        enable_ai_images=enable_ai_images,
    )
    return result, 200


@_cloud_event_decorator
def cloud_run_gcs_event_handler(cloud_event: Any) -> dict[str, Any]:
    """GCP Cloud Run CloudEvent function triggered on GCS object finalization.

    Processes newly uploaded `.pdf` objects under the configured `PDF_DIR` prefix
    and ignores non-PDF or output objects to prevent recursive trigger loops.
    """
    data = getattr(cloud_event, "data", None)
    if not isinstance(data, dict):
        raise ValueError("CloudEvent data must be a JSON object.")

    settings = expense_config.get_settings()
    configure_logging(settings.log_level)

    bucket_name = str(data.get("bucket") or "").strip()
    blob_name = str(data.get("name") or "").strip()

    configured_bucket = settings.resolved_gcs_bucket_name
    if configured_bucket and bucket_name and bucket_name != configured_bucket:
        logger.warning(
            "Ignoring GCS event for bucket '%s' (configured bucket is '%s').",
            bucket_name,
            configured_bucket,
        )
        return {
            "status": "ignored",
            "reason": "bucket_mismatch",
            "bucket": bucket_name,
            "object": blob_name,
        }

    pdf_prefix = settings.pdf_dir.strip("/")
    in_pdf_prefix = not pdf_prefix or blob_name.startswith(f"{pdf_prefix}/")
    if not blob_name or not in_pdf_prefix or not blob_name.lower().endswith(".pdf"):
        logger.info("Ignoring non-statement GCS object event: %s", blob_name)
        return {
            "status": "ignored",
            "reason": "not_statement_pdf",
            "object": blob_name,
        }

    return expense_pipeline.run_expense_pipeline(settings=settings, pdf_name=blob_name)


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m handlers.cloud_run_handler",
        description="Invoke the GCP Cloud Run HTTP handler locally with an optional JSON payload.",
    )
    parser.add_argument(
        "event_json",
        nargs="?",
        default=None,
        help='Optional JSON object string for the request payload (e.g. \'{"mode": "analyze"}\').',
    )
    parser.add_argument(
        "--event",
        "--body",
        dest="event",
        default=None,
        help='JSON object string for the request payload (e.g. \'{"mode": "analyze"}\').',
    )
    parser.add_argument(
        "--event-file",
        "--body-file",
        dest="event_file",
        default=None,
        help="Path to a JSON file containing the request payload object.",
    )
    parser.add_argument(
        "--method",
        choices=("GET", "POST"),
        default="POST",
        help="Simulated HTTP method (default: POST; GET passes fields as query params).",
    )
    parser.add_argument(
        "--mode",
        choices=VALID_PIPELINE_MODES,
        default=None,
        help="Override payload['mode'].",
    )
    parser.add_argument(
        "--pdf",
        default=None,
        help="Override payload['pdf'].",
    )
    parser.add_argument(
        "--confidence-threshold",
        type=float,
        default=None,
        help="Override payload['confidence_threshold'].",
    )
    parser.add_argument(
        "--year",
        default=None,
        help="Override payload['year'] (visualize mode).",
    )
    parser.add_argument(
        "--ai-visuals",
        action="store_true",
        help="Set payload['enable_ai_images'] = True (visualize mode).",
    )
    parser.add_argument(
        "--format",
        dest="response_format",
        choices=VALID_RESPONSE_FORMATS,
        default=None,
        help="Override payload['format'] ('html' default for visualize mode, 'json' otherwise).",
    )
    parser.add_argument(
        "--report",
        choices=VALID_VISUAL_REPORTS,
        default=None,
        help="Override payload['report'] ('broadsheet' or 'dashboard'; visualize mode only).",
    )
    return parser


def main(argv: list[str] | None = None) -> tuple[dict[str, Any] | str, int]:
    """Parse CLI arguments into a simulated HTTP request, invoke `cloud_run_handler`, and print output."""
    parser = _build_cli_parser()
    args = parser.parse_args(argv)

    provided_sources = sum(
        source is not None for source in (args.event_json, args.event, args.event_file)
    )
    if provided_sources > 1:
        parser.error("Specify at most one of positional event_json, --event/--body, or --event-file/--body-file.")

    raw_text: str | None = None
    if args.event_file is not None:
        raw_text = Path(args.event_file).read_text(encoding="utf-8")
    elif args.event is not None:
        raw_text = args.event
    elif args.event_json is not None:
        raw_text = args.event_json

    if raw_text is not None:
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            parser.error(f"Invalid JSON payload: {exc}")
        if not isinstance(parsed, dict):
            parser.error("Request payload JSON must be an object.")
        payload: dict[str, Any] = parsed
    else:
        payload = {}

    if args.mode is not None:
        payload["mode"] = args.mode
    if args.pdf is not None:
        payload["pdf"] = args.pdf
    if args.confidence_threshold is not None:
        payload["confidence_threshold"] = args.confidence_threshold
    if args.year is not None:
        payload["year"] = args.year
    if args.ai_visuals:
        payload["enable_ai_images"] = True
    if args.response_format is not None:
        payload["format"] = args.response_format
    if args.report is not None:
        payload["report"] = args.report

    if args.method == "GET":
        request = _LocalHTTPRequest(
            method="GET",
            args={k: str(v) for k, v in payload.items() if v is not None},
            raw_body="",
        )
    else:
        request = _LocalHTTPRequest(
            method="POST",
            args={},
            raw_body=json.dumps(payload) if payload else "",
        )

    response = cloud_run_handler(request)
    body: dict[str, Any] | str = response[0]
    status: int = response[1]
    if isinstance(body, str):
        print(body)
    else:
        print(json.dumps(body, indent=2))
    return body, status


if __name__ == "__main__":
    _, status_code = main()
    if status_code >= 400:
        sys.exit(1)
