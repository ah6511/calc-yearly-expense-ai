"""Amazon S3 storage backend with a shared boto3 client and explicit error propagation."""

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

from expense_ai.config import Settings, get_settings
from expense_ai.models import CategorizedTransaction, ClassifiedRecord
from expense_ai.storage.base import StorageBackend
from expense_ai.storage.local import serialize_transactions_csv

logger = logging.getLogger(__name__)


class S3Storage(StorageBackend):
    """Reads PDFs from S3 and writes JSON/CSV results back to S3."""

    def __init__(
        self,
        settings: Settings | None = None,
        s3_client: Any | None = None,
        tmp_dir: Path = Path("/tmp"),
    ) -> None:
        self.settings = settings or get_settings()
        bucket = self.settings.resolved_s3_bucket_name
        if not bucket:
            raise ValueError("S3_BUCKET_NAME must be configured when using S3Storage.")
        self.bucket = bucket
        self.pdf_prefix = self.settings.pdf_dir.strip("/")
        self.transactions_prefix = self.settings.transactions_dir.strip("/")
        self.audit_prefix = self.settings.audit_dir.strip("/")
        self.year_total_prefix = self.settings.year_total_dir.strip("/")
        self.tmp_dir = tmp_dir
        self.client = s3_client or self._create_client()

    @staticmethod
    def _join_key(prefix: str, name: str) -> str:
        clean_prefix = prefix.strip("/")
        clean_name = name.lstrip("/")
        return f"{clean_prefix}/{clean_name}" if clean_prefix else clean_name

    def _normalize_pdf_key(self, pdf_ref: str) -> tuple[str, bool]:
        """Return `(s3_key, is_explicit_uri)` for an S3 PDF reference."""
        ref = pdf_ref.strip()
        if not ref:
            raise ValueError(f"Invalid S3 PDF reference: {pdf_ref!r}")

        if ref.startswith("s3://"):
            without_scheme = ref[len("s3://") :]
            bucket_part, sep, key_part = without_scheme.partition("/")
            if bucket_part != self.bucket:
                raise ValueError(
                    f"S3 URI bucket '{bucket_part}' does not match configured bucket '{self.bucket}'."
                )
            key = key_part.lstrip("/")
            if not sep or not key:
                raise ValueError(f"Invalid S3 PDF URI: {pdf_ref!r}")
            return key, True

        key = ref.lstrip("/")
        if not key:
            raise ValueError(f"Invalid S3 PDF reference: {pdf_ref!r}")
        return key, False

    def _create_client(self) -> Any:
        import boto3

        kwargs: dict[str, Any] = {
            "service_name": "s3",
            "region_name": self.settings.aws_region,
        }
        if self.settings.aws_access_key_id:
            kwargs["aws_access_key_id"] = self.settings.aws_access_key_id
        if self.settings.aws_secret_access_key:
            kwargs["aws_secret_access_key"] = (
                self.settings.aws_secret_access_key.get_secret_value()
            )
        if self.settings.aws_session_token:
            kwargs["aws_session_token"] = self.settings.aws_session_token.get_secret_value()
        return boto3.client(**kwargs)

    def list_pdfs(self, prefix: str | None = None) -> list[str]:
        effective_prefix = self.pdf_prefix if prefix is None else prefix.strip("/")
        list_prefix = f"{effective_prefix}/" if effective_prefix else ""
        keys: list[str] = []
        continuation_token: str | None = None

        while True:
            request_kwargs: dict[str, Any] = {"Bucket": self.bucket, "Prefix": list_prefix}
            if continuation_token is not None:
                request_kwargs["ContinuationToken"] = continuation_token
            response = self.client.list_objects_v2(**request_kwargs)
            keys.extend(
                obj["Key"]
                for obj in response.get("Contents", [])
                if obj["Key"].lower().endswith(".pdf")
            )
            if not response.get("IsTruncated"):
                break
            continuation_token = response.get("NextContinuationToken")
            if not continuation_token:
                break

        keys.sort()
        return keys

    def resolve_local_pdf(self, pdf_ref: str) -> Path:
        local_candidate = Path(pdf_ref)
        if local_candidate.is_file():
            return local_candidate

        key, is_explicit_uri = self._normalize_pdf_key(pdf_ref)
        candidates = (
            [self._join_key(self.pdf_prefix, key), key]
            if not is_explicit_uri and "/" not in key and self.pdf_prefix
            else [key]
        )

        from botocore.exceptions import ClientError

        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        for idx, candidate in enumerate(candidates):
            digest = hashlib.sha256(candidate.encode("utf-8")).hexdigest()[:12]
            dest = self.tmp_dir / f"{digest}_{Path(candidate).name}"
            logger.info("Downloading s3://%s/%s to %s", self.bucket, candidate, dest)
            try:
                self.client.download_file(self.bucket, candidate, str(dest))
                return dest
            except ClientError as exc:
                code = str(exc.response.get("Error", {}).get("Code", ""))
                dest.unlink(missing_ok=True)
                if code in {"404", "NoSuchKey", "NotFound"} and idx < len(candidates) - 1:
                    continue
                raise

        raise FileNotFoundError(f"PDF object not found in s3://{self.bucket}: {pdf_ref}")

    def cleanup_local_pdf(self, local_path: Path) -> None:
        resolved_tmp = self.tmp_dir.resolve()
        resolved_path = local_path.resolve()
        if resolved_path.is_relative_to(resolved_tmp):
            resolved_path.unlink(missing_ok=True)

    def _put_text(self, key: str, body: str) -> str:
        self.client.put_object(Bucket=self.bucket, Key=key, Body=body.encode("utf-8"))
        return f"s3://{self.bucket}/{key}"

    def save_transactions(
        self, statement_id: str, transactions: list[CategorizedTransaction]
    ) -> str:
        payload = json.dumps([tx.model_dump(mode="json") for tx in transactions], indent=4)
        key = self._join_key(self.transactions_prefix, f"{statement_id}.json")
        return self._put_text(key, payload)

    def save_audit_records(self, statement_id: str, records: list[ClassifiedRecord]) -> str:
        payload = json.dumps([rec.model_dump(mode="json") for rec in records], indent=4)
        key = self._join_key(self.audit_prefix, f"{statement_id}.json")
        return self._put_text(key, payload)

    def save_statement_total(self, statement_id: str, transactions_sum: float) -> str:
        payload = json.dumps(
            {
                "statement_id": statement_id,
                "statement_total": transactions_sum,
                "year_total": transactions_sum,
            },
            indent=4,
        )
        key = self._join_key(self.year_total_prefix, f"{statement_id}.json")
        return self._put_text(key, payload)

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
        key = self._join_key(self.transactions_prefix, filename)
        return self._put_text(key, csv_text)

    def list_json_keys(self, directory: str) -> list[str]:
        clean_prefix = directory.strip("/")
        list_prefix = f"{clean_prefix}/" if clean_prefix else ""
        keys: list[str] = []
        continuation_token: str | None = None

        while True:
            request_kwargs: dict[str, Any] = {"Bucket": self.bucket, "Prefix": list_prefix}
            if continuation_token is not None:
                request_kwargs["ContinuationToken"] = continuation_token
            response = self.client.list_objects_v2(**request_kwargs)
            for obj in response.get("Contents", []):
                key = obj["Key"]
                remainder = key[len(list_prefix) :] if list_prefix else key
                if "/" not in remainder and remainder.lower().endswith(".json"):
                    keys.append(key)
            if not response.get("IsTruncated"):
                break
            continuation_token = response.get("NextContinuationToken")
            if not continuation_token:
                break

        keys.sort()
        return keys

    def read_text(self, key: str) -> str:
        response = self.client.get_object(Bucket=self.bucket, Key=key)
        raw: bytes = response["Body"].read()
        return raw.decode("utf-8")

    def save_artifact(
        self,
        key: str,
        data: bytes | str,
        content_type: str = "application/octet-stream",
    ) -> str:
        clean_key = key.lstrip("/")
        body = data if isinstance(data, bytes) else data.encode("utf-8")
        self.client.put_object(
            Bucket=self.bucket,
            Key=clean_key,
            Body=body,
            ContentType=content_type,
        )
        return f"s3://{self.bucket}/{clean_key}"
