"""End-to-end statement extraction, classification, and aggregation pipeline."""

import asyncio
import json
import logging
import re
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from expense_ai.analytics.loader import select_canonical_statement_files
from expense_ai.analytics.runner import run_storage_analytics
from expense_ai.classification import (
    RuleCachedClassifier,
    TransactionClassifier,
    TypeSafeClassifier,
    compute_criteria_hash,
    load_rules,
)
from expense_ai.config import Settings, get_settings
from expense_ai.llm import LLMClient, create_llm_client
from expense_ai.logging_config import configure_logging
from expense_ai.models import (
    CategorizedTransaction,
    ClassificationResult,
    ClassifiedRecord,
    ExclusionReason,
    StatementResult,
    Transaction,
    TransactionDirection,
    Transactions,
    resolve_iso_date,
    resolve_reporting_year,
    transaction_sort_key,
)
from expense_ai.pdf import extract_text_from_pdf, redact_account_ids
from expense_ai.prompts import load_prompt
from expense_ai.storage import LocalStorage, StorageBackend, create_storage
from expense_ai.visuals.runner import run_storage_visuals

logger = logging.getLogger(__name__)

_EIGHT_DIGIT_DATE_RE = re.compile(r"\d{8}")
_GENERIC_STATEMENT_LABELS = {"statement", "statements"}
_DEPOSITS_PROMPT_ADDENDUM = (
    "\n\nAdditional rule:\n"
    "    - Also extract transactions from `DEPOSITS AND ADDITIONS` with "
    '`direction: "credit"` and `statement_section: "DEPOSITS AND ADDITIONS"` '
    "(keeping `amount` positive)."
)


def parse_statement_id(pdf_path: str | Path) -> str:
    """Derive a collision-resistant statement identifier from a statement PDF path.

    Examples:
        `20251125-statements-8506-.pdf` -> `20251125-8506`
        `20251125.pdf` -> `20251125`
    """
    stem = Path(pdf_path).stem
    parts = [p for p in stem.split("-") if p]
    if not parts:
        return stem
    if _EIGHT_DIGIT_DATE_RE.fullmatch(parts[0]):
        for token in parts[1:]:
            if token.lower() not in _GENERIC_STATEMENT_LABELS:
                return f"{parts[0]}-{token}"
    return parts[0]


def _calendar_year_for_transaction(tx: CategorizedTransaction) -> str | None:
    """Return 4-digit reporting year, preferring statement year to keep rollover rows together."""
    return resolve_reporting_year(tx.statement_id, tx.iso_date)


def _build_classified_outputs(
    transactions: list[Transaction],
    results: list[ClassificationResult],
    statement_id: str | None = None,
) -> tuple[list[CategorizedTransaction], list[ClassifiedRecord]]:
    """Build kept categorized transactions and full audit records from classifier results."""
    kept: list[CategorizedTransaction] = []
    audit_records: list[ClassifiedRecord] = []

    for tx, result in zip(transactions, results, strict=True):
        iso_date = resolve_iso_date(tx.date, statement_id)
        is_credit = tx.direction == TransactionDirection.CREDIT
        excluded = result.should_exclude or is_credit
        exclusion_choice = (
            result.exclusion_choice
            if result.should_exclude
            else (ExclusionReason.DEPOSIT.value if is_credit else result.exclusion_choice)
        )

        audit_records.append(
            ClassifiedRecord(
                date=tx.date,
                description=tx.description,
                amount=tx.amount,
                direction=tx.direction,
                statement_section=tx.statement_section,
                iso_date=iso_date,
                statement_id=statement_id,
                excluded=excluded,
                exclusion_choice=exclusion_choice,
                exclusion_confidence=result.exclusion_confidence,
                exclusion_probabilities=result.exclusion_probabilities,
                category_choice=result.category_choice,
                category_confidence=result.category_confidence,
                category_probabilities=result.category_probabilities,
            )
        )

        if not excluded:
            kept.append(
                CategorizedTransaction(
                    date=tx.date,
                    description=tx.description,
                    amount=tx.amount,
                    direction=tx.direction,
                    statement_section=tx.statement_section,
                    category=result.category_choice,
                    iso_date=iso_date,
                    statement_id=statement_id,
                )
            )
        else:
            logger.info(
                "Excluding transaction: %s, reason is %s",
                tx.model_dump(mode="json"),
                exclusion_choice,
            )

    kept.sort(key=lambda t: transaction_sort_key(t, statement_id))
    audit_records.sort(key=lambda r: transaction_sort_key(r, statement_id))
    return kept, audit_records


def rebuild_local_summaries(storage: LocalStorage) -> dict[str, Any]:
    """Rebuild statement totals and per-year CSVs from existing local transaction JSONs.

    Never mutates the source `transactions/*.json` files and makes no API calls.
    """
    if not storage.transactions_dir.exists():
        return {
            "statements_processed": 0,
            "total_transactions": 0,
            "grand_total": 0.0,
            "years": {},
        }

    json_files = select_canonical_statement_files(storage.transactions_dir)
    all_transactions: list[CategorizedTransaction] = []

    for json_path in json_files:
        statement_id = json_path.stem
        raw_items = json.loads(json_path.read_text(encoding="utf-8"))
        statement_txs: list[CategorizedTransaction] = []
        for item in raw_items:
            tx = CategorizedTransaction.model_validate(item)
            effective_stmt_id = tx.statement_id or statement_id
            effective_iso_date = tx.iso_date or resolve_iso_date(tx.date, effective_stmt_id)
            statement_txs.append(
                tx.model_copy(
                    update={
                        "statement_id": effective_stmt_id,
                        "iso_date": effective_iso_date,
                    }
                )
            )

        statement_total = ExpensePipeline.sum_transactions(statement_txs)
        storage.save_statement_total(statement_id, statement_total)
        all_transactions.extend(statement_txs)

    all_transactions.sort(key=transaction_sort_key)
    by_year: dict[str, list[CategorizedTransaction]] = defaultdict(list)
    for tx in all_transactions:
        year = _calendar_year_for_transaction(tx)
        if year is not None:
            by_year[year].append(tx)

    if all_transactions:
        storage.save_total_withdrawals_csv(all_transactions)
        for year in sorted(by_year):
            storage.save_total_withdrawals_csv(by_year[year], year=year)

    years_summary = {
        year: {
            "count": len(by_year[year]),
            "total": ExpensePipeline.sum_transactions(by_year[year]),
        }
        for year in sorted(by_year)
    }
    return {
        "statements_processed": len(json_files),
        "total_transactions": len(all_transactions),
        "grand_total": ExpensePipeline.sum_transactions(all_transactions),
        "years": years_summary,
    }


class ExpensePipeline:
    """Orchestrates PDF extraction, TypeSafe classification, and storage persistence."""

    def __init__(
        self,
        settings: Settings | None = None,
        llm_client: LLMClient | None = None,
        classifier: TransactionClassifier | None = None,
        storage: StorageBackend | None = None,
        pdf_extractor: Callable[[str | Path], str] = extract_text_from_pdf,
        system_prompt: str | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._llm_client = llm_client
        self._classifier = classifier
        self._storage = storage
        self.pdf_extractor = pdf_extractor
        if system_prompt is not None:
            self.system_prompt = system_prompt
        else:
            prompt = load_prompt("extract_transactions.md")
            if self.settings.include_deposits:
                prompt = f"{prompt}{_DEPOSITS_PROMPT_ADDENDUM}"
            self.system_prompt = prompt

    @property
    def llm_client(self) -> LLMClient:
        if self._llm_client is None:
            self._llm_client = create_llm_client(self.settings)
        return self._llm_client

    @property
    def classifier(self) -> TransactionClassifier:
        if self._classifier is None:
            delegate = TypeSafeClassifier(self.settings)
            if self.settings.enable_rule_cache:
                rules = load_rules(self.settings)
                criteria_hash = compute_criteria_hash(
                    delegate.exclusion_criteria, delegate.category_criteria
                )
                cache_path = (
                    Path(self.settings.base_dir)
                    / self.settings.analytics_dir
                    / "classification_cache.json"
                    if self.settings.storage_backend == "local"
                    else None
                )
                self._classifier = RuleCachedClassifier(
                    delegate,
                    rules=rules,
                    criteria_hash=criteria_hash,
                    cache_path=cache_path,
                )
            else:
                self._classifier = delegate
        return self._classifier

    @property
    def storage(self) -> StorageBackend:
        if self._storage is None:
            self._storage = create_storage(self.settings)
        return self._storage

    def extract_transactions(self, pdf_path: str | Path) -> list[Transaction]:
        """Extract raw transactions from a statement PDF via structured LLM call."""
        statement_id = parse_statement_id(pdf_path)
        local_pdf = self.storage.resolve_local_pdf(str(pdf_path))
        try:
            doc_text = redact_account_ids(self.pdf_extractor(local_pdf))
        finally:
            cleanup = getattr(self.storage, "cleanup_local_pdf", None)
            if callable(cleanup):
                cleanup(local_pdf)

        completion = self.llm_client.create_completion(
            response_model=Transactions,
            messages=[
                {"role": "system", "content": self.system_prompt},
                {"role": "user", "content": doc_text},
            ],
        )
        transactions = list(completion.transactions)
        transactions.sort(key=lambda tx: transaction_sort_key(tx, statement_id))
        return transactions

    def classify_transactions(
        self,
        transactions: list[Transaction],
        statement_id: str | None = None,
    ) -> tuple[list[CategorizedTransaction], list[ClassifiedRecord]]:
        """Classify transactions synchronously and return `(kept, audit_records)`."""
        results = [self.classifier.classify(tx.description) for tx in transactions]
        return _build_classified_outputs(transactions, results, statement_id=statement_id)

    async def classify_transactions_async(
        self,
        transactions: list[Transaction],
        statement_id: str | None = None,
    ) -> tuple[list[CategorizedTransaction], list[ClassifiedRecord]]:
        """Classify transactions concurrently and return `(kept, audit_records)`."""
        descriptions = [tx.description for tx in transactions]
        results = await self.classifier.classify_many(descriptions)
        return _build_classified_outputs(transactions, results, statement_id=statement_id)

    def filter_and_categorize(
        self,
        transactions: list[Transaction],
        statement_id: str | None = None,
    ) -> list[CategorizedTransaction]:
        """Classify transactions synchronously and keep non-excluded ones."""
        kept, _ = self.classify_transactions(transactions, statement_id=statement_id)
        return kept

    async def filter_and_categorize_async(
        self,
        transactions: list[Transaction],
        statement_id: str | None = None,
    ) -> list[CategorizedTransaction]:
        """Classify transactions concurrently and keep non-excluded ones."""
        kept, _ = await self.classify_transactions_async(
            transactions, statement_id=statement_id
        )
        return kept

    @staticmethod
    def sum_transactions(transactions: list[CategorizedTransaction]) -> float:
        """Return total sum of transaction amounts rounded to 2 decimal places."""
        return round(sum(tx.amount for tx in transactions), 2)

    def _save_statement_outputs(
        self,
        statement_id: str,
        categorized: list[CategorizedTransaction],
        audit_records: list[ClassifiedRecord],
        total: float,
    ) -> None:
        self.storage.save_transactions(statement_id, categorized)
        save_audit = getattr(self.storage, "save_audit_records", None)
        if callable(save_audit):
            save_audit(statement_id, audit_records)
        save_total = getattr(self.storage, "save_statement_total", None)
        if callable(save_total):
            save_total(statement_id, total)
        else:
            self.storage.save_year_total(statement_id, total)

    def process_statement(self, pdf_ref: str | Path) -> StatementResult:
        """Process a single PDF statement synchronously and persist JSON results."""
        statement_id = parse_statement_id(pdf_ref)
        logger.info("Processing statement %s (%s)", statement_id, pdf_ref)
        raw_transactions = self.extract_transactions(pdf_ref)
        categorized, audit_records = self.classify_transactions(
            raw_transactions, statement_id=statement_id
        )
        total = self.sum_transactions(categorized)

        self._save_statement_outputs(statement_id, categorized, audit_records, total)

        month = statement_id[4:6] if len(statement_id) >= 6 else statement_id
        logger.info("Expense for month %s is %.2f.", month, total)
        return StatementResult(
            statement_id=statement_id,
            transactions=categorized,
            transactions_sum=total,
            excluded_transactions=[r for r in audit_records if r.excluded],
            audit_records=audit_records,
        )

    async def process_statement_async(self, pdf_ref: str | Path) -> StatementResult:
        """Process a single PDF statement asynchronously."""
        statement_id = parse_statement_id(pdf_ref)
        logger.info("Processing statement %s (%s)", statement_id, pdf_ref)
        raw_transactions = await asyncio.to_thread(self.extract_transactions, pdf_ref)
        categorized, audit_records = await self.classify_transactions_async(
            raw_transactions, statement_id=statement_id
        )
        total = self.sum_transactions(categorized)

        await asyncio.to_thread(
            self._save_statement_outputs, statement_id, categorized, audit_records, total
        )

        month = statement_id[4:6] if len(statement_id) >= 6 else statement_id
        logger.info("Expense for month %s is %.2f.", month, total)
        return StatementResult(
            statement_id=statement_id,
            transactions=categorized,
            transactions_sum=total,
            excluded_transactions=[r for r in audit_records if r.excluded],
            audit_records=audit_records,
        )

    async def process_all_statements(
        self, pdf_refs: list[str] | None = None
    ) -> tuple[float, list[CategorizedTransaction]]:
        """Process all discovered PDF statements and write combined & per-year CSVs."""
        refs = pdf_refs if pdf_refs is not None else self.storage.list_pdfs()
        if not refs:
            logger.warning("No PDF statements found to process.")
            return 0.0, []

        semaphore = asyncio.Semaphore(self.settings.max_concurrent_statements)

        async def _bounded_process(ref: str) -> StatementResult:
            async with semaphore:
                return await self.process_statement_async(ref)

        results = await asyncio.gather(*(_bounded_process(ref) for ref in refs))
        total_sum = round(sum(r.transactions_sum for r in results), 2)
        withdrawals = [tx for r in results for tx in r.transactions]
        withdrawals.sort(key=transaction_sort_key)

        logger.info("The number of withdrawals across statements: %d", len(withdrawals))
        logger.info("Total sum of withdrawals across statements: %.2f", total_sum)

        if withdrawals:
            self.storage.save_total_withdrawals_csv(withdrawals)
            by_year: dict[str, list[CategorizedTransaction]] = defaultdict(list)
            for tx in withdrawals:
                year = _calendar_year_for_transaction(tx)
                if year is not None:
                    by_year[year].append(tx)
            for year in sorted(by_year):
                self.storage.save_total_withdrawals_csv(by_year[year], year=year)

        return total_sum, withdrawals

    def rebuild_summaries(self) -> dict[str, Any]:
        """Rebuild statement totals and per-year CSVs for local storage without API calls."""
        if not isinstance(self.storage, LocalStorage):
            raise NotImplementedError(
                "Summary rebuild is currently supported only for LocalStorage."
            )
        return rebuild_local_summaries(self.storage)

    def run_analytics(self, *, confidence_threshold: float = 0.80) -> dict[str, Any]:
        """Compute analytics artifacts and materialize the SQLite store on the active storage."""
        return run_storage_analytics(
            self.storage, self.settings, confidence_threshold=confidence_threshold
        )

    def run_visuals(
        self,
        *,
        year: str | None = None,
        enable_ai_images: bool = False,
        confidence_threshold: float = 0.80,
        include_html: bool = False,
    ) -> dict[str, Any]:
        """Generate SVG charts, Wrapped/Persona cards, broadsheet, and HTML dashboard."""
        return run_storage_visuals(
            self.storage,
            self.settings,
            year=year,
            enable_ai_images=enable_ai_images,
            confidence_threshold=confidence_threshold,
            include_html=include_html,
        )


PipelineMode = Literal["calculate", "analyze", "visualize"]
VALID_PIPELINE_MODES: tuple[str, ...] = ("calculate", "analyze", "visualize")
_FOUR_DIGIT_YEAR_PATTERN = re.compile(r"^\d{4}$")


def run_expense_pipeline(
    *,
    settings: Settings | None = None,
    mode: PipelineMode | str = "calculate",
    pdf_name: str | None = None,
    confidence_threshold: float = 0.80,
    year: str | None = None,
    enable_ai_images: bool = False,
    include_html: bool = False,
    pipeline: ExpensePipeline | None = None,
) -> dict[str, Any]:
    """Run ExpensePipeline in `calculate`, `analyze`, or `visualize` mode and return a summary dict."""
    if not isinstance(mode, str):
        raise ValueError(
            f"Invalid mode {mode!r}. Expected one of: {', '.join(VALID_PIPELINE_MODES)}."
        )
    normalized_mode = mode.strip().lower()
    if normalized_mode not in VALID_PIPELINE_MODES:
        raise ValueError(
            f"Invalid mode {mode!r}. Expected one of: {', '.join(VALID_PIPELINE_MODES)}."
        )

    if (
        isinstance(confidence_threshold, bool)
        or not isinstance(confidence_threshold, int | float)
        or not (0.0 <= float(confidence_threshold) <= 1.0)
    ):
        raise ValueError("'confidence_threshold' must be a number between 0.0 and 1.0.")
    threshold = float(confidence_threshold)

    normalized_year: str | None = None
    if year is not None:
        if not isinstance(year, str) or not _FOUR_DIGIT_YEAR_PATTERN.fullmatch(year.strip()):
            raise ValueError("'year' must be a 4-digit year string (e.g. '2025').")
        normalized_year = year.strip()

    if not isinstance(enable_ai_images, bool):
        raise ValueError("'enable_ai_images' must be a boolean.")

    cfg = settings or get_settings()
    configure_logging(cfg.log_level)
    active_pipeline = pipeline or ExpensePipeline(settings=cfg)

    if normalized_mode == "analyze":
        if pdf_name:
            raise ValueError("'pdf_name' cannot be used when mode is 'analyze'.")
        return active_pipeline.run_analytics(confidence_threshold=threshold)

    if normalized_mode == "visualize":
        if pdf_name:
            raise ValueError("'pdf_name' cannot be used when mode is 'visualize'.")
        return active_pipeline.run_visuals(
            year=normalized_year,
            enable_ai_images=enable_ai_images,
            confidence_threshold=threshold,
            include_html=include_html,
        )

    target_pdf = pdf_name or (cfg.single_file_mode_pdf_name if cfg.single_file_mode else None)
    if target_pdf:
        result = asyncio.run(active_pipeline.process_statement_async(target_pdf))
        month = (
            result.statement_id[4:6]
            if len(result.statement_id) >= 6
            else result.statement_id
        )
        logger.info("Total withdrawals sum for month %s: %.2f", month, result.transactions_sum)
        return {
            "statement_id": result.statement_id,
            "total_expense": result.transactions_sum,
            "transactions_count": len(result.transactions),
        }

    total_sum, withdrawals = asyncio.run(active_pipeline.process_all_statements())
    return {
        "total_expense": total_sum,
        "transactions_count": len(withdrawals),
    }
