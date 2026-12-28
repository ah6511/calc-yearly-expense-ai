"""Analytics insights: YoY comparison, recurring/price-creep, review queue, and forecast."""

import datetime
import re
import statistics
from collections import Counter, defaultdict
from typing import Any

from pydantic import BaseModel, Field

from expense_ai.analytics.merchants import (
    normalize_merchant,
    redact_description_for_analytics,
)
from expense_ai.models import (
    CategorizedTransaction,
    ClassifiedRecord,
    ExclusionReason,
)

_FOUR_DIGIT_YEAR_RE = re.compile(r"^\d{4}$")
_INFLOW_REASONS = {
    ExclusionReason.PAYROLL.value,
    ExclusionReason.DEPOSIT.value,
    ExclusionReason.TAX_REFUND.value,
    ExclusionReason.PAYMENT_FROM.value,
}
_EMBEDDED_529_RE = re.compile(r"(?:\d+529\d*|\d*529\d+)")
_STANDALONE_529_RE = re.compile(r"(?<!\d)529(?!\d)")

_CADENCE_SPECS: tuple[tuple[str, int, int, int], ...] = (
    ("monthly", 20, 42, 30),
    ("quarterly", 75, 110, 91),
    ("biannual", 155, 210, 182),
    ("annual", 330, 400, 365),
)


class RecurringSeries(BaseModel):
    """Detected recurring bill/merchant cadence and price-creep metrics."""

    merchant_key: str
    merchant_display: str
    category: str
    payment_rail: str
    cadence: str
    pattern_type: str
    baseline_amount: float
    latest_amount: float
    pct_change: float
    occurrences: int
    typical_day_of_month: int | None = None
    observed_months: list[int] = Field(default_factory=list)
    first_seen: str
    last_seen: str
    duplicate_cycles: list[str] = Field(default_factory=list)
    missed_cycles: int = 0


class ReviewItem(BaseModel):
    """Flagged transaction or audit entry for human-in-the-loop review."""

    iso_date: str | None = None
    statement_id: str | None = None
    merchant_key: str
    merchant_display: str
    redacted_description: str
    amount: float
    category: str
    excluded: bool = False
    exclusion_choice: str = ExclusionReason.OTHER.value
    exclusion_confidence: float | None = None
    category_confidence: float | None = None
    reasons: list[str]
    priority_score: float


def _tx_year(tx: CategorizedTransaction | ClassifiedRecord) -> str | None:
    candidate = (tx.iso_date or tx.statement_id or "")[:4]
    return candidate if _FOUR_DIGIT_YEAR_RE.fullmatch(candidate) else None


def _parse_iso_date(value: str | None) -> datetime.date | None:
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        return None


def _pct_change(baseline: float, latest: float) -> float:
    if baseline == 0.0:
        return 0.0 if latest == 0.0 else 100.0
    return round(((latest - baseline) / baseline) * 100.0, 2)


def _add_months(year: int, month: int, offset: int) -> tuple[int, int]:
    total = (year * 12 + (month - 1)) + offset
    return total // 12, (total % 12) + 1


def compute_yoy_summary(
    transactions: list[CategorizedTransaction],
    audit_records: list[ClassifiedRecord] | None = None,
    *,
    aliases: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Compute per-year totals, category/monthly breakdowns, YoY deltas, and audit summary."""
    by_year_txs: dict[str, list[CategorizedTransaction]] = defaultdict(list)
    for tx in transactions:
        year = _tx_year(tx)
        if year is not None:
            by_year_txs[year].append(tx)

    years_data: dict[str, dict[str, Any]] = {}
    for year in sorted(by_year_txs):
        year_txs = by_year_txs[year]
        monthly: dict[str, float] = {f"{m:02d}": 0.0 for m in range(1, 13)}
        categories: dict[str, float] = defaultdict(float)
        category_monthly: dict[str, dict[str, float]] = defaultdict(
            lambda: {f"{m:02d}": 0.0 for m in range(1, 13)}
        )
        category_counts: Counter[str] = Counter()
        merchants: dict[str, float] = defaultdict(float)
        merchant_displays: dict[str, str] = {}

        for tx in year_txs:
            categories[tx.category] += tx.amount
            category_counts[tx.category] += 1
            if tx.iso_date and len(tx.iso_date) >= 7:
                month_key = tx.iso_date[5:7]
                if month_key in monthly:
                    monthly[month_key] += tx.amount
                    category_monthly[tx.category][month_key] += tx.amount
            norm = normalize_merchant(
                tx.description,
                statement_section=tx.statement_section,
                aliases=aliases,
            )
            merchants[norm.merchant_key] += tx.amount
            merchant_displays[norm.merchant_key] = norm.merchant_display

        top_merchants = [
            {
                "merchant_key": key,
                "merchant_display": merchant_displays[key],
                "total": round(amount, 2),
            }
            for key, amount in sorted(merchants.items(), key=lambda kv: (-kv[1], kv[0]))[:15]
        ]

        years_data[year] = {
            "tx_count": len(year_txs),
            "total": round(sum(tx.amount for tx in year_txs), 2),
            "monthly": {m: round(val, 2) for m, val in monthly.items()},
            "categories": {
                cat: {
                    "count": category_counts[cat],
                    "total": round(val, 2),
                }
                for cat, val in sorted(categories.items(), key=lambda kv: (-kv[1], kv[0]))
            },
            "merchants": {k: round(v, 2) for k, v in merchants.items()},
            "category_monthly": {
                cat: {m: round(val, 2) for m, val in m_map.items()}
                for cat, m_map in category_monthly.items()
            },
            "top_merchants": top_merchants,
        }

    comparisons: dict[str, dict[str, Any]] = {}
    sorted_years = sorted(years_data)
    for prev_year, curr_year in zip(sorted_years, sorted_years[1:], strict=False):
        prev_info = years_data[prev_year]
        curr_info = years_data[curr_year]
        prev_total = float(prev_info["total"])
        curr_total = float(curr_info["total"])

        all_cats = sorted(set(prev_info["categories"]) | set(curr_info["categories"]))
        cat_deltas: dict[str, dict[str, Any]] = {}
        for cat in all_cats:
            p_amt = float(prev_info["categories"].get(cat, {}).get("total", 0.0))
            c_amt = float(curr_info["categories"].get(cat, {}).get("total", 0.0))
            cat_deltas[cat] = {
                prev_year: round(p_amt, 2),
                curr_year: round(c_amt, 2),
                "delta_amount": round(c_amt - p_amt, 2),
                "delta_pct": _pct_change(p_amt, c_amt),
            }

        month_deltas: dict[str, dict[str, Any]] = {}
        for m in (f"{idx:02d}" for idx in range(1, 13)):
            p_amt = float(prev_info["monthly"][m])
            c_amt = float(curr_info["monthly"][m])
            month_deltas[m] = {
                prev_year: round(p_amt, 2),
                curr_year: round(c_amt, 2),
                "delta_amount": round(c_amt - p_amt, 2),
                "delta_pct": _pct_change(p_amt, c_amt),
            }

        all_merchants = set(prev_info["merchants"]) | set(curr_info["merchants"])
        merchant_movers = []
        for m_key in all_merchants:
            p_amt = float(prev_info["merchants"].get(m_key, 0.0))
            c_amt = float(curr_info["merchants"].get(m_key, 0.0))
            delta = round(c_amt - p_amt, 2)
            if delta != 0.0:
                merchant_movers.append(
                    {
                        "merchant_key": m_key,
                        "merchant_display": (aliases or {}).get(m_key, m_key.replace("_", " ").title()),
                        prev_year: round(p_amt, 2),
                        curr_year: round(c_amt, 2),
                        "delta_amount": delta,
                        "delta_pct": _pct_change(p_amt, c_amt),
                    }
                )
        merchant_movers.sort(key=lambda item: (-abs(float(item["delta_amount"])), str(item["merchant_key"])))

        comparisons[f"{prev_year}_vs_{curr_year}"] = {
            "prev_year": prev_year,
            "curr_year": curr_year,
            "prev_total": round(prev_total, 2),
            "curr_total": round(curr_total, 2),
            "delta_amount": round(curr_total - prev_total, 2),
            "delta_pct": _pct_change(prev_total, curr_total),
            "by_category": cat_deltas,
            "by_month": month_deltas,
            "top_merchant_movers": merchant_movers[:15],
        }

    # Remove internal full merchant/category_monthly maps from output years payload.
    clean_years = {
        year: {k: v for k, v in info.items() if k not in {"merchants", "category_monthly"}}
        for year, info in years_data.items()
    }
    clean_cat_monthly = {
        year: info["category_monthly"] for year, info in years_data.items()
    }

    result: dict[str, Any] = {
        "years": clean_years,
        "category_monthly": clean_cat_monthly,
        "comparisons": comparisons,
    }

    if audit_records:
        kept = [r for r in audit_records if not r.excluded]
        excluded = [r for r in audit_records if r.excluded]
        excluded_by_reason: dict[str, dict[str, Any]] = {}
        reason_totals: dict[str, float] = defaultdict(float)
        reason_counts: Counter[str] = Counter()
        for rec in excluded:
            reason_totals[rec.exclusion_choice] += rec.amount
            reason_counts[rec.exclusion_choice] += 1
        for reason in sorted(reason_counts):
            excluded_by_reason[reason] = {
                "count": reason_counts[reason],
                "total": round(reason_totals[reason], 2),
            }

        inflow_total = round(
            sum(r.amount for r in excluded if r.exclusion_choice in _INFLOW_REASONS), 2
        )
        kept_total = round(sum(r.amount for r in kept), 2)
        audit_summary: dict[str, Any] = {
            "kept_count": len(kept),
            "kept_total": kept_total,
            "excluded_count": len(excluded),
            "excluded_total": round(sum(r.amount for r in excluded), 2),
            "excluded_by_reason": excluded_by_reason,
        }
        if inflow_total > 0.0:
            net_cash_flow = round(inflow_total - kept_total, 2)
            audit_summary["inflow_total"] = inflow_total
            audit_summary["net_cash_flow"] = net_cash_flow
            audit_summary["implied_savings_rate_pct"] = round(
                (net_cash_flow / inflow_total) * 100.0, 2
            )
        result["audit_summary"] = audit_summary

    return result


def _classify_cadence(median_gap_days: float) -> tuple[str, int | None]:
    for cadence, low, high, expected in _CADENCE_SPECS:
        if low <= median_gap_days <= high:
            return cadence, expected
    return "irregular", None


def detect_recurring_series(
    transactions: list[CategorizedTransaction],
    *,
    aliases: dict[str, str] | None = None,
) -> list[RecurringSeries]:
    """Detect recurring merchant series, cadences, step-change price creep, and cycle anomalies."""
    grouped: dict[str, list[tuple[datetime.date, CategorizedTransaction, str, str]]] = defaultdict(list)

    for tx in transactions:
        parsed_date = _parse_iso_date(tx.iso_date)
        if parsed_date is None:
            continue
        norm = normalize_merchant(
            tx.description,
            statement_section=tx.statement_section,
            aliases=aliases,
        )
        grouped[norm.merchant_key].append((parsed_date, tx, norm.merchant_display, norm.payment_rail.value))

    series_list: list[RecurringSeries] = []
    for merchant_key, entries in grouped.items():
        if len(entries) < 2:
            continue
        entries.sort(key=lambda item: (item[0], item[1].amount))
        distinct_months = {(d.year, d.month) for d, _, _, _ in entries}
        distinct_stmts = {tx.statement_id for _, tx, _, _ in entries if tx.statement_id}
        if len(distinct_months) < 2 and len(distinct_stmts) < 2:
            continue

        dates = [d for d, _, _, _ in entries]
        amounts = [tx.amount for _, tx, _, _ in entries]
        gaps = [
            (curr - prev).days
            for prev, curr in zip(dates, dates[1:], strict=False)
            if (curr - prev).days > 0
        ]
        if not gaps:
            continue

        median_gap = float(statistics.median(gaps))
        cadence, expected_days = _classify_cadence(median_gap)

        overall_median = float(statistics.median(amounts))
        split_idx = max(1, len(amounts) // 2)
        baseline_amount = round(float(statistics.median(amounts[:split_idx])), 2)
        if len(amounts) == 2:
            latest_window = amounts[-1:]
        else:
            tail_len = min(3, max(1, len(amounts) // 2))
            latest_window = amounts[-tail_len:]
        latest_amount = round(float(statistics.median(latest_window)), 2)
        pct_change = _pct_change(baseline_amount, latest_amount)

        if cadence == "irregular":
            pattern_type = "irregular"
        elif overall_median > 0 and all(abs(a - overall_median) <= 0.02 * overall_median for a in amounts):
            pattern_type = "fixed_recurring"
        else:
            recent_pair = amounts[-2:]
            internal_spread_ok = (
                latest_amount > 0
                and all(abs(a - latest_amount) <= 0.15 * latest_amount for a in recent_pair)
            )
            direction_consistent = (
                len(recent_pair) >= 2
                and (
                    all(a > baseline_amount * 1.10 for a in recent_pair)
                    or all(a < baseline_amount * 0.90 for a in recent_pair)
                )
            )
            if abs(pct_change) >= 15.0 and (internal_spread_ok or direction_consistent):
                pattern_type = "step_change"
            else:
                pattern_type = "variable_recurring"

        duplicate_cycles: list[str] = []
        missed_cycles = 0
        if cadence != "irregular" and expected_days is not None:
            month_counts = Counter(f"{d.year:04d}-{d.month:02d}" for d in dates)
            duplicate_cycles = sorted(m for m, cnt in month_counts.items() if cnt > 1)
            for gap in gaps:
                if gap > 1.75 * expected_days:
                    missed_cycles += max(1, round(gap / expected_days) - 1)

        cat_counts = Counter(tx.category for _, tx, _, _ in entries)
        rail_counts = Counter(r for _, _, _, r in entries)
        day_median = round(float(statistics.median([d.day for d in dates])))
        observed_months = sorted({d.month for d in dates})

        series_list.append(
            RecurringSeries(
                merchant_key=merchant_key,
                merchant_display=entries[0][2],
                category=cat_counts.most_common(1)[0][0],
                payment_rail=rail_counts.most_common(1)[0][0],
                cadence=cadence,
                pattern_type=pattern_type,
                baseline_amount=baseline_amount,
                latest_amount=latest_amount,
                pct_change=pct_change,
                occurrences=len(entries),
                typical_day_of_month=day_median,
                observed_months=observed_months,
                first_seen=dates[0].isoformat(),
                last_seen=dates[-1].isoformat(),
                duplicate_cycles=duplicate_cycles,
                missed_cycles=missed_cycles,
            )
        )

    pattern_rank = {"step_change": 0, "variable_recurring": 1, "fixed_recurring": 2, "irregular": 3}
    series_list.sort(
        key=lambda s: (
            pattern_rank.get(s.pattern_type, 9),
            -abs(s.pct_change),
            -s.latest_amount,
            s.merchant_key,
        )
    )
    return series_list


def build_review_queue(
    transactions: list[CategorizedTransaction],
    audit_records: list[ClassifiedRecord] | None = None,
    *,
    aliases: dict[str, str] | None = None,
    confidence_threshold: float = 0.80,
    z_threshold: float = 3.5,
) -> dict[str, Any]:
    """Build a prioritized review queue combining robust outliers and audit confidences."""
    amounts_by_cat: dict[str, list[float]] = defaultdict(list)
    for tx in transactions:
        amounts_by_cat[tx.category].append(tx.amount)

    cat_stats: dict[str, tuple[float, float, int]] = {}
    for cat, vals in amounts_by_cat.items():
        med = float(statistics.median(vals))
        mad = float(statistics.median([abs(v - med) for v in vals]))
        cat_stats[cat] = (med, mad, len(vals))

    total_spend = sum(tx.amount for tx in transactions)
    top5_sum = sum(sorted((tx.amount for tx in transactions), reverse=True)[:5])
    pareto_top5_pct = round((top5_sum / total_spend) * 100.0, 2) if total_spend > 0 else 0.0

    # Keyed by (iso_date, statement_id, redacted_description, amount, excluded) to avoid dupes.
    items_by_key: dict[tuple[str | None, str | None, str, float, bool], ReviewItem] = {}

    def _add_flag(
        *,
        iso_date: str | None,
        statement_id: str | None,
        description: str,
        statement_section: str | None,
        amount: float,
        category: str,
        excluded: bool,
        exclusion_choice: str,
        exclusion_confidence: float | None,
        category_confidence: float | None,
        reason: str,
        weight: float,
    ) -> None:
        norm = normalize_merchant(
            description,
            statement_section=statement_section,
            aliases=aliases,
        )
        key = (iso_date, statement_id, norm.redacted_description, round(amount, 2), excluded)
        existing = items_by_key.get(key)
        if existing is None:
            items_by_key[key] = ReviewItem(
                iso_date=iso_date,
                statement_id=statement_id,
                merchant_key=norm.merchant_key,
                merchant_display=norm.merchant_display,
                redacted_description=norm.redacted_description,
                amount=round(amount, 2),
                category=category,
                excluded=excluded,
                exclusion_choice=exclusion_choice,
                exclusion_confidence=exclusion_confidence,
                category_confidence=category_confidence,
                reasons=[reason],
                priority_score=round(weight, 2),
            )
        else:
            if reason not in existing.reasons:
                existing.reasons.append(reason)
                existing.priority_score = round(existing.priority_score + weight, 2)
            if exclusion_confidence is not None:
                existing.exclusion_confidence = exclusion_confidence
            if category_confidence is not None:
                existing.category_confidence = category_confidence

    # Map audit confidences onto kept transactions when available.
    audit_conf_lookup: dict[tuple[str | None, str | None, str, float], ClassifiedRecord] = {}
    for rec in audit_records or []:
        red = redact_description_for_analytics(rec.description)
        audit_conf_lookup[(rec.iso_date, rec.statement_id, red, round(rec.amount, 2))] = rec

    for tx in transactions:
        med, mad, count = cat_stats[tx.category]
        red = redact_description_for_analytics(tx.description)
        matched_audit = audit_conf_lookup.get((tx.iso_date, tx.statement_id, red, round(tx.amount, 2)))
        excl_conf = matched_audit.exclusion_confidence if matched_audit else None
        cat_conf = matched_audit.category_confidence if matched_audit else None
        excl_choice = matched_audit.exclusion_choice if matched_audit else ExclusionReason.OTHER.value

        is_outlier = False
        if count >= 4:
            if mad > 0:
                mod_z = 0.6745 * abs(tx.amount - med) / mad
                is_outlier = mod_z >= z_threshold
            else:
                is_outlier = tx.amount >= max(3.0 * med, med + 500.0)

        if is_outlier:
            _add_flag(
                iso_date=tx.iso_date,
                statement_id=tx.statement_id,
                description=tx.description,
                statement_section=tx.statement_section,
                amount=tx.amount,
                category=tx.category,
                excluded=False,
                exclusion_choice=excl_choice,
                exclusion_confidence=excl_conf,
                category_confidence=cat_conf,
                reason="statistical_outlier",
                weight=30.0 + min(tx.amount / 250.0, 40.0),
            )

        if tx.category == "other":
            if tx.amount >= 250.0:
                _add_flag(
                    iso_date=tx.iso_date,
                    statement_id=tx.statement_id,
                    description=tx.description,
                    statement_section=tx.statement_section,
                    amount=tx.amount,
                    category=tx.category,
                    excluded=False,
                    exclusion_choice=excl_choice,
                    exclusion_confidence=excl_conf,
                    category_confidence=cat_conf,
                    reason="other_category_high_value",
                    weight=35.0 + min(tx.amount / 250.0, 40.0),
                )
            else:
                _add_flag(
                    iso_date=tx.iso_date,
                    statement_id=tx.statement_id,
                    description=tx.description,
                    statement_section=tx.statement_section,
                    amount=tx.amount,
                    category=tx.category,
                    excluded=False,
                    exclusion_choice=excl_choice,
                    exclusion_confidence=excl_conf,
                    category_confidence=cat_conf,
                    reason="uncategorized_other",
                    weight=10.0,
                )

    for rec in audit_records or []:
        if not rec.excluded and rec.category_confidence < confidence_threshold:
            _add_flag(
                iso_date=rec.iso_date,
                statement_id=rec.statement_id,
                description=rec.description,
                statement_section=rec.statement_section,
                amount=rec.amount,
                category=rec.category_choice,
                excluded=False,
                exclusion_choice=rec.exclusion_choice,
                exclusion_confidence=rec.exclusion_confidence,
                category_confidence=rec.category_confidence,
                reason="low_category_confidence",
                weight=40.0 * (1.0 - rec.category_confidence) + 10.0,
            )

        if rec.exclusion_confidence < confidence_threshold:
            _add_flag(
                iso_date=rec.iso_date,
                statement_id=rec.statement_id,
                description=rec.description,
                statement_section=rec.statement_section,
                amount=rec.amount,
                category=rec.category_choice,
                excluded=rec.excluded,
                exclusion_choice=rec.exclusion_choice,
                exclusion_confidence=rec.exclusion_confidence,
                category_confidence=rec.category_confidence,
                reason="low_exclusion_confidence",
                weight=45.0 * (1.0 - rec.exclusion_confidence) + 10.0,
            )

        if rec.excluded and rec.amount >= 1000.0 and rec.exclusion_confidence < 0.90:
            _add_flag(
                iso_date=rec.iso_date,
                statement_id=rec.statement_id,
                description=rec.description,
                statement_section=rec.statement_section,
                amount=rec.amount,
                category=rec.category_choice,
                excluded=True,
                exclusion_choice=rec.exclusion_choice,
                exclusion_confidence=rec.exclusion_confidence,
                category_confidence=rec.category_confidence,
                reason="excluded_high_value_check",
                weight=35.0,
            )

        if (
            rec.excluded
            and rec.exclusion_choice == ExclusionReason.COLLEGE_SAVINGS.value
            and _EMBEDDED_529_RE.search(rec.description)
            and not _STANDALONE_529_RE.search(rec.description)
        ):
            _add_flag(
                iso_date=rec.iso_date,
                statement_id=rec.statement_id,
                description=rec.description,
                statement_section=rec.statement_section,
                amount=rec.amount,
                category=rec.category_choice,
                excluded=True,
                exclusion_choice=rec.exclusion_choice,
                exclusion_confidence=rec.exclusion_confidence,
                category_confidence=rec.category_confidence,
                reason="numeric_529_substring_trap",
                weight=50.0,
            )

    items = sorted(
        items_by_key.values(),
        key=lambda item: (-item.priority_score, -item.amount, item.iso_date or ""),
    )
    reason_counts: Counter[str] = Counter()
    for item in items:
        for reason in item.reasons:
            reason_counts[reason] += 1

    return {
        "summary": {
            "total_flagged": len(items),
            "pareto_top5_share_pct": pareto_top5_pct,
            "by_reason": dict(sorted(reason_counts.items())),
        },
        "items": [item.model_dump(mode="json") for item in items],
    }


def build_rolling_forecast(
    transactions: list[CategorizedTransaction],
    recurring_series: list[RecurringSeries],
    *,
    horizon_months: int = 12,
    aliases: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Project upcoming monthly bills and spending bands from recurring series and seasonality."""
    active_recurring = [s for s in recurring_series if s.cadence != "irregular"]
    recurring_keys = {s.merchant_key for s in active_recurring}

    # Historical monthly non-recurring totals grouped by YYYY-MM and calendar month 1..12.
    non_rec_by_ym: dict[str, float] = defaultdict(float)
    actual_by_ym: dict[str, float] = defaultdict(float)
    observed_yms: set[str] = set()

    for tx in transactions:
        parsed = _parse_iso_date(tx.iso_date)
        if parsed is None:
            continue
        ym = f"{parsed.year:04d}-{parsed.month:02d}"
        observed_yms.add(ym)
        actual_by_ym[ym] += tx.amount
        norm = normalize_merchant(
            tx.description,
            statement_section=tx.statement_section,
            aliases=aliases,
        )
        if norm.merchant_key not in recurring_keys:
            non_rec_by_ym[ym] += tx.amount

    # Populate zero non-recurring months that were observed in the dataset.
    non_rec_by_cal_month: dict[int, list[float]] = defaultdict(list)
    for ym in sorted(observed_yms):
        cal_month = int(ym[5:7])
        non_rec_by_cal_month[cal_month].append(round(non_rec_by_ym.get(ym, 0.0), 2))

    all_non_rec_vals = [round(non_rec_by_ym.get(ym, 0.0), 2) for ym in sorted(observed_yms)]
    fallback_median = float(statistics.median(all_non_rec_vals)) if all_non_rec_vals else 0.0
    fallback_min = min(all_non_rec_vals) if all_non_rec_vals else 0.0
    fallback_max = max(all_non_rec_vals) if all_non_rec_vals else 0.0

    def _scheduled_for_month(cal_month: int) -> tuple[float, list[dict[str, Any]]]:
        scheduled: list[dict[str, Any]] = []
        total = 0.0
        for s in active_recurring:
            is_due = s.cadence == "monthly" or cal_month in s.observed_months
            if is_due:
                total += s.latest_amount
                scheduled.append(
                    {
                        "merchant_key": s.merchant_key,
                        "merchant_display": s.merchant_display,
                        "category": s.category,
                        "cadence": s.cadence,
                        "expected_amount": round(s.latest_amount, 2),
                        "typical_day_of_month": s.typical_day_of_month,
                    }
                )
        scheduled.sort(key=lambda item: (-float(item["expected_amount"]), str(item["merchant_key"])))
        return round(total, 2), scheduled

    def _variable_band(cal_month: int) -> tuple[float, float, float]:
        samples = non_rec_by_cal_month.get(cal_month)
        if samples:
            var_med = float(statistics.median(samples))
            var_min = min(samples)
            var_max = max(samples)
        else:
            var_med = fallback_median
            var_min = fallback_min
            var_max = fallback_max
        return round(var_med, 2), round(var_min, 2), round(var_max, 2)

    if observed_yms:
        latest_ym = max(observed_yms)
        start_year, start_month = _add_months(int(latest_ym[:4]), int(latest_ym[5:7]), 1)
    else:
        today = datetime.date.today()
        start_year, start_month = today.year, today.month

    months_forecast: list[dict[str, Any]] = []
    for offset in range(horizon_months):
        yr, mo = _add_months(start_year, start_month, offset)
        fixed_total, scheduled = _scheduled_for_month(mo)
        var_med, var_min, var_max = _variable_band(mo)
        months_forecast.append(
            {
                "month": f"{yr:04d}-{mo:02d}",
                "fixed_committed": fixed_total,
                "variable_expected": var_med,
                "expected_total": round(fixed_total + var_med, 2),
                "expected_min": round(fixed_total + var_min, 2),
                "expected_max": round(fixed_total + var_max, 2),
                "scheduled_merchants": scheduled,
            }
        )

    actual_vs_baseline: list[dict[str, Any]] = []
    for ym in sorted(observed_yms)[-12:]:
        mo = int(ym[5:7])
        fixed_total, _ = _scheduled_for_month(mo)
        var_med, _, _ = _variable_band(mo)
        baseline = round(fixed_total + var_med, 2)
        actual = round(actual_by_ym[ym], 2)
        variance = round(actual - baseline, 2)
        actual_vs_baseline.append(
            {
                "month": ym,
                "actual_total": actual,
                "baseline_expected": baseline,
                "variance": variance,
                "variance_pct": _pct_change(baseline, actual),
            }
        )

    return {
        "horizon_months": horizon_months,
        "projected_total": round(sum(float(m["expected_total"]) for m in months_forecast), 2),
        "projected_min": round(sum(float(m["expected_min"]) for m in months_forecast), 2),
        "projected_max": round(sum(float(m["expected_max"]) for m in months_forecast), 2),
        "months": months_forecast,
        "actual_vs_baseline": actual_vs_baseline,
    }
