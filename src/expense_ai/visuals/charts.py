"""Pure-Python SVG chart generators for Expense AI visual reports."""

import datetime
import html
import math
from collections import defaultdict
from typing import Any

from expense_ai.analytics.merchants import normalize_merchant
from expense_ai.models import CategorizedTransaction, ClassifiedRecord, ExpenseCategory

CATEGORY_COLORS: dict[str, str] = {
    ExpenseCategory.CREDIT_CARD_PAYMENT.value: "#2B5B84",
    ExpenseCategory.PROPERTY_TAX_PAYMENT.value: "#8C4A3E",
    ExpenseCategory.MORTGAGE_PAYMENT.value: "#3B7A57",
    ExpenseCategory.WITHDRAWAL.value: "#D17A22",
    ExpenseCategory.ZELLE_PAYMENT.value: "#6C5B7B",
    ExpenseCategory.UTILITY_PAYMENT.value: "#2A9D8F",
    ExpenseCategory.HOA_PAYMENT.value: "#7A8B5E",
    ExpenseCategory.COMMUNICATION_PAYMENT.value: "#C44536",
    ExpenseCategory.OTHER.value: "#64748B",
}
DEFAULT_COLOR = "#64748B"
EXCLUDED_COLOR = "#94A3B8"
KEPT_COLOR = "#1E3A5F"

_HEATMAP_RAMPS = ("#F1F5F9", "#FDE68A", "#F59E0B", "#EA580C", "#9A3412")
_MONTH_ABBR = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_FONT_STACK = "Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif"


def _esc(text: object) -> str:
    return html.escape(str(text), quote=True)


def _fmt_currency(value: float, *, compact: bool = False) -> str:
    sign = "-" if value < 0 else ""
    abs_val = abs(value)
    if compact:
        if abs_val >= 1_000_000:
            return f"{sign}${abs_val / 1_000_000:.1f}M"
        if abs_val >= 1_000:
            return f"{sign}${abs_val / 1_000:.1f}k"
        return f"{sign}${abs_val:,.0f}"
    return f"{sign}${abs_val:,.2f}"


def _truncate(text: str, max_len: int) -> str:
    if len(text) <= max_len:
        return text
    return f"{text[: max_len - 1].rstrip()}…"


def category_color(category: str) -> str:
    """Return consistent accessible hex color for a category label."""
    return CATEGORY_COLORS.get(category, DEFAULT_COLOR)


def _empty_svg(title: str, message: str, width: int = 1120, height: int = 320) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" font-family="{_FONT_STACK}">'
        f'<rect width="{width}" height="{height}" rx="16" fill="#FAF9F7" stroke="#E2E8F0"/>'
        f'<text x="{width // 2}" y="{height // 2 - 12}" text-anchor="middle" '
        f'font-size="20" font-weight="700" fill="#1E293B">{_esc(title)}</text>'
        f'<text x="{width // 2}" y="{height // 2 + 18}" text-anchor="middle" '
        f'font-size="14" fill="#64748B">{_esc(message)}</text>'
        f"</svg>"
    )


def _ribbon_path(
    x0: float,
    y0_top: float,
    y0_bot: float,
    x1: float,
    y1_top: float,
    y1_bot: float,
) -> str:
    cx = (x0 + x1) / 2.0
    return (
        f"M {x0:.1f} {y0_top:.1f} "
        f"C {cx:.1f} {y0_top:.1f}, {cx:.1f} {y1_top:.1f}, {x1:.1f} {y1_top:.1f} "
        f"L {x1:.1f} {y1_bot:.1f} "
        f"C {cx:.1f} {y1_bot:.1f}, {cx:.1f} {y0_bot:.1f}, {x0:.1f} {y0_bot:.1f} Z"
    )


def _layout_column(
    items: list[tuple[str, float, str]],
    *,
    y_top: float,
    height: float,
    gap: float,
) -> dict[str, tuple[float, float, float, str]]:
    """Return `{key: (y_start, y_end, value, color)}` stacked inside `[y_top, y_top+height]`."""
    if not items:
        return {}
    total_val = sum(v for _, v, _ in items)
    if total_val <= 0:
        return {}
    avail = max(height - gap * (len(items) - 1), 10.0)
    scale = avail / total_val
    layout: dict[str, tuple[float, float, float, str]] = {}
    y = y_top
    for key, val, color in items:
        h = max(val * scale, 2.0)
        layout[key] = (y, y + h, val, color)
        y += h + gap
    return layout


def render_cashflow_sankey_svg(
    transactions: list[CategorizedTransaction],
    audit_records: list[ClassifiedRecord] | None = None,
    *,
    year: str | None = None,
    aliases: dict[str, str] | None = None,
) -> str:
    """Render a 3-column cubic-Bézier cash-flow Sankey SVG."""
    filtered_txs = [
        tx for tx in transactions if year is None or (tx.iso_date or "").startswith(year)
    ]
    filtered_audit = [
        r
        for r in (audit_records or [])
        if r.excluded and (year is None or (r.iso_date or "").startswith(year))
    ]
    if not filtered_txs and not filtered_audit:
        return _empty_svg("Cash-Flow Sankey", "No transactions available for this selection.")

    cat_totals: dict[str, float] = defaultdict(float)
    merchant_totals: dict[str, float] = defaultdict(float)
    merchant_displays: dict[str, str] = {}
    cat_merchant: dict[tuple[str, str], float] = defaultdict(float)

    for tx in filtered_txs:
        norm = normalize_merchant(
            tx.description,
            statement_section=tx.statement_section,
            aliases=aliases,
        )
        cat_totals[tx.category] += tx.amount
        merchant_totals[norm.merchant_key] += tx.amount
        merchant_displays[norm.merchant_key] = norm.merchant_display
        cat_merchant[(tx.category, norm.merchant_key)] += tx.amount

    kept_total = sum(cat_totals.values())
    excluded_total = sum(r.amount for r in filtered_audit)
    has_excluded = excluded_total > 0.0

    # Right column: top 10 merchants + "Other Merchants"
    ranked_merchants = sorted(merchant_totals.items(), key=lambda kv: (-kv[1], kv[0]))
    top_keys = {k for k, _ in ranked_merchants[:10]}
    right_totals: dict[str, float] = defaultdict(float)
    right_labels: dict[str, str] = {}
    right_colors: dict[str, str] = {}
    cat_right: dict[tuple[str, str], float] = defaultdict(float)

    for (cat, m_key), amt in cat_merchant.items():
        if m_key in top_keys:
            r_key = m_key
            right_labels[r_key] = merchant_displays[m_key]
            right_colors.setdefault(r_key, category_color(cat))
        else:
            r_key = "__other_merchants__"
            right_labels[r_key] = "Other Merchants"
            right_colors[r_key] = "#94A3B8"
        right_totals[r_key] += amt
        cat_right[(cat, r_key)] += amt

    left_items: list[tuple[str, float, str]] = []
    if kept_total > 0:
        left_items.append(("Kept Expenses" if has_excluded else "Total Expenses", kept_total, KEPT_COLOR))
    if has_excluded:
        left_items.append(("Excluded Flows", excluded_total, EXCLUDED_COLOR))

    mid_items = [
        (cat, amt, category_color(cat))
        for cat, amt in sorted(cat_totals.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    if has_excluded:
        mid_items.append(("Excluded Transfers / Inflows", excluded_total, EXCLUDED_COLOR))

    right_items = [
        (r_key, amt, right_colors.get(r_key, DEFAULT_COLOR))
        for r_key, amt in sorted(right_totals.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    if has_excluded:
        right_items.append(("__excluded_detail__", excluded_total, EXCLUDED_COLOR))
        right_labels["__excluded_detail__"] = "Excluded (Payroll/Inv/Other)"

    width, height = 1120, 640
    y_top, plot_h = 92.0, 500.0
    col_w = 20.0
    x_left, x_mid, x_right = 190.0, 540.0, 890.0

    # Shared scale anchored to the column requiring the most vertical space including gaps.
    grand_total = kept_total + excluded_total
    left_gap, mid_gap, right_gap = 20.0, 12.0, 10.0
    max_gap_total = max(
        left_gap * max(len(left_items) - 1, 0),
        mid_gap * max(len(mid_items) - 1, 0),
        right_gap * max(len(right_items) - 1, 0),
    )
    scale = max(plot_h - max_gap_total, 60.0) / grand_total

    def _stack(items: list[tuple[str, float, str]], gap: float) -> dict[str, tuple[float, float, float, str]]:
        used = sum(v * scale for _, v, _ in items) + gap * max(len(items) - 1, 0)
        y = y_top + max((plot_h - used) / 2.0, 0.0)
        out: dict[str, tuple[float, float, float, str]] = {}
        for k, v, c in items:
            h = max(v * scale, 2.0)
            out[k] = (y, y + h, v, c)
            y += h + gap
        return out

    left_pos = _stack(left_items, left_gap)
    mid_pos = _stack(mid_items, mid_gap)
    right_pos = _stack(right_items, right_gap)

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" font-family="{_FONT_STACK}">',
        f'<rect width="{width}" height="{height}" rx="16" fill="#FAF9F7" stroke="#E2E8F0"/>',
        f'<text x="36" y="42" font-size="22" font-weight="700" fill="#0F172A">'
        f'Cash-Flow Sankey{_esc(f" ({year})" if year else "")}</text>',
        f'<text x="36" y="66" font-size="13" fill="#64748B">'
        f'Flow total: {_esc(_fmt_currency(grand_total))} · Kept expenses: {_esc(_fmt_currency(kept_total))}'
        + (f' · Excluded: {_esc(_fmt_currency(excluded_total))}' if has_excluded else "")
        + "</text>",
    ]

    # Column headers
    for x, label in ((x_left + col_w / 2, "SOURCE"), (x_mid + col_w / 2, "CATEGORY"), (x_right + col_w / 2, "TOP MERCHANTS")):
        parts.append(
            f'<text x="{x:.1f}" y="84" text-anchor="middle" font-size="10" font-weight="700" '
            f'letter-spacing="1.2" fill="#94A3B8">{label}</text>'
        )

    # Ribbons: Left -> Middle
    left_cursor = {k: v[0] for k, v in left_pos.items()}
    mid_in_cursor = {k: v[0] for k, v in mid_pos.items()}
    kept_key = "Kept Expenses" if has_excluded else "Total Expenses"

    if kept_key in left_pos:
        for cat, amt, color in mid_items:
            if cat == "Excluded Transfers / Inflows":
                continue
            ly0 = left_cursor[kept_key]
            lh = amt * scale
            left_cursor[kept_key] += lh
            my0 = mid_in_cursor[cat]
            mid_in_cursor[cat] += lh
            pct = (amt / kept_total * 100.0) if kept_total > 0 else 0.0
            parts.append(
                f'<path d="{_ribbon_path(x_left + col_w, ly0, ly0 + lh, x_mid, my0, my0 + lh)}" '
                f'fill="{color}" fill-opacity="0.32">'
                f"<title>{_esc(kept_key)} → {_esc(cat)}: {_esc(_fmt_currency(amt))} ({pct:.1f}%)</title></path>"
            )

    if has_excluded:
        ly0 = left_cursor["Excluded Flows"]
        lh = excluded_total * scale
        my0 = mid_in_cursor["Excluded Transfers / Inflows"]
        parts.append(
            f'<path d="{_ribbon_path(x_left + col_w, ly0, ly0 + lh, x_mid, my0, my0 + lh)}" '
            f'fill="{EXCLUDED_COLOR}" fill-opacity="0.30">'
            f"<title>Excluded Flows → Excluded Transfers / Inflows: {_esc(_fmt_currency(excluded_total))}</title></path>"
        )

    # Ribbons: Middle -> Right
    mid_out_cursor = {k: v[0] for k, v in mid_pos.items()}
    right_cursor = {k: v[0] for k, v in right_pos.items()}
    sorted_flows = sorted(cat_right.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1]))
    for (cat, r_key), amt in sorted_flows:
        color = category_color(cat)
        my0 = mid_out_cursor[cat]
        fh = amt * scale
        mid_out_cursor[cat] += fh
        ry0 = right_cursor[r_key]
        right_cursor[r_key] += fh
        parts.append(
            f'<path d="{_ribbon_path(x_mid + col_w, my0, my0 + fh, x_right, ry0, ry0 + fh)}" '
            f'fill="{color}" fill-opacity="0.28">'
            f"<title>{_esc(cat)} → {_esc(right_labels[r_key])}: {_esc(_fmt_currency(amt))}</title></path>"
        )

    if has_excluded:
        my0 = mid_out_cursor["Excluded Transfers / Inflows"]
        fh = excluded_total * scale
        ry0 = right_cursor["__excluded_detail__"]
        parts.append(
            f'<path d="{_ribbon_path(x_mid + col_w, my0, my0 + fh, x_right, ry0, ry0 + fh)}" '
            f'fill="{EXCLUDED_COLOR}" fill-opacity="0.28">'
            f"<title>Excluded → Excluded Details: {_esc(_fmt_currency(excluded_total))}</title></path>"
        )

    # Nodes and labels
    for key, (y0, y1, val, color) in left_pos.items():
        cy = (y0 + y1) / 2.0
        parts.append(
            f'<rect x="{x_left:.1f}" y="{y0:.1f}" width="{col_w}" height="{y1 - y0:.1f}" rx="4" fill="{color}">'
            f"<title>{_esc(key)}: {_esc(_fmt_currency(val))}</title></rect>"
        )
        parts.append(
            f'<text x="{x_left - 10:.1f}" y="{cy - 4:.1f}" text-anchor="end" font-size="13" font-weight="700" fill="#0F172A">'
            f"{_esc(key)}</text>"
        )
        parts.append(
            f'<text x="{x_left - 10:.1f}" y="{cy + 13:.1f}" text-anchor="end" font-size="12" fill="#475569">'
            f"{_esc(_fmt_currency(val))}</text>"
        )

    for key, (y0, y1, val, color) in mid_pos.items():
        cy = (y0 + y1) / 2.0
        parts.append(
            f'<rect x="{x_mid:.1f}" y="{y0:.1f}" width="{col_w}" height="{y1 - y0:.1f}" rx="4" fill="{color}">'
            f"<title>{_esc(key)}: {_esc(_fmt_currency(val))}</title></rect>"
        )
        if y1 - y0 >= 12:
            pct = (val / kept_total * 100.0) if (key != "Excluded Transfers / Inflows" and kept_total > 0) else 0.0
            suffix = f" ({pct:.0f}%)" if key != "Excluded Transfers / Inflows" else ""
            parts.append(
                f'<text x="{x_mid - 8:.1f}" y="{cy + 4:.1f}" text-anchor="end" font-size="11" font-weight="600" fill="#1E293B">'
                f"{_esc(_truncate(key.title(), 24))} · {_esc(_fmt_currency(val, compact=True))}{suffix}</text>"
            )

    for key, (y0, y1, val, color) in right_pos.items():
        cy = (y0 + y1) / 2.0
        label = right_labels[key]
        parts.append(
            f'<rect x="{x_right:.1f}" y="{y0:.1f}" width="{col_w}" height="{y1 - y0:.1f}" rx="4" fill="{color}">'
            f"<title>{_esc(label)}: {_esc(_fmt_currency(val))}</title></rect>"
        )
        if y1 - y0 >= 10:
            parts.append(
                f'<text x="{x_right + col_w + 8:.1f}" y="{cy + 4:.1f}" text-anchor="start" font-size="11" fill="#1E293B">'
                f"{_esc(_truncate(label, 24))} · {_esc(_fmt_currency(val, compact=True))}</text>"
            )

    parts.append("</svg>")
    return "\n".join(parts)


def render_calendar_heatmap_svg(
    transactions: list[CategorizedTransaction],
    *,
    year: str | None = None,
) -> str:
    """Render a 53×7 GitHub-style daily spending heatmap SVG."""
    daily_totals: dict[datetime.date, float] = defaultdict(float)
    daily_counts: dict[datetime.date, int] = defaultdict(int)
    tx_count_by_year: dict[int, int] = defaultdict(int)

    for tx in transactions:
        if not tx.iso_date:
            continue
        try:
            d = datetime.date.fromisoformat(tx.iso_date)
        except ValueError:
            continue
        if year is not None and str(d.year) != year:
            continue
        daily_totals[d] += tx.amount
        daily_counts[d] += 1
        tx_count_by_year[d.year] += 1

    if not tx_count_by_year:
        return _empty_svg("Calendar Spending Heatmap", "No dated transactions available.")

    full_years = sorted((y for y, c in tx_count_by_year.items() if c >= 5), reverse=True)
    years = full_years if (full_years and year is None) else sorted(tx_count_by_year, reverse=True)

    nonzero = [v for d, v in daily_totals.items() if d.year in years and v > 0]
    log_max = math.log1p(max(nonzero)) if nonzero else 1.0

    def _color_for(amount: float) -> str:
        if amount <= 0:
            return _HEATMAP_RAMPS[0]
        ratio = math.log1p(amount) / log_max if log_max > 0 else 0.0
        idx = min(4, max(1, int(math.ceil(ratio * 4.0))))
        return _HEATMAP_RAMPS[idx]

    cell, gap = 15, 3
    step = cell + gap
    pad_x = 58
    block_h = 195
    top_header = 88
    width = pad_x + 53 * step + 40
    height = top_header + len(years) * block_h + 44

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" font-family="{_FONT_STACK}">',
        f'<rect width="{width}" height="{height}" rx="16" fill="#FAF9F7" stroke="#E2E8F0"/>',
        '<text x="36" y="42" font-size="22" font-weight="700" fill="#0F172A">Daily Spending Heatmap</text>',
        '<text x="36" y="66" font-size="13" fill="#64748B">'
        'Log-scaled daily outflow intensity across calendar weeks (hover cells for exact day totals).</text>',
    ]

    for block_idx, yr in enumerate(years):
        y_base = top_header + block_idx * block_h
        jan1 = datetime.date(yr, 1, 1)
        dec31 = datetime.date(yr, 12, 31)
        # Align grid start to Sunday on or before Jan 1.
        start_offset = (jan1.weekday() + 1) % 7
        grid_start = jan1 - datetime.timedelta(days=start_offset)

        yr_days = [d for d in daily_totals if d.year == yr]
        yr_sum = sum(daily_totals[d] for d in yr_days)
        yr_txs = sum(daily_counts[d] for d in yr_days)
        peak_day = max(yr_days, key=lambda d: daily_totals[d]) if yr_days else None
        peak_text = (
            f" · Peak: {peak_day.isoformat()} ({_fmt_currency(daily_totals[peak_day])})"
            if peak_day is not None
            else ""
        )

        parts.append(
            f'<text x="{pad_x}" y="{y_base + 14}" font-size="15" font-weight="700" fill="#1E293B">'
            f"{yr}</text>"
        )
        parts.append(
            f'<text x="{pad_x + 50}" y="{y_base + 14}" font-size="12" fill="#64748B">'
            f"{_esc(_fmt_currency(yr_sum))} across {yr_txs} txs{_esc(peak_text)}</text>"
        )

        # Month labels
        seen_months: set[int] = set()
        d = jan1
        while d <= dec31:
            if d.day == 1 and d.month not in seen_months:
                seen_months.add(d.month)
                week_idx = (d - grid_start).days // 7
                mx = pad_x + week_idx * step
                parts.append(
                    f'<text x="{mx}" y="{y_base + 34}" font-size="10" font-weight="600" fill="#64748B">'
                    f"{_MONTH_ABBR[d.month - 1]}</text>"
                )
            d += datetime.timedelta(days=1)

        # Weekday labels
        for row_idx, day_lbl in ((1, "Mon"), (3, "Wed"), (5, "Fri")):
            parts.append(
                f'<text x="{pad_x - 8}" y="{y_base + 44 + row_idx * step + 11}" '
                f'text-anchor="end" font-size="10" fill="#94A3B8">{day_lbl}</text>'
            )

        # Cells
        d = jan1
        while d <= dec31:
            delta_days = (d - grid_start).days
            week_idx = delta_days // 7
            row_idx = delta_days % 7
            cx = pad_x + week_idx * step
            cy = y_base + 44 + row_idx * step
            amt = daily_totals.get(d, 0.0)
            cnt = daily_counts.get(d, 0)
            fill = _color_for(amt)
            tip = f"{d.isoformat()}: {_fmt_currency(amt)} ({cnt} tx{'s' if cnt != 1 else ''})"
            parts.append(
                f'<rect x="{cx}" y="{cy}" width="{cell}" height="{cell}" rx="3" fill="{fill}" stroke="#E2E8F0" stroke-width="0.6">'
                f"<title>{_esc(tip)}</title></rect>"
            )
            d += datetime.timedelta(days=1)

    # Legend
    lx = width - 210
    ly = height - 30
    parts.append(f'<text x="{lx - 34}" y="{ly + 11}" font-size="11" fill="#64748B">Less</text>')
    for i, c in enumerate(_HEATMAP_RAMPS):
        parts.append(
            f'<rect x="{lx + i * 19}" y="{ly}" width="14" height="14" rx="3" fill="{c}" stroke="#CBD5E1" stroke-width="0.6"/>'
        )
    parts.append(f'<text x="{lx + len(_HEATMAP_RAMPS) * 19 + 4}" y="{ly + 11}" font-size="11" fill="#64748B">More</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def render_yoy_small_multiples_svg(yoy_summary: dict[str, Any]) -> str:
    """Render a 3×3 grid of category YoY small-multiples monthly bar charts."""
    years_map: dict[str, dict[str, Any]] = yoy_summary.get("years", {})
    if not years_map:
        return _empty_svg("Year-over-Year Category Trends", "No yearly data available.")

    active_years = [y for y in sorted(years_map) if int(years_map[y].get("tx_count", 0)) >= 10]
    chosen = active_years[-2:] if active_years else sorted(years_map)[-2:]
    curr_year = chosen[-1]
    prev_year = chosen[0] if len(chosen) >= 2 else None

    cat_totals: dict[str, float] = defaultdict(float)
    for yr in chosen:
        for cat, info in years_map[yr].get("categories", {}).items():
            cat_totals[cat] += float(info.get("total", 0.0))

    if not cat_totals:
        return _empty_svg("Year-over-Year Category Trends", "No category spending found.")

    top_cats = [cat for cat, _ in sorted(cat_totals.items(), key=lambda kv: (-kv[1], kv[0]))[:9]]
    # Note: yoy_summary stores total monthly across categories; derive per-category bars from
    # yearly category share when monthly category series isn't supplied.
    cat_monthly_map: dict[str, dict[str, dict[str, float]]] = yoy_summary.get("category_monthly", {})

    width, height = 1140, 760
    cols, rows = 3, max(1, math.ceil(len(top_cats) / 3))
    card_w, card_h = 344, 198
    gap_x, gap_y = 20, 20
    start_x, start_y = 34, 96

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" font-family="{_FONT_STACK}">',
        f'<rect width="{width}" height="{height}" rx="16" fill="#FAF9F7" stroke="#E2E8F0"/>',
        '<text x="34" y="42" font-size="22" font-weight="700" fill="#0F172A">'
        f'Category Trends{_esc(f": {prev_year} vs {curr_year}" if prev_year else f" ({curr_year})")}</text>',
        '<text x="34" y="66" font-size="13" fill="#64748B">'
        'Top expense categories with totals, percentage deltas, and monthly spending rhythm.</text>',
    ]

    if prev_year:
        parts.append(
            f'<rect x="{width - 230}" y="30" width="12" height="12" rx="2" fill="#CBD5E1"/>'
            f'<text x="{width - 212}" y="41" font-size="12" font-weight="600" fill="#475569">{_esc(prev_year)}</text>'
            f'<rect x="{width - 140}" y="30" width="12" height="12" rx="2" fill="#1E3A5F"/>'
            f'<text x="{width - 122}" y="41" font-size="12" font-weight="600" fill="#0F172A">{_esc(curr_year)}</text>'
        )

    for idx, cat in enumerate(top_cats):
        row = idx // cols
        col = idx % cols
        cx = start_x + col * (card_w + gap_x)
        cy = start_y + row * (card_h + gap_y)
        accent = category_color(cat)

        prev_tot = (
            float(years_map[prev_year].get("categories", {}).get(cat, {}).get("total", 0.0))
            if prev_year
            else 0.0
        )
        curr_tot = float(years_map[curr_year].get("categories", {}).get(cat, {}).get("total", 0.0))

        badge_text = ""
        badge_bg, badge_fg = "#E2E8F0", "#475569"
        if prev_year:
            if prev_tot > 0:
                pct = ((curr_tot - prev_tot) / prev_tot) * 100.0
                sign = "+" if pct > 0 else ""
                badge_text = f"{sign}{pct:.1f}%"
                badge_bg, badge_fg = (
                    ("#FEE2E2", "#991B1B") if pct > 5 else ("#DCFCE7", "#166534") if pct < -5 else ("#F1F5F9", "#334155")
                )
            elif curr_tot > 0:
                badge_text = "NEW"
                badge_bg, badge_fg = "#DBEAFE", "#1E40AF"

        parts.append(
            f'<rect x="{cx}" y="{cy}" width="{card_w}" height="{card_h}" rx="12" fill="#FFFFFF" stroke="#E2E8F0"/>'
            f'<rect x="{cx}" y="{cy}" width="{card_w}" height="4" rx="2" fill="{accent}"/>'
            f'<text x="{cx + 16}" y="{cy + 28}" font-size="13" font-weight="700" fill="#0F172A">'
            f"{_esc(_truncate(cat.title(), 26))}</text>"
        )

        if badge_text:
            parts.append(
                f'<rect x="{cx + card_w - 76}" y="{cy + 13}" width="60" height="22" rx="11" fill="{badge_bg}"/>'
                f'<text x="{cx + card_w - 46}" y="{cy + 28}" text-anchor="middle" font-size="11" font-weight="700" fill="{badge_fg}">'
                f"{_esc(badge_text)}</text>"
            )

        summary_line = (
            f"{_fmt_currency(prev_tot, compact=True)} → {_fmt_currency(curr_tot)}"
            if prev_year
            else _fmt_currency(curr_tot)
        )
        parts.append(
            f'<text x="{cx + 16}" y="{cy + 50}" font-size="15" font-weight="700" fill="#1E293B">'
            f"{_esc(summary_line)}</text>"
        )

        # Monthly bars (exact per-category series if available, else scaled overall rhythm hint)
        curr_months = (
            cat_monthly_map.get(curr_year, {}).get(cat)
            or years_map[curr_year].get("monthly", {})
        )
        prev_months = (
            (cat_monthly_map.get(prev_year, {}).get(cat) or years_map[prev_year].get("monthly", {}))
            if prev_year
            else {}
        )
        vals_curr = [float(curr_months.get(f"{m:02d}", 0.0)) for m in range(1, 13)]
        vals_prev = [float(prev_months.get(f"{m:02d}", 0.0)) for m in range(1, 13)] if prev_year else []
        max_bar = max(vals_curr + vals_prev + [1.0])

        chart_x = cx + 16
        chart_y = cy + 68
        chart_w = card_w - 32
        chart_h = 98
        slot_w = chart_w / 12.0

        parts.append(
            f'<line x1="{chart_x}" y1="{chart_y + chart_h}" x2="{chart_x + chart_w}" y2="{chart_y + chart_h}" stroke="#E2E8F0"/>'
        )
        for m_idx in range(12):
            sx = chart_x + m_idx * slot_w
            if prev_year:
                ph = (vals_prev[m_idx] / max_bar) * chart_h
                ch = (vals_curr[m_idx] / max_bar) * chart_h
                bw = slot_w * 0.36
                parts.append(
                    f'<rect x="{sx + slot_w * 0.1:.1f}" y="{chart_y + chart_h - ph:.1f}" width="{bw:.1f}" height="{max(ph, 1.0 if vals_prev[m_idx] > 0 else 0):.1f}" rx="2" fill="#CBD5E1">'
                    f"<title>{_esc(cat)} {prev_year}-{m_idx + 1:02d}: {_esc(_fmt_currency(vals_prev[m_idx]))}</title></rect>"
                )
                parts.append(
                    f'<rect x="{sx + slot_w * 0.52:.1f}" y="{chart_y + chart_h - ch:.1f}" width="{bw:.1f}" height="{max(ch, 1.0 if vals_curr[m_idx] > 0 else 0):.1f}" rx="2" fill="{accent}">'
                    f"<title>{_esc(cat)} {curr_year}-{m_idx + 1:02d}: {_esc(_fmt_currency(vals_curr[m_idx]))}</title></rect>"
                )
            else:
                ch = (vals_curr[m_idx] / max_bar) * chart_h
                bw = slot_w * 0.62
                parts.append(
                    f'<rect x="{sx + slot_w * 0.19:.1f}" y="{chart_y + chart_h - ch:.1f}" width="{bw:.1f}" height="{max(ch, 1.0 if vals_curr[m_idx] > 0 else 0):.1f}" rx="2" fill="{accent}">'
                    f"<title>{_esc(cat)} {curr_year}-{m_idx + 1:02d}: {_esc(_fmt_currency(vals_curr[m_idx]))}</title></rect>"
                )
            parts.append(
                f'<text x="{sx + slot_w / 2:.1f}" y="{chart_y + chart_h + 15}" text-anchor="middle" font-size="9" fill="#94A3B8">'
                f"{_MONTH_ABBR[m_idx][0]}</text>"
            )

    # Note if more rows were needed beyond default 760 height
    if rows > 3:
        extra_h = start_y + rows * (card_h + gap_y) + 24
        parts[0] = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {extra_h}" '
            f'width="{width}" height="{extra_h}" font-family="{_FONT_STACK}">'
        )
        parts[1] = f'<rect width="{width}" height="{extra_h}" rx="16" fill="#FAF9F7" stroke="#E2E8F0"/>'

    parts.append("</svg>")
    return "\n".join(parts)


def _layout_treemap(
    items: list[dict[str, Any]],
    x: float,
    y: float,
    w: float,
    h: float,
) -> list[tuple[dict[str, Any], float, float, float, float]]:
    """Recursive slice-and-dice proportional treemap layout."""
    if not items or w <= 0 or h <= 0:
        return []
    if len(items) == 1:
        return [(items[0], x, y, w, h)]
    total = sum(float(i["total_amount"]) for i in items)
    if total <= 0:
        return []

    acc = 0.0
    split_idx = 1
    half = total / 2.0
    for idx, item in enumerate(items[:-1], start=1):
        acc += float(item["total_amount"])
        split_idx = idx
        if acc >= half:
            break

    left_items = items[:split_idx]
    right_items = items[split_idx:]
    left_sum = sum(float(i["total_amount"]) for i in left_items)
    ratio = left_sum / total

    if w >= h:
        lw = w * ratio
        return _layout_treemap(left_items, x, y, lw, h) + _layout_treemap(
            right_items, x + lw, y, w - lw, h
        )
    lh = h * ratio
    return _layout_treemap(left_items, x, y, w, lh) + _layout_treemap(
        right_items, x, y + lh, w, h - lh
    )


def render_merchant_treemap_svg(
    merchants: list[dict[str, Any]],
    *,
    title: str = "Merchant Spend Treemap",
) -> str:
    """Render an amount-weighted merchant treemap colored by primary category."""
    positive = [m for m in merchants if float(m.get("total_amount", 0.0)) > 0]
    if not positive:
        return _empty_svg(title, "No merchant spending data available.")

    ranked = sorted(positive, key=lambda m: -float(m["total_amount"]))
    display_items = list(ranked[:24])
    if len(ranked) > 24:
        remainder = ranked[24:]
        display_items.append(
            {
                "merchant_key": "__remaining__",
                "merchant_display": f"Other ({len(remainder)} merchants)",
                "primary_category": ExpenseCategory.OTHER.value,
                "payment_rail": "mixed",
                "tx_count": sum(int(m.get("tx_count", 0)) for m in remainder),
                "total_amount": round(sum(float(m["total_amount"]) for m in remainder), 2),
                "median_amount": 0.0,
            }
        )

    grand_total = sum(float(m["total_amount"]) for m in display_items)
    width, height = 1120, 640
    rects = _layout_treemap(display_items, 32.0, 92.0, 1056.0, 488.0)

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" font-family="{_FONT_STACK}">',
        f'<rect width="{width}" height="{height}" rx="16" fill="#FAF9F7" stroke="#E2E8F0"/>',
        f'<text x="32" y="42" font-size="22" font-weight="700" fill="#0F172A">{_esc(title)}</text>',
        f'<text x="32" y="66" font-size="13" fill="#64748B">'
        f'Total: {_esc(_fmt_currency(grand_total))} across {len(positive)} normalized merchants '
        f'(colored by primary category).</text>',
    ]

    for item, rx, ry, rw, rh in rects:
        color = category_color(str(item.get("primary_category", "other")))
        amt = float(item["total_amount"])
        share = (amt / grand_total * 100.0) if grand_total > 0 else 0.0
        name = str(item.get("merchant_display", item.get("merchant_key", "Merchant")))
        tip = (
            f"{name} | {item.get('primary_category', 'other')} | rail: {item.get('payment_rail', 'other')} "
            f"| {item.get('tx_count', 0)} txs | {_fmt_currency(amt)} ({share:.1f}%)"
        )
        parts.append(
            f'<rect x="{rx + 1.5:.1f}" y="{ry + 1.5:.1f}" width="{max(rw - 3, 1):.1f}" height="{max(rh - 3, 1):.1f}" '
            f'rx="6" fill="{color}" fill-opacity="0.90" stroke="#FAF9F7" stroke-width="1.5">'
            f"<title>{_esc(tip)}</title></rect>"
        )
        if rw >= 82 and rh >= 44:
            max_chars = max(8, int((rw - 18) / 7.2))
            parts.append(
                f'<text x="{rx + 10:.1f}" y="{ry + 22:.1f}" font-size="12" font-weight="700" fill="#FFFFFF">'
                f"{_esc(_truncate(name, max_chars))}</text>"
            )
            parts.append(
                f'<text x="{rx + 10:.1f}" y="{ry + 39:.1f}" font-size="11" fill="#F8FAFC" fill-opacity="0.92">'
                f"{_esc(_fmt_currency(amt, compact=True))} ({share:.1f}%)</text>"
            )
        elif rw >= 54 and rh >= 26:
            parts.append(
                f'<text x="{rx + 6:.1f}" y="{ry + 17:.1f}" font-size="10" font-weight="700" fill="#FFFFFF">'
                f"{_esc(_fmt_currency(amt, compact=True))}</text>"
            )

    # Category legend along bottom
    active_cats = list(dict.fromkeys(str(m.get("primary_category", "other")) for m in display_items))
    lx = 32
    ly = 602
    for cat in active_cats[:8]:
        parts.append(
            f'<rect x="{lx}" y="{ly}" width="11" height="11" rx="3" fill="{category_color(cat)}"/>'
            f'<text x="{lx + 16}" y="{ly + 10}" font-size="11" fill="#475569">{_esc(_truncate(cat.title(), 20))}</text>'
        )
        lx += min(132, max(82, len(cat) * 6 + 34))

    parts.append("</svg>")
    return "\n".join(parts)


def render_monthly_forecast_svg(forecast: dict[str, Any]) -> str:
    """Render actual recent months + 12-month rolling forecast with min/max bands."""
    actuals: list[dict[str, Any]] = forecast.get("actual_vs_baseline", [])[-6:]
    future: list[dict[str, Any]] = forecast.get("months", [])
    if not actuals and not future:
        return _empty_svg("Rolling 12-Month Forecast", "No forecast data available.")

    series_points: list[dict[str, Any]] = [
        {"label": str(a["month"]), "kind": "actual", "total": float(a["actual_total"]), "fixed": 0.0, "var": 0.0, "min": float(a["actual_total"]), "max": float(a["actual_total"])}
        for a in actuals
    ] + [
        {
            "label": str(f["month"]),
            "kind": "forecast",
            "total": float(f["expected_total"]),
            "fixed": float(f["fixed_committed"]),
            "var": float(f["variable_expected"]),
            "min": float(f["expected_min"]),
            "max": float(f["expected_max"]),
        }
        for f in future
    ]

    width, height = 1120, 440
    pad_l, pad_r, pad_t, pad_b = 72.0, 36.0, 92.0, 62.0
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b
    n = len(series_points)
    slot_w = plot_w / max(n, 1)

    max_val = max(max(p["max"], p["total"]) for p in series_points)
    max_val = max(max_val * 1.12, 100.0)

    def _y(val: float) -> float:
        return pad_t + plot_h - (val / max_val) * plot_h

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" font-family="{_FONT_STACK}">',
        f'<rect width="{width}" height="{height}" rx="16" fill="#FAF9F7" stroke="#E2E8F0"/>',
        '<text x="36" y="42" font-size="22" font-weight="700" fill="#0F172A">Rolling 12-Month Forecast</text>',
        f'<text x="36" y="66" font-size="13" fill="#64748B">'
        f'Projected 12M total: {_esc(_fmt_currency(float(forecast.get("projected_total", 0.0))))} '
        f'(band: {_esc(_fmt_currency(float(forecast.get("projected_min", 0.0)), compact=True))} – '
        f'{_esc(_fmt_currency(float(forecast.get("projected_max", 0.0)), compact=True))}).</text>',
    ]

    # Grid lines
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        gv = max_val * frac
        gy = _y(gv)
        parts.append(
            f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{width - pad_r}" y2="{gy:.1f}" stroke="#E2E8F0" stroke-dasharray="3,3"/>'
            f'<text x="{pad_l - 10}" y="{gy + 4:.1f}" text-anchor="end" font-size="10" fill="#64748B">'
            f"{_esc(_fmt_currency(gv, compact=True))}</text>"
        )

    # Shaded forecast uncertainty band
    f_points = [(idx, p) for idx, p in enumerate(series_points) if p["kind"] == "forecast"]
    if len(f_points) >= 2:
        top_poly = " ".join(f"{pad_l + (i + 0.5) * slot_w:.1f},{_y(p['max']):.1f}" for i, p in f_points)
        bot_poly = " ".join(f"{pad_l + (i + 0.5) * slot_w:.1f},{_y(p['min']):.1f}" for i, p in reversed(f_points))
        parts.append(f'<polygon points="{top_poly} {bot_poly}" fill="#2B5B84" fill-opacity="0.12"/>')

    # Vertical divider between actual and forecast
    if actuals and future:
        div_x = pad_l + len(actuals) * slot_w
        parts.append(
            f'<line x1="{div_x:.1f}" y1="{pad_t - 8}" x2="{div_x:.1f}" y2="{pad_t + plot_h}" stroke="#94A3B8" stroke-dasharray="5,4"/>'
            f'<text x="{div_x + 6:.1f}" y="{pad_t - 10}" font-size="10" font-weight="700" fill="#64748B">FORECAST →</text>'
        )

    # Bars
    for idx, p in enumerate(series_points):
        bx = pad_l + idx * slot_w + slot_w * 0.2
        bw = slot_w * 0.6
        if p["kind"] == "actual":
            y_top = _y(p["total"])
            bh = max(pad_t + plot_h - y_top, 1.0)
            parts.append(
                f'<rect x="{bx:.1f}" y="{y_top:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="3" fill="#475569">'
                f"<title>{_esc(p['label'])} Actual: {_esc(_fmt_currency(p['total']))}</title></rect>"
            )
        else:
            y_fix = _y(p["fixed"])
            h_fix = max(pad_t + plot_h - y_fix, 0.0)
            y_var = _y(p["fixed"] + p["var"])
            h_var = max(y_fix - y_var, 0.0)
            tip = (
                f"{p['label']} Forecast: {_fmt_currency(p['total'])} "
                f"(fixed {_fmt_currency(p['fixed'])}, var {_fmt_currency(p['var'])}, "
                f"band {_fmt_currency(p['min'], compact=True)}–{_fmt_currency(p['max'], compact=True)})"
            )
            parts.append(
                f'<rect x="{bx:.1f}" y="{y_fix:.1f}" width="{bw:.1f}" height="{h_fix:.1f}" rx="2" fill="#2B5B84">'
                f"<title>{_esc(tip)}</title></rect>"
            )
            parts.append(
                f'<rect x="{bx:.1f}" y="{y_var:.1f}" width="{bw:.1f}" height="{h_var:.1f}" rx="2" fill="#2A9D8F" fill-opacity="0.82">'
                f"<title>{_esc(tip)}</title></rect>"
            )

        # Month tick label
        short_lbl = p["label"][2:] if len(p["label"]) == 7 else p["label"]
        parts.append(
            f'<text x="{pad_l + (idx + 0.5) * slot_w:.1f}" y="{pad_t + plot_h + 18}" text-anchor="middle" font-size="10" fill="#64748B">'
            f"{_esc(short_lbl)}</text>"
        )

    # Expected dashed trend line across forecast
    if len(f_points) >= 2:
        pts = " ".join(f"{pad_l + (i + 0.5) * slot_w:.1f},{_y(p['total']):.1f}" for i, p in f_points)
        parts.append(
            f'<polyline points="{pts}" fill="none" stroke="#0F172A" stroke-width="2" stroke-dasharray="4,3"/>'
        )

    # Legend
    ly = height - 22
    legend_items = (
        ("#475569", "Actual"),
        ("#2B5B84", "Fixed Committed"),
        ("#2A9D8F", "Variable Baseline"),
        ("#CBD5E1", "Min/Max Band"),
    )
    lx = pad_l
    for color, lbl in legend_items:
        parts.append(
            f'<rect x="{lx:.1f}" y="{ly - 9}" width="12" height="10" rx="2" fill="{color}"/>'
            f'<text x="{lx + 17:.1f}" y="{ly}" font-size="11" fill="#475569">{lbl}</text>'
        )
        lx += 135

    parts.append("</svg>")
    return "\n".join(parts)
