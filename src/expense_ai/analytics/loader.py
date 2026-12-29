"""Canonical statement-file selection and loading for local and cloud analytics."""

import json
import logging
import re
from pathlib import Path

from expense_ai.config import Settings
from expense_ai.models import (
    CategorizedTransaction,
    ClassifiedRecord,
    resolve_iso_date,
    transaction_sort_key,
)
from expense_ai.storage.base import StorageBackend
from expense_ai.storage.local import LocalStorage

logger = logging.getLogger(__name__)

_BARE_DATE_STEM_RE = re.compile(r"^(\d{8})$")
_SUFFIXED_DATE_STEM_RE = re.compile(r"^(\d{8})-(.+)$")


def select_canonical_statement_keys(keys: list[str]) -> list[str]:
    """Select canonical statement JSON keys/paths, avoiding legacy bare-date duplicates.

    When both `YYYYMMDD.json` and one or more `YYYYMMDD-<suffix>.json` files exist
    for the same 8-digit statement date, the legacy bare file is skipped while all
    distinct suffixed account files are retained.
    """
    sorted_keys = sorted(keys)
    suffixed_dates: set[str] = set()
    for key in sorted_keys:
        match = _SUFFIXED_DATE_STEM_RE.match(Path(key).stem)
        if match:
            suffixed_dates.add(match.group(1))

    selected: list[str] = []
    for key in sorted_keys:
        stem = Path(key).stem
        bare_match = _BARE_DATE_STEM_RE.match(stem)
        if bare_match and bare_match.group(1) in suffixed_dates:
            logger.info(
                "Skipping legacy statement file %s (superseded by suffixed account file(s)).",
                Path(key).name,
            )
            continue
        selected.append(key)

    return selected


def select_canonical_statement_files(directory: Path) -> list[Path]:
    """Select canonical statement JSON files inside a local directory."""
    if not directory.exists() or not directory.is_dir():
        return []
    keys = [str(p) for p in directory.glob("*.json") if p.is_file()]
    return [Path(k) for k in select_canonical_statement_keys(keys)]


def load_storage_transactions(
    storage: StorageBackend,
    settings: Settings,
) -> tuple[list[CategorizedTransaction], dict[str, list[CategorizedTransaction]]]:
    """Load canonical transaction JSONs from any StorageBackend."""
    keys = select_canonical_statement_keys(storage.list_json_keys(settings.transactions_dir))
    by_statement: dict[str, list[CategorizedTransaction]] = {}
    all_transactions: list[CategorizedTransaction] = []

    for key in keys:
        statement_id = Path(key).stem
        raw_items = json.loads(storage.read_text(key))
        statement_txs: list[CategorizedTransaction] = []
        for item in raw_items:
            tx = CategorizedTransaction.model_validate(item)
            effective_stmt_id = tx.statement_id or statement_id
            effective_iso_date = tx.iso_date or resolve_iso_date(tx.date, effective_stmt_id)
            enriched = tx.model_copy(
                update={
                    "statement_id": effective_stmt_id,
                    "iso_date": effective_iso_date,
                }
            )
            statement_txs.append(enriched)
        statement_txs.sort(key=lambda t: transaction_sort_key(t, statement_id))
        by_statement[statement_id] = statement_txs
        all_transactions.extend(statement_txs)

    all_transactions.sort(key=transaction_sort_key)
    return all_transactions, by_statement


def load_storage_audit_records(
    storage: StorageBackend,
    settings: Settings,
) -> list[ClassifiedRecord]:
    """Load canonical audit JSONs from any StorageBackend."""
    keys = select_canonical_statement_keys(storage.list_json_keys(settings.audit_dir))
    records: list[ClassifiedRecord] = []

    for key in keys:
        statement_id = Path(key).stem
        raw_items = json.loads(storage.read_text(key))
        for item in raw_items:
            rec = ClassifiedRecord.model_validate(item)
            effective_stmt_id = rec.statement_id or statement_id
            effective_iso_date = rec.iso_date or resolve_iso_date(rec.date, effective_stmt_id)
            records.append(
                rec.model_copy(
                    update={
                        "statement_id": effective_stmt_id,
                        "iso_date": effective_iso_date,
                    }
                )
            )

    records.sort(key=transaction_sort_key)
    return records


def load_local_transactions(
    storage: LocalStorage,
) -> tuple[list[CategorizedTransaction], dict[str, list[CategorizedTransaction]]]:
    """Load canonical local transaction JSONs enriched with `statement_id` and `iso_date`."""
    return load_storage_transactions(storage, storage.settings)


def load_local_audit_records(storage: LocalStorage) -> list[ClassifiedRecord]:
    """Load canonical local audit JSONs preserving excluded rows and confidences."""
    return load_storage_audit_records(storage, storage.settings)
