"""PDF text extraction utilities."""

import logging
import re
from pathlib import Path
from typing import Any

from pypdf import PageObject, PdfReader

logging.getLogger("pypdf").setLevel(logging.CRITICAL)

REDACTED_ACCOUNT_ID = "[REDACTED_ACCOUNT_ID]"

_ACCOUNT_ID_LABEL_PATTERN = re.compile(
    r"(?i)(\b(?:account|acct\.?)\s*(?:(?:number|num\.?|no\.?|id|#)\s*[:#]?|:)\s*)"
    r"([Xx*•#]*\d[\d \t-]{2,23}\d)"
)


def redact_account_ids(text: str, replacement: str = REDACTED_ACCOUNT_ID) -> str:
    """Redact bank account IDs/numbers from extracted statement text before LLM calls."""
    variants: set[str] = set()
    for match in _ACCOUNT_ID_LABEL_PATTERN.finditer(text):
        raw = match.group(2).strip()
        if not raw:
            continue
        variants.add(raw)
        digits = re.sub(r"\D", "", raw)
        if len(digits) >= 6:
            variants.add(digits)
            stripped = digits.lstrip("0")
            if len(stripped) >= 6:
                variants.add(stripped)

    if not variants:
        return text

    redacted = _ACCOUNT_ID_LABEL_PATTERN.sub(
        lambda m: f"{m.group(1)}{replacement}",
        text,
    )
    for variant in sorted(variants, key=len, reverse=True):
        escaped = re.escape(variant)
        prefix = r"(?<!\d)" if variant[0].isdigit() else ""
        suffix = r"(?!\d)" if variant[-1].isdigit() else ""
        redacted = re.sub(f"{prefix}{escaped}{suffix}", lambda _: replacement, redacted)
    return redacted


def _extract_page_text_in_reading_order(
    page: PageObject, line_tolerance: float = 2.0
) -> str:
    """Extract text fragments from a PDF page sorted top-to-bottom, left-to-right."""
    items: list[tuple[float, float, str]] = []

    def visitor(
        text: str,
        _cm: list[float],
        tm: list[float],
        _font_dict: dict[str, Any] | None,
        _font_size: float,
    ) -> None:
        if text and text.strip():
            x, y = float(tm[4]), float(tm[5])
            items.append((round(-y, 1), round(x, 1), text.strip()))

    page.extract_text(visitor_text=visitor)
    if not items:
        return page.extract_text() or ""

    items.sort(key=lambda item: (item[0], item[1]))

    # Group fragments into visual lines by vertical proximity, then order each line
    # left-to-right. Sorting by x *within* a line matters because fragments on the same
    # visual line can have slightly different baselines (mixed fonts, bold amounts).
    grouped_lines: list[list[tuple[float, str]]] = []
    current_y: float | None = None

    for y, x, text in items:
        if current_y is None or abs(y - current_y) > line_tolerance:
            grouped_lines.append([(x, text)])
            current_y = y
        else:
            grouped_lines[-1].append((x, text))

    lines = [
        " ".join(text for _x, text in sorted(fragments, key=lambda frag: frag[0]))
        for fragments in grouped_lines
    ]
    return "\n".join(lines)


def extract_text_from_pdf(pdf_path: str | Path) -> str:
    """Extract text from all pages of a PDF file separated by page break markers."""
    reader = PdfReader(str(pdf_path))
    pages = [_extract_page_text_in_reading_order(page) for page in reader.pages]
    # pages = [page.extract_text().strip() for page in reader.pages]
    return "\r\n--- Page Break ---\r\n".join(pages)

