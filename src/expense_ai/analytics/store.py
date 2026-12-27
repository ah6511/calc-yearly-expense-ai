"""PII-redacted SQLite analytical store with safe read-only SQL querying."""

import json
import os
import re
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from expense_ai.analytics.insights import RecurringSeries
from expense_ai.analytics.merchants import build_merchant_registry, normalize_merchant
from expense_ai.models import CategorizedTransaction, ClassifiedRecord

_LEADING_COMMENTS_RE = re.compile(r"^(?:\s+|--[^\n]*(?:\n|$)|/\*.*?\*/)*", re.DOTALL)
_FORBIDDEN_SQL_RE = re.compile(
    r"\b(?:INSERT|UPDATE|DELETE|DROP|ALTER|ATTACH|DETACH|PRAGMA|CREATE|REPLACE|VACUUM|REINDEX)\b",
    re.IGNORECASE,
)

_SCHEMA_SQL = """
CREATE TABLE statements (
    statement_id TEXT PRIMARY KEY,
    tx_count INTEGER NOT NULL,
    total_amount REAL NOT NULL,
    first_date TEXT,
    last_date TEXT
);

CREATE TABLE transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    statement_id TEXT NOT NULL,
    iso_date TEXT,
    calendar_year TEXT,
    calendar_month TEXT,
    display_date TEXT NOT NULL,
    merchant_key TEXT NOT NULL,
    merchant_display TEXT NOT NULL,
    payment_rail TEXT NOT NULL,
    category TEXT NOT NULL,
    direction TEXT NOT NULL,
    statement_section TEXT,
    amount REAL NOT NULL,
    signed_amount REAL NOT NULL,
    redacted_description TEXT NOT NULL
);

CREATE TABLE classification_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    statement_id TEXT,
    iso_date TEXT,
    calendar_year TEXT,
    merchant_key TEXT NOT NULL,
    merchant_display TEXT NOT NULL,
    payment_rail TEXT NOT NULL,
    amount REAL NOT NULL,
    direction TEXT NOT NULL,
    excluded INTEGER NOT NULL,
    exclusion_choice TEXT NOT NULL,
    exclusion_confidence REAL NOT NULL,
    category_choice TEXT NOT NULL,
    category_confidence REAL NOT NULL,
    redacted_description TEXT NOT NULL
);

CREATE TABLE merchants (
    merchant_key TEXT PRIMARY KEY,
    merchant_display TEXT NOT NULL,
    payment_rail TEXT NOT NULL,
    primary_category TEXT NOT NULL,
    tx_count INTEGER NOT NULL,
    total_amount REAL NOT NULL,
    avg_amount REAL NOT NULL,
    median_amount REAL NOT NULL,
    first_seen TEXT,
    last_seen TEXT
);

CREATE TABLE recurring_series (
    merchant_key TEXT PRIMARY KEY,
    merchant_display TEXT NOT NULL,
    category TEXT NOT NULL,
    payment_rail TEXT NOT NULL,
    cadence TEXT NOT NULL,
    pattern_type TEXT NOT NULL,
    baseline_amount REAL NOT NULL,
    latest_amount REAL NOT NULL,
    pct_change REAL NOT NULL,
    occurrences INTEGER NOT NULL,
    typical_day_of_month INTEGER,
    observed_months_json TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    duplicate_cycles_json TEXT NOT NULL,
    missed_cycles INTEGER NOT NULL
);

CREATE INDEX idx_tx_year ON transactions (calendar_year);
CREATE INDEX idx_tx_category ON transactions (category);
CREATE INDEX idx_tx_merchant ON transactions (merchant_key);
CREATE INDEX idx_tx_statement ON transactions (statement_id);
CREATE INDEX idx_audit_excluded ON classification_audit (excluded);

CREATE VIEW v_monthly_spending AS
SELECT
    calendar_year,
    calendar_month,
    COUNT(*) AS tx_count,
    ROUND(SUM(amount), 2) AS total_amount
FROM transactions
WHERE calendar_year IS NOT NULL AND calendar_month IS NOT NULL
GROUP BY calendar_year, calendar_month
ORDER BY calendar_year, calendar_month;

CREATE VIEW v_yearly_category_summary AS
SELECT
    calendar_year,
    category,
    COUNT(*) AS tx_count,
    ROUND(SUM(amount), 2) AS total_amount,
    ROUND(AVG(amount), 2) AS avg_amount
FROM transactions
WHERE calendar_year IS NOT NULL
GROUP BY calendar_year, category
ORDER BY calendar_year, total_amount DESC;

CREATE VIEW v_merchant_summary AS
SELECT
    merchant_key,
    merchant_display,
    payment_rail,
    primary_category,
    tx_count,
    ROUND(total_amount, 2) AS total_amount,
    ROUND(avg_amount, 2) AS avg_amount,
    ROUND(median_amount, 2) AS median_amount,
    first_seen,
    last_seen
FROM merchants
ORDER BY total_amount DESC;
"""


def build_analytics_db(
    db_path: Path,
    *,
    transactions: list[CategorizedTransaction],
    audit_records: list[ClassifiedRecord],
    recurring_series: list[RecurringSeries],
    aliases: dict[str, str] | None = None,
) -> Path:
    """Atomically materialize a PII-redacted SQLite analytics database."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{db_path.stem}_", suffix=".tmp", dir=db_path.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)

    try:
        conn = sqlite3.connect(tmp_path)
        try:
            conn.executescript(_SCHEMA_SQL)

            stmt_agg: dict[str, list[CategorizedTransaction]] = {}
            tx_rows: list[tuple[Any, ...]] = []
            for tx in transactions:
                stmt_id = tx.statement_id or "unknown"
                stmt_agg.setdefault(stmt_id, []).append(tx)
                norm = normalize_merchant(
                    tx.description,
                    statement_section=tx.statement_section,
                    aliases=aliases,
                )
                cal_year = tx.iso_date[:4] if tx.iso_date and len(tx.iso_date) >= 4 else None
                cal_month = tx.iso_date[:7] if tx.iso_date and len(tx.iso_date) >= 7 else None
                tx_rows.append(
                    (
                        stmt_id,
                        tx.iso_date,
                        cal_year,
                        cal_month,
                        tx.date,
                        norm.merchant_key,
                        norm.merchant_display,
                        norm.payment_rail.value,
                        tx.category,
                        tx.direction.value,
                        tx.statement_section,
                        round(tx.amount, 2),
                        round(tx.signed_amount, 2),
                        norm.redacted_description,
                    )
                )

            stmt_rows: list[tuple[Any, ...]] = []
            for stmt_id, items in sorted(stmt_agg.items()):
                dates = sorted(d for d in (t.iso_date for t in items) if d)
                stmt_rows.append(
                    (
                        stmt_id,
                        len(items),
                        round(sum(t.amount for t in items), 2),
                        dates[0] if dates else None,
                        dates[-1] if dates else None,
                    )
                )

            audit_rows: list[tuple[Any, ...]] = []
            for rec in audit_records:
                norm = normalize_merchant(
                    rec.description,
                    statement_section=rec.statement_section,
                    aliases=aliases,
                )
                cal_year = rec.iso_date[:4] if rec.iso_date and len(rec.iso_date) >= 4 else None
                audit_rows.append(
                    (
                        rec.statement_id,
                        rec.iso_date,
                        cal_year,
                        norm.merchant_key,
                        norm.merchant_display,
                        norm.payment_rail.value,
                        round(rec.amount, 2),
                        rec.direction.value,
                        1 if rec.excluded else 0,
                        rec.exclusion_choice,
                        round(rec.exclusion_confidence, 4),
                        rec.category_choice,
                        round(rec.category_confidence, 4),
                        norm.redacted_description,
                    )
                )

            registry = build_merchant_registry(transactions, aliases=aliases)
            merchant_rows = [
                (
                    item["merchant_key"],
                    item["merchant_display"],
                    item["payment_rail"],
                    item["primary_category"],
                    item["tx_count"],
                    item["total_amount"],
                    item["avg_amount"],
                    item["median_amount"],
                    item["first_seen"],
                    item["last_seen"],
                )
                for item in registry
            ]

            series_rows = [
                (
                    s.merchant_key,
                    s.merchant_display,
                    s.category,
                    s.payment_rail,
                    s.cadence,
                    s.pattern_type,
                    s.baseline_amount,
                    s.latest_amount,
                    s.pct_change,
                    s.occurrences,
                    s.typical_day_of_month,
                    json.dumps(s.observed_months),
                    s.first_seen,
                    s.last_seen,
                    json.dumps(s.duplicate_cycles),
                    s.missed_cycles,
                )
                for s in recurring_series
            ]

            conn.executemany(
                "INSERT INTO statements VALUES (?, ?, ?, ?, ?)",
                stmt_rows,
            )
            conn.executemany(
                """
                INSERT INTO transactions (
                    statement_id, iso_date, calendar_year, calendar_month, display_date,
                    merchant_key, merchant_display, payment_rail, category, direction,
                    statement_section, amount, signed_amount, redacted_description
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                tx_rows,
            )
            conn.executemany(
                """
                INSERT INTO classification_audit (
                    statement_id, iso_date, calendar_year, merchant_key, merchant_display,
                    payment_rail, amount, direction, excluded, exclusion_choice,
                    exclusion_confidence, category_choice, category_confidence, redacted_description
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                audit_rows,
            )
            conn.executemany(
                "INSERT INTO merchants VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                merchant_rows,
            )
            conn.executemany(
                "INSERT INTO recurring_series VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                series_rows,
            )
            conn.commit()
        finally:
            conn.close()

        os.replace(tmp_path, db_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return db_path


def open_readonly_connection(db_path: Path) -> sqlite3.Connection:
    """Open an existing SQLite analytics database in strict read-only mode."""
    resolved = db_path.resolve()
    uri = f"file:{resolved.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def _validate_readonly_sql(sql: str) -> str:
    stripped = _LEADING_COMMENTS_RE.sub("", sql, count=1).strip()
    if not stripped:
        raise ValueError("SQL query must not be empty.")
    # Allow a single optional trailing semicolon, reject any internal semicolon.
    normalized = stripped[:-1].strip() if stripped.endswith(";") else stripped
    if ";" in normalized:
        raise ValueError("Only a single read-only SELECT/WITH statement is allowed.")
    upper = normalized.upper()
    if not (upper.startswith("SELECT ") or upper.startswith("SELECT\n") or upper.startswith("WITH ") or upper.startswith("WITH\n")):
        raise ValueError("Only read-only SELECT or WITH queries are allowed.")
    if _FORBIDDEN_SQL_RE.search(normalized):
        raise ValueError("Query contains forbidden mutating or schema SQL keywords.")
    return normalized


def run_readonly_sql(
    db_path: Path,
    sql: str,
    params: tuple[Any, ...] = (),
) -> list[dict[str, Any]]:
    """Execute a validated read-only SQL query and return rows as dictionaries."""
    safe_sql = _validate_readonly_sql(sql)
    conn = open_readonly_connection(db_path)
    try:
        cursor = conn.execute(safe_sql, params)
        return [dict(row) for row in cursor.fetchall()]
    finally:
        conn.close()


def query_yearly_summary(db_path: Path) -> list[dict[str, Any]]:
    """Return yearly transaction count and total spending summary."""
    return run_readonly_sql(
        db_path,
        """
        SELECT calendar_year, COUNT(*) AS tx_count, ROUND(SUM(amount), 2) AS total_amount
        FROM transactions
        WHERE calendar_year IS NOT NULL
        GROUP BY calendar_year
        ORDER BY calendar_year
        """,
    )


def query_top_merchants(
    db_path: Path,
    *,
    year: str | None = None,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Return top merchants ranked by spend (optionally filtered to a calendar year)."""
    if year is not None:
        return run_readonly_sql(
            db_path,
            """
            SELECT merchant_key, merchant_display, payment_rail, category,
                   COUNT(*) AS tx_count, ROUND(SUM(amount), 2) AS total_amount
            FROM transactions
            WHERE calendar_year = ?
            GROUP BY merchant_key, merchant_display, payment_rail, category
            ORDER BY total_amount DESC
            LIMIT ?
            """,
            (year, limit),
        )
    return run_readonly_sql(
        db_path,
        """
        SELECT merchant_key, merchant_display, payment_rail, primary_category AS category,
               tx_count, total_amount
        FROM v_merchant_summary
        LIMIT ?
        """,
        (limit,),
    )


def query_search_transactions(
    db_path: Path,
    *,
    query: str | None = None,
    year: str | None = None,
    category: str | None = None,
    min_amount: float | None = None,
) -> list[dict[str, Any]]:
    """Search PII-redacted transactions with optional structured filters."""
    clauses: list[str] = []
    params: list[Any] = []
    if query:
        like_term = f"%{query}%"
        clauses.append("(merchant_display LIKE ? OR redacted_description LIKE ?)")
        params.extend([like_term, like_term])
    if year:
        clauses.append("calendar_year = ?")
        params.append(year)
    if category:
        clauses.append("category = ?")
        params.append(category)
    if min_amount is not None:
        clauses.append("amount >= ?")
        params.append(min_amount)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"""
        SELECT iso_date, statement_id, merchant_key, merchant_display, payment_rail,
               category, direction, amount, redacted_description
        FROM transactions
        {where_sql}
        ORDER BY iso_date, id
    """
    return run_readonly_sql(db_path, sql, tuple(params))
