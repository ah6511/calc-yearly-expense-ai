"""Google Cloud Storage backend with a shared GCS client and explicit error propagation."""

import json
import logging
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

from expense_ai.config import Settings, get_settings
from expense_ai.models import CategorizedTransaction, ClassifiedRecord
from expense_ai.storage.base import StorageBackend
from expense_ai.storage.local import serialize_transactions_csv

logger = logging.getLogger(__name__)

_GCS_MISSING_DEP_MSG = (
    "google-cloud-storage is required when CLOUD_PROVIDER='gcp'. "
    "Install it with: uv sync --extra gcp (or pip install 'expense-ai[gcp]')."
)


def get_gcs_not_found_error() -> type[Exception]:
    """Return `google.api_core.exceptions.NotFound` with a clear install hint if missing."""
    try:
        from google.api_core.exceptions import NotFound
    except ModuleNotFoundError as exc:
        raise ImportError(_GCS_MISSING_DEP_MSG) from exc
    return NotFound


def create_gcs_client(settings: Settings) -> Any:
    """Create a Google Cloud Storage client using ADC or configured credentials."""
    try:
        import google.auth
        from google.cloud import storage as gcs_storage
    except ModuleNotFoundError as exc:
        raise ImportError(_GCS_MISSING_DEP_MSG) from exc

    client_kwargs: dict[str, Any] = {}
    project = settings.gcp_project

    if settings.google_application_credentials:
        creds_path = str(Path(settings.google_application_credentials).expanduser())
        credentials, detected_project = google.auth.load_credentials_from_file(creds_path)
        client_kwargs["credentials"] = credentials
        client_kwargs["project"] = project or detected_project
    elif project:
        client_kwargs["project"] = project

    return gcs_storage.Client(**client_kwargs)


class GCSStorage(StorageBackend):
    """Reads PDFs from Google Cloud Storage and writes JSON/CSV results back to GCS."""

    def __init__(
        self,
        settings: Settings | None = None,
        gcs_client: Any | None = None,
        tmp_dir: Path | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        bucket = self.settings.resolved_gcs_bucket_name
        if not bucket:
            raise ValueError("GCS_BUCKET_NAME must be configured when using GCSStorage.")
        self.bucket = bucket
        self.pdf_prefix = self.settings.pdf_dir.strip("/")
        self.transactions_prefix = self.settings.transactions_dir.strip("/")
        self.audit_prefix = self.settings.audit_dir.strip("/")
        self.year_total_prefix = self.settings.year_total_dir.strip("/")
        self.tmp_dir = tmp_dir if tmp_dir is not None else Path(tempfile.gettempdir()) / "expense_ai"
        self.client = gcs_client or create_gcs_client(self.settings)

    @staticmethod
    def _join_blob_name(prefix: str, name: str) -> str:
        clean_prefix = prefix.strip("/")
        clean_name = name.lstrip("/")
        return f"{clean_prefix}/{clean_name}" if clean_prefix else clean_name

    def _normalize_pdf_blob_name(self, pdf_ref: str) -> tuple[str, bool]:
        """Return `(blob_name, is_explicit_uri)` for a GCS PDF reference."""
        ref = pdf_ref.strip()
        if not ref:
            raise ValueError(f"Invalid GCS PDF reference: {pdf_ref!r}")

        if ref.startswith("gs://"):
            without_scheme = ref[len("gs://") :]
            bucket_part, sep, blob_part = without_scheme.partition("/")
            if bucket_part != self.bucket:
                raise ValueError(
                    f"GCS URI bucket '{bucket_part}' does not match configured bucket '{self.bucket}'."
                )
            blob_name = blob_part.lstrip("/")
            if not sep or not blob_name:
                raise ValueError(f"Invalid GCS PDF URI: {pdf_ref!r}")
            return blob_name, True

        blob_name = ref.lstrip("/")
        if not blob_name:
            raise ValueError(f"Invalid GCS PDF reference: {pdf_ref!r}")
        return blob_name, False

    def _dest_path_for_blob(self, blob_name: str) -> Path:
        safe_parts = [
            part
            for part in PurePosixPath(blob_name).parts
            if part not in ("", "/", ".", "..")
        ]
        if not safe_parts:
            raise ValueError(f"Invalid GCS blob name: {blob_name!r}")
        dest = self.tmp_dir.joinpath(*safe_parts)
        dest.parent.mkdir(parents=True, exist_ok=True)
        return dest

    def list_pdfs(self, prefix: str | None = None) -> list[str]:
        effective_prefix = self.pdf_prefix if prefix is None else prefix.strip("/")
        blob_prefix = f"{effective_prefix}/" if effective_prefix else None
        blobs = self.client.list_blobs(self.bucket, prefix=blob_prefix)
        names = [
            blob.name
            for blob in blobs
            if isinstance(getattr(blob, "name", None), str)
            and blob.name.lower().endswith(".pdf")
        ]
        names.sort()
        return names

    def resolve_local_pdf(self, pdf_ref: str) -> Path:
        local_candidate = Path(pdf_ref)
        if local_candidate.is_file():
            return local_candidate

        blob_name, is_explicit_uri = self._normalize_pdf_blob_name(pdf_ref)
        candidates = (
            [self._join_blob_name(self.pdf_prefix, blob_name), blob_name]
            if not is_explicit_uri and "/" not in blob_name and self.pdf_prefix
            else [blob_name]
        )

        not_found_error = get_gcs_not_found_error()

        bucket_ref = self.client.bucket(self.bucket)
        for idx, candidate in enumerate(candidates):
            dest = self._dest_path_for_blob(candidate)
            logger.info("Downloading gs://%s/%s to %s", self.bucket, candidate, dest)
            try:
                bucket_ref.blob(candidate).download_to_filename(str(dest))
                return dest
            except not_found_error:
                dest.unlink(missing_ok=True)
                if idx == len(candidates) - 1:
                    raise

        raise FileNotFoundError(f"PDF blob not found in gs://{self.bucket}: {pdf_ref}")

    def cleanup_local_pdf(self, local_path: Path) -> None:
        resolved_tmp = self.tmp_dir.resolve()
        resolved_path = local_path.resolve()
        if resolved_path.is_relative_to(resolved_tmp):
            resolved_path.unlink(missing_ok=True)

    def _put_text(
        self,
        blob_name: str,
        body: str,
        content_type: str = "text/plain; charset=utf-8",
    ) -> str:
        blob = self.client.bucket(self.bucket).blob(blob_name)
        blob.upload_from_string(body.encode("utf-8"), content_type=content_type)
        return f"gs://{self.bucket}/{blob_name}"

    def save_transactions(
        self, statement_id: str, transactions: list[CategorizedTransaction]
    ) -> str:
        payload = json.dumps([tx.model_dump(mode="json") for tx in transactions], indent=4)
        blob_name = self._join_blob_name(self.transactions_prefix, f"{statement_id}.json")
        return self._put_text(
            blob_name, payload, content_type="application/json; charset=utf-8"
        )

    def save_audit_records(self, statement_id: str, records: list[ClassifiedRecord]) -> str:
        payload = json.dumps([rec.model_dump(mode="json") for rec in records], indent=4)
        blob_name = self._join_blob_name(self.audit_prefix, f"{statement_id}.json")
        return self._put_text(
            blob_name, payload, content_type="application/json; charset=utf-8"
        )

    def save_statement_total(self, statement_id: str, transactions_sum: float) -> str:
        payload = json.dumps(
            {
                "statement_id": statement_id,
                "statement_total": transactions_sum,
                "year_total": transactions_sum,
            },
            indent=4,
        )
        blob_name = self._join_blob_name(self.year_total_prefix, f"{statement_id}.json")
        return self._put_text(
            blob_name, payload, content_type="application/json; charset=utf-8"
        )

    def save_year_total(self, statement_id: str, transactions_sum: float) -> str:
        return self.save_statement_total(statement_id, transactions_sum)

    def save_total_withdrawals_csv(
        self,
        transactions: list[CategorizedTransaction],
        *,
        year: str | None = None,
    ) -> str:
        csv_text = serialize_transactions_csv(transactions)
        filename = f"total_withdrawals_{year}.csv" if year else "total_withdrawals.csv"
        blob_name = self._join_blob_name(self.transactions_prefix, filename)
        return self._put_text(blob_name, csv_text, content_type="text/csv; charset=utf-8")

    def list_json_keys(self, directory: str) -> list[str]:
        clean_prefix = directory.strip("/")
        blob_prefix = f"{clean_prefix}/" if clean_prefix else None
        blobs = self.client.list_blobs(self.bucket, prefix=blob_prefix)
        keys: list[str] = []
        for blob in blobs:
            name = getattr(blob, "name", None)
            if not isinstance(name, str):
                continue
            remainder = name[len(blob_prefix) :] if blob_prefix else name
            if "/" not in remainder and remainder.lower().endswith(".json"):
                keys.append(name)
        keys.sort()
        return keys

    def read_text(self, key: str) -> str:
        text: str = self.client.bucket(self.bucket).blob(key).download_as_text(encoding="utf-8")
        return text

    def save_artifact(
        self,
        key: str,
        data: bytes | str,
        content_type: str = "application/octet-stream",
    ) -> str:
        clean_key = key.lstrip("/")
        raw = data if isinstance(data, bytes) else data.encode("utf-8")
        blob = self.client.bucket(self.bucket).blob(clean_key)
        blob.upload_from_string(raw, content_type=content_type)
        return f"gs://{self.bucket}/{clean_key}"
