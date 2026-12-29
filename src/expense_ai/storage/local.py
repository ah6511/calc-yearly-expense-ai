"""Local filesystem storage backend."""

import csv
import io
import json
from pathlib import Path

from expense_ai.config import Settings, get_settings
from expense_ai.models import CategorizedTransaction, ClassifiedRecord
from expense_ai.storage.base import StorageBackend


class LocalStorage(StorageBackend):
    """Reads PDFs and writes JSON/CSV artifacts on the local filesystem."""

    def __init__(
        self,
        settings: Settings | None = None,
        base_dir: Path | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.base_dir = Path(base_dir) if base_dir is not None else Path(self.settings.base_dir)
        self.pdf_dir = self.base_dir / self.settings.pdf_dir
        self.transactions_dir = self.base_dir / self.settings.transactions_dir
        self.audit_dir = self.base_dir / self.settings.audit_dir
        self.year_total_dir = self.base_dir / self.settings.year_total_dir

    def list_pdfs(self) -> list[str]:
        if not self.pdf_dir.exists() or not self.pdf_dir.is_dir():
            return []
        pdfs = [
            str(p)
            for p in self.pdf_dir.rglob("*")
            if p.is_file() and p.suffix.lower() == ".pdf"
        ]
        pdfs.sort()
        return pdfs

    def resolve_local_pdf(self, pdf_ref: str) -> Path:
        path = Path(pdf_ref)
        if not path.is_absolute() and not path.exists():
            candidate = self.pdf_dir / pdf_ref
            if candidate.exists():
                return candidate
        if not path.exists():
            raise FileNotFoundError(f"PDF file not found: {pdf_ref}")
        return path

    def cleanup_local_pdf(self, local_path: Path) -> None:
        """No-op for local PDFs since no temporary copy is created."""
        return None

    def save_transactions(
        self, statement_id: str, transactions: list[CategorizedTransaction]
    ) -> str:
        self.transactions_dir.mkdir(parents=True, exist_ok=True)
        out_path = self.transactions_dir / f"{statement_id}.json"
        payload = [tx.model_dump(mode="json") for tx in transactions]
        out_path.write_text(json.dumps(payload, indent=4), encoding="utf-8")
        return str(out_path.resolve())

    def save_audit_records(self, statement_id: str, records: list[ClassifiedRecord]) -> str:
        self.audit_dir.mkdir(parents=True, exist_ok=True)
        out_path = self.audit_dir / f"{statement_id}.json"
        payload = [rec.model_dump(mode="json") for rec in records]
        out_path.write_text(json.dumps(payload, indent=4), encoding="utf-8")
        return str(out_path.resolve())

    def save_statement_total(self, statement_id: str, transactions_sum: float) -> str:
        self.year_total_dir.mkdir(parents=True, exist_ok=True)
        out_path = self.year_total_dir / f"{statement_id}.json"
        payload = {
            "statement_id": statement_id,
            "statement_total": transactions_sum,
            "year_total": transactions_sum,
        }
        out_path.write_text(json.dumps(payload, indent=4), encoding="utf-8")
        return str(out_path.resolve())

    def save_year_total(self, statement_id: str, transactions_sum: float) -> str:
        return self.save_statement_total(statement_id, transactions_sum)

    def save_total_withdrawals_csv(
        self,
        transactions: list[CategorizedTransaction],
        *,
        year: str | None = None,
    ) -> str:
        self.transactions_dir.mkdir(parents=True, exist_ok=True)
        filename = f"total_withdrawals_{year}.csv" if year else "total_withdrawals.csv"
        out_path = self.transactions_dir / filename
        out_path.write_text(serialize_transactions_csv(transactions), encoding="utf-8")
        return str(out_path.resolve())

    def list_json_keys(self, directory: str) -> list[str]:
        target_dir = self.base_dir / directory
        if not target_dir.exists() or not target_dir.is_dir():
            return []
        return sorted(str(p) for p in target_dir.glob("*.json") if p.is_file())

    def read_text(self, key: str) -> str:
        path = Path(key)
        if not path.is_absolute() and not path.exists():
            path = self.base_dir / key
        return path.read_text(encoding="utf-8")

    def save_artifact(
        self,
        key: str,
        data: bytes | str,
        content_type: str = "application/octet-stream",
    ) -> str:
        resolved_base = self.base_dir.resolve()
        out_path = (resolved_base / key).resolve()
        if not out_path.is_relative_to(resolved_base):
            raise ValueError(f"Artifact path escapes base directory: {key}")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, bytes):
            out_path.write_bytes(data)
        else:
            out_path.write_text(data, encoding="utf-8")
        return str(out_path)


def serialize_transactions_csv(transactions: list[CategorizedTransaction]) -> str:
    """Serialize categorized transactions to CSV text with provenance headers."""
    fieldnames = [
        "date",
        "description",
        "amount",
        "category",
        "iso_date",
        "statement_id",
        "direction",
        "statement_section",
    ]
    buf = io.StringIO()
    writer = csv.DictWriter(
        buf,
        fieldnames=fieldnames,
        extrasaction="ignore",
        lineterminator="\n",
    )
    writer.writeheader()
    for tx in transactions:
        writer.writerow(tx.model_dump(mode="json"))
    return buf.getvalue()
