"""AWS Lambda entrypoint wrapping the ExpensePipeline."""

from typing import Any

from expense_ai.pipeline import run_expense_pipeline


def lambda_handler(
    event: dict[str, Any] | None = None,
    context: Any | None = None,
) -> dict[str, Any]:
    """AWS Lambda handler supporting single-file and full-year batch modes."""
    pdf_override: str | None = None
    if isinstance(event, dict):
        raw_pdf = event.get("pdf") or event.get("pdf_name")
        if isinstance(raw_pdf, str) and raw_pdf.strip():
            pdf_override = raw_pdf.strip()
    return run_expense_pipeline(pdf_name=pdf_override)


if __name__ == "__main__":
    lambda_handler()
