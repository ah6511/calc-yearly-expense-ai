"""Storage backend protocol for statement inputs and transaction outputs."""

from pathlib import Path
from typing import Protocol

from expense_ai.models import CategorizedTransaction, ClassifiedRecord


class StorageBackend(Protocol):
    """Unified interface for local filesystem, S3, or Google Cloud Storage."""

    def list_pdfs(self) -> list[str]:
        """Return sorted list of PDF identifiers (local paths, S3 keys, or GCS blob names)."""
        ...

    def resolve_local_pdf(self, pdf_ref: str) -> Path:
        """Return a local filesystem Path to the PDF (downloading if necessary)."""
        ...

    def cleanup_local_pdf(self, local_path: Path) -> None:
        """Clean up any temporary file created by `resolve_local_pdf`."""
        ...

    def save_transactions(
        self, statement_id: str, transactions: list[CategorizedTransaction]
    ) -> str:
        """Save categorized transactions JSON for a statement."""
        ...

    def save_audit_records(self, statement_id: str, records: list[ClassifiedRecord]) -> str:
        """Save full audit records (including excluded rows and confidences) JSON."""
        ...

    def save_statement_total(self, statement_id: str, transactions_sum: float) -> str:
        """Save statement total JSON (`{"statement_id": ..., "statement_total": sum, "year_total": sum}`)."""
        ...

    def save_year_total(self, statement_id: str, transactions_sum: float) -> str:
        """Deprecated alias for `save_statement_total`."""
        ...

    def save_total_withdrawals_csv(
        self,
        transactions: list[CategorizedTransaction],
        *,
        year: str | None = None,
    ) -> str:
        """Save aggregated withdrawals CSV (overall or partitioned by calendar year)."""
        ...

    def list_json_keys(self, directory: str) -> list[str]:
        """Return sorted keys/paths of direct-child `*.json` files under `directory`."""
        ...

    def read_text(self, key: str) -> str:
        """Read UTF-8 text content of a stored object or file."""
        ...

    def save_artifact(
        self,
        key: str,
        data: bytes | str,
        content_type: str = "application/octet-stream",
    ) -> str:
        """Persist a JSON or binary artifact (e.g., analytics reports or SQLite DB)."""
        ...
