"""Domain models and schemas for bank transactions and classifications."""

import datetime
import re
from enum import StrEnum

from pydantic import BaseModel, Field, field_validator

_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_FULL_SLASH_DATE_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})$")
_SHORT_SLASH_DATE_RE = re.compile(r"^(\d{1,2})/(\d{1,2})$")
_STATEMENT_DATE_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})")
_STATEMENT_YEAR_RE = re.compile(r"^(\d{4})")
_STATEMENT_MONTH_RE = re.compile(r"^\d{4}(\d{2})")


class ExclusionReason(StrEnum):
    """Reason for excluding or keeping a transaction."""

    PAYMENT_FROM = "payment from"
    PAYROLL = "payroll"
    COLLEGE_SAVINGS = "college savings"
    INVESTMENT = "investment"
    RENT_PAYMENT = "rent payment"
    TUITION_PAYMENT = "tuition payment"
    TAX_REFUND = "tax refund"
    DEPOSIT = "deposit"
    PI_PAYMENT = "pi payment"
    SIMPLEBILLS_PAYMENT = "simplebills payment"
    OTHER = "other"


class ExpenseCategory(StrEnum):
    """Transaction expense category returned by classifier."""

    WITHDRAWAL = "withdrawal"
    CREDIT_CARD_PAYMENT = "credit card payment"
    ZELLE_PAYMENT = "zelle payment"
    UTILITY_PAYMENT = "utility expense"
    COMMUNICATION_PAYMENT = "communication expense"
    MORTGAGE_PAYMENT = "mortgage expense"
    HOA_PAYMENT = "hoa expense"
    PROPERTY_TAX_PAYMENT = "property tax expense"
    OTHER = "other"


class TransactionDirection(StrEnum):
    """Cash-flow direction for a bank transaction."""

    DEBIT = "debit"
    CREDIT = "credit"


def resolve_iso_date(tx_date: str, statement_id: str | None = None) -> str | None:
    """Resolve a transaction date string into an ISO-8601 date (`YYYY-MM-DD`).

    Handles `YYYY-MM-DD`, `MM/DD/YYYY`, `MM/DD/YY`, and `MM/DD` (inferring year
    from `statement_id` including Dec/Jan calendar-year rollover).
    """
    cleaned = tx_date.strip()
    if _ISO_DATE_RE.fullmatch(cleaned):
        try:
            return datetime.date.fromisoformat(cleaned).isoformat()
        except ValueError:
            return None

    full_match = _FULL_SLASH_DATE_RE.fullmatch(cleaned)
    if full_match:
        month, day, raw_year = (
            int(full_match.group(1)),
            int(full_match.group(2)),
            full_match.group(3),
        )
        year = 2000 + int(raw_year) if len(raw_year) == 2 else int(raw_year)
        try:
            return datetime.date(year, month, day).isoformat()
        except ValueError:
            return None

    short_match = _SHORT_SLASH_DATE_RE.fullmatch(cleaned)
    if short_match and statement_id:
        stmt_match = _STATEMENT_DATE_RE.match(statement_id.strip())
        if stmt_match:
            stmt_year, stmt_month = int(stmt_match.group(1)), int(stmt_match.group(2))
            tx_month, tx_day = int(short_match.group(1)), int(short_match.group(2))
            if tx_month - stmt_month >= 6:
                year = stmt_year - 1
            elif stmt_month - tx_month >= 6:
                year = stmt_year + 1
            else:
                year = stmt_year
            try:
                return datetime.date(year, tx_month, tx_day).isoformat()
            except ValueError:
                return None

    return None


def resolve_reporting_year(
    statement_id: str | None,
    iso_date: str | None = None,
) -> str | None:
    """Resolve the reporting year for grouping, preferring statement year over rollover date."""
    if statement_id:
        match = _STATEMENT_YEAR_RE.match(statement_id.strip())
        if match:
            return match.group(1)
    if iso_date and len(iso_date) >= 4 and iso_date[:4].isdigit():
        return iso_date[:4]
    return None


def resolve_reporting_month(
    statement_id: str | None,
    iso_date: str | None = None,
) -> str | None:
    """Resolve the reporting month (`MM`) for grouping, preferring statement month."""
    if statement_id:
        match = _STATEMENT_MONTH_RE.match(statement_id.strip())
        if match and 1 <= int(match.group(1)) <= 12:
            return match.group(1)
    if iso_date and len(iso_date) >= 7 and iso_date[5:7].isdigit():
        month = int(iso_date[5:7])
        if 1 <= month <= 12:
            return iso_date[5:7]
    return None


class Transaction(BaseModel):
    """Bank transaction extracted from a statement."""

    date: str = Field(description="Bank transaction date")
    description: str = Field(description="Bank transaction description")
    amount: float = Field(
        description="Bank transaction amount as a positive number (no negative sign)"
    )
    direction: TransactionDirection = Field(
        default=TransactionDirection.DEBIT,
        description="Cash-flow direction: 'debit' for withdrawals/outflows, 'credit' for deposits/refunds",
    )
    statement_section: str | None = Field(
        default=None,
        description="Optional source statement section name",
    )

    @field_validator("direction", mode="before")
    @classmethod
    def coerce_direction(cls, v: object) -> object:
        if isinstance(v, TransactionDirection):
            return v
        if isinstance(v, str):
            normalized = v.strip().lower()
            try:
                return TransactionDirection(normalized)
            except ValueError:
                return v
        return v

    @field_validator("amount")
    @classmethod
    def make_positive(cls, v: float) -> float:
        return abs(v)

    @property
    def signed_amount(self) -> float:
        """Return negative amount for debits and positive amount for credits."""
        return -self.amount if self.direction == TransactionDirection.DEBIT else self.amount


class Transactions(BaseModel):
    """List of bank transactions returned by LLM extraction."""

    transactions: list[Transaction] = Field(description="List of bank transactions")


class CategorizedTransaction(Transaction):
    """Bank transaction enriched with an expense category and provenance metadata."""

    category: str = Field(description="Transaction category")
    iso_date: str | None = Field(
        default=None,
        description="Resolved ISO-8601 date (YYYY-MM-DD)",
    )
    statement_id: str | None = Field(
        default=None,
        description="Source statement identifier",
    )


class ClassificationResult(BaseModel):
    """Typed result from transaction exclusion and category classification."""

    exclusion_choice: str
    exclusion_confidence: float = 1.0
    exclusion_probabilities: dict[str, float] = Field(default_factory=dict)
    category_choice: str
    category_confidence: float = 1.0
    category_probabilities: dict[str, float] = Field(default_factory=dict)

    @property
    def should_exclude(self) -> bool:
        """Return True if the transaction should be excluded from expenses."""
        return self.exclusion_choice != ExclusionReason.OTHER.value


class ClassifiedRecord(Transaction):
    """Full audit record preserving excluded rows and classifier telemetry."""

    iso_date: str | None = None
    statement_id: str | None = None
    excluded: bool
    exclusion_choice: str
    exclusion_confidence: float = 1.0
    exclusion_probabilities: dict[str, float] = Field(default_factory=dict)
    category_choice: str
    category_confidence: float = 1.0
    category_probabilities: dict[str, float] = Field(default_factory=dict)


class StatementResult(BaseModel):
    """Processed result for a single bank statement PDF."""

    statement_id: str
    transactions: list[CategorizedTransaction]
    transactions_sum: float
    excluded_transactions: list[ClassifiedRecord] = Field(default_factory=list)
    audit_records: list[ClassifiedRecord] = Field(default_factory=list)


def transaction_sort_key(
    tx: Transaction,
    statement_id: str | None = None,
) -> tuple[str, str, str]:
    """Return a chronological sort key resolving Dec/Jan rollover dates."""
    tx_statement_id: str | None = getattr(tx, "statement_id", None)
    effective_statement_id = statement_id or tx_statement_id
    tx_iso_date: str | None = getattr(tx, "iso_date", None)
    date_key = tx_iso_date or resolve_iso_date(tx.date, effective_statement_id) or tx.date
    return (date_key, tx_statement_id or "", tx.description)
