"""AWS Lambda entrypoint wrapping the ExpensePipeline."""

import argparse
import json
import re
from pathlib import Path
from typing import Any

from expense_ai.pipeline import VALID_PIPELINE_MODES, run_expense_pipeline

_FOUR_DIGIT_YEAR_RE = re.compile(r"^\d{4}$")


def _parse_year(raw_year: Any) -> str | None:
    if raw_year is None:
        return None
    if isinstance(raw_year, bool):
        raise ValueError("'year' must be a 4-digit year string (e.g. '2025').")
    if isinstance(raw_year, int):
        text = str(raw_year)
    elif isinstance(raw_year, str):
        text = raw_year.strip()
    else:
        raise ValueError("'year' must be a 4-digit year string (e.g. '2025').")
    if not _FOUR_DIGIT_YEAR_RE.fullmatch(text):
        raise ValueError("'year' must be a 4-digit year string (e.g. '2025').")
    return text


def _parse_event_options(
    event: dict[str, Any] | None,
) -> tuple[str, str | None, float, str | None, bool]:
    """Validate and extract `(mode, pdf_name, confidence_threshold, year, enable_ai_images)`."""
    if not isinstance(event, dict):
        return "calculate", None, 0.80, None, False

    raw_mode = event.get("mode")
    if raw_mode is None:
        mode = "calculate"
    elif isinstance(raw_mode, str) and raw_mode.strip().lower() in VALID_PIPELINE_MODES:
        mode = raw_mode.strip().lower()
    else:
        raise ValueError(
            f"Invalid 'mode' value {raw_mode!r}. Expected one of: {', '.join(VALID_PIPELINE_MODES)}."
        )

    pdf_override: str | None = None
    has_pdf = "pdf" in event or "pdf_name" in event
    if has_pdf:
        raw_pdf = event.get("pdf") if "pdf" in event else event.get("pdf_name")
        if raw_pdf is not None:
            if not isinstance(raw_pdf, str) or not raw_pdf.strip():
                raise ValueError("'pdf' must be a non-empty string.")
            pdf_override = raw_pdf.strip()

    raw_threshold = event.get("confidence_threshold")
    if raw_threshold is None:
        confidence_threshold = 0.80
    elif isinstance(raw_threshold, bool) or not isinstance(raw_threshold, int | float):
        raise ValueError("'confidence_threshold' must be a number between 0.0 and 1.0.")
    else:
        confidence_threshold = float(raw_threshold)
        if not (0.0 <= confidence_threshold <= 1.0):
            raise ValueError("'confidence_threshold' must be a number between 0.0 and 1.0.")

    year = _parse_year(event.get("year"))

    has_ai_flag = "enable_ai_images" in event or "ai_visuals" in event
    enable_ai_images = False
    if has_ai_flag:
        raw_ai = (
            event.get("enable_ai_images")
            if "enable_ai_images" in event
            else event.get("ai_visuals")
        )
        if raw_ai is not None:
            if not isinstance(raw_ai, bool):
                raise ValueError("'enable_ai_images' must be a boolean.")
            enable_ai_images = raw_ai

    if mode in {"analyze", "visualize"} and pdf_override is not None:
        raise ValueError(f"'pdf' cannot be used when mode is '{mode}'.")

    return mode, pdf_override, confidence_threshold, year, enable_ai_images


def lambda_handler(
    event: dict[str, Any] | None = None,
    context: Any | None = None,
) -> dict[str, Any]:
    """AWS Lambda handler supporting `calculate`, `analyze`, and `visualize` modes.

    Accepted event fields:
    - `mode`: `"calculate"` (default), `"analyze"`, or `"visualize"`
    - `pdf` / `pdf_name`: optional single-statement PDF override (calculate mode only)
    - `confidence_threshold`: optional float in `[0.0, 1.0]` (analyze/visualize modes, default `0.80`)
    - `year`: optional 4-digit year string (visualize mode)
    - `enable_ai_images` / `ai_visuals`: optional bool (visualize mode, default `False`)
    """
    mode, pdf_override, confidence_threshold, year, enable_ai_images = _parse_event_options(event)
    return run_expense_pipeline(
        mode=mode,
        pdf_name=pdf_override,
        confidence_threshold=confidence_threshold,
        year=year,
        enable_ai_images=enable_ai_images,
    )


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m handlers.lambda_handler",
        description="Invoke the AWS Lambda handler locally with an optional JSON event.",
    )
    parser.add_argument(
        "event_json",
        nargs="?",
        default=None,
        help='Optional JSON object string for the Lambda event (e.g. \'{"mode": "analyze"}\').',
    )
    parser.add_argument(
        "--event",
        default=None,
        help='JSON object string for the Lambda event (e.g. \'{"mode": "analyze"}\').',
    )
    parser.add_argument(
        "--event-file",
        default=None,
        help="Path to a JSON file containing the Lambda event object.",
    )
    parser.add_argument(
        "--mode",
        choices=VALID_PIPELINE_MODES,
        default=None,
        help="Override event['mode'].",
    )
    parser.add_argument(
        "--pdf",
        default=None,
        help="Override event['pdf'].",
    )
    parser.add_argument(
        "--confidence-threshold",
        type=float,
        default=None,
        help="Override event['confidence_threshold'].",
    )
    parser.add_argument(
        "--year",
        default=None,
        help="Override event['year'] (visualize mode).",
    )
    parser.add_argument(
        "--ai-visuals",
        action="store_true",
        help="Set event['enable_ai_images'] = True (visualize mode).",
    )
    return parser


def main(argv: list[str] | None = None) -> dict[str, Any]:
    """Parse CLI arguments into a Lambda event dict, invoke `lambda_handler`, and print JSON."""
    parser = _build_cli_parser()
    args = parser.parse_args(argv)

    provided_sources = sum(
        source is not None for source in (args.event_json, args.event, args.event_file)
    )
    if provided_sources > 1:
        parser.error("Specify at most one of positional event_json, --event, or --event-file.")

    raw_event_text: str | None = None
    if args.event_file is not None:
        raw_event_text = Path(args.event_file).read_text(encoding="utf-8")
    elif args.event is not None:
        raw_event_text = args.event
    elif args.event_json is not None:
        raw_event_text = args.event_json

    if raw_event_text is not None:
        try:
            parsed = json.loads(raw_event_text)
        except json.JSONDecodeError as exc:
            parser.error(f"Invalid JSON event: {exc}")
        if not isinstance(parsed, dict):
            parser.error("Lambda event JSON must be an object.")
        event: dict[str, Any] = parsed
    else:
        event = {}

    if args.mode is not None:
        event["mode"] = args.mode
    if args.pdf is not None:
        event["pdf"] = args.pdf
    if args.confidence_threshold is not None:
        event["confidence_threshold"] = args.confidence_threshold
    if args.year is not None:
        event["year"] = args.year
    if args.ai_visuals:
        event["enable_ai_images"] = True

    result = lambda_handler(event)
    print(json.dumps(result, indent=2))
    return result


if __name__ == "__main__":
    main()
