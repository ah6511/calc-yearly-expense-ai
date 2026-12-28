"""GCP Cloud Run Functions entrypoints wrapping the ExpensePipeline."""

import logging
from collections.abc import Callable
from typing import Any, TypeVar, cast

from expense_ai import config as expense_config
from expense_ai import pipeline as expense_pipeline
from expense_ai.logging_config import configure_logging

logger = logging.getLogger(__name__)

F = TypeVar("F", bound=Callable[..., Any])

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


def _extract_pdf_override(
    request: Any,
) -> tuple[str | None, tuple[dict[str, str], int] | None]:
    """Parse optional `pdf` / `pdf_name` override from HTTP query params or JSON body."""
    method = getattr(request, "method", None)
    if isinstance(method, str) and method.upper() not in {"GET", "POST"}:
        return None, ({"error": f"Method '{method}' not allowed. Use GET or POST."}, 405)

    args = getattr(request, "args", None)
    query_pdf: Any = None
    if args is not None:
        if "pdf" in args:
            query_pdf = args.get("pdf")
        elif "pdf_name" in args:
            query_pdf = args.get("pdf_name")
    if query_pdf is not None and (not isinstance(query_pdf, str) or not query_pdf.strip()):
        return None, ({"error": "'pdf' query parameter must be a non-empty string."}, 400)

    body_pdf: str | None = None
    get_data = getattr(request, "get_data", None)
    raw_body = get_data(as_text=True) if callable(get_data) else ""
    if isinstance(raw_body, str) and raw_body.strip():
        get_json = getattr(request, "get_json", None)
        body = get_json(silent=True) if callable(get_json) else None
        if not isinstance(body, dict):
            return None, ({"error": "Request body must be a valid JSON object."}, 400)
        raw_pdf = body.get("pdf") if "pdf" in body else body.get("pdf_name")
        if raw_pdf is not None:
            if not isinstance(raw_pdf, str) or not raw_pdf.strip():
                return None, ({"error": "'pdf' must be a non-empty string."}, 400)
            body_pdf = raw_pdf.strip()

    resolved = body_pdf or (query_pdf.strip() if isinstance(query_pdf, str) else None)
    return resolved, None


@_http_decorator
def cloud_run_handler(request: Any | None = None) -> tuple[dict[str, Any], int]:
    """GCP Cloud Run HTTP function supporting single-file and full-year batch modes.

    Accepts GET or POST requests. Pass an optional `pdf` (or `pdf_name`) parameter via
    JSON body or query string to process a single statement; otherwise falls back to
    `SINGLE_FILE_MODE` or full-year batch processing from application settings.
    """
    pdf_override: str | None = None
    if request is not None:
        pdf_override, error_response = _extract_pdf_override(request)
        if error_response is not None:
            return error_response

    result = expense_pipeline.run_expense_pipeline(pdf_name=pdf_override)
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


if __name__ == "__main__":
    cloud_run_handler()
