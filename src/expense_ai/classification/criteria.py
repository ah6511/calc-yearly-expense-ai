"""Declarative criteria for transaction exclusion and categorization."""

import hashlib
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from expense_ai.config import Settings
from expense_ai.models import ExclusionReason, ExpenseCategory

logger = logging.getLogger(__name__)

EXCLUSIONS_FILENAME = "exclusions.json"
CATEGORIES_FILENAME = "categories.json"

EXCLUSION_INSTRUCTIONS = (
    "Classify whether this bank transaction matches one of the excluded transaction types, "
    "or 'other' if it does not match any of them."
)

CATEGORY_INSTRUCTIONS = "Categorize the transaction"


def _parse_criteria_json(raw_text: str, source: str) -> dict[str, str]:
    """Parse and validate a criteria JSON payload into a string-to-string mapping."""
    try:
        data: Any = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid criteria JSON in {source}: {exc}") from exc

    if isinstance(data, dict) and isinstance(data.get("criteria"), dict):
        data = data["criteria"]

    if not isinstance(data, dict) or not data:
        raise ValueError(f"Criteria JSON in {source} must be a non-empty JSON object.")

    parsed: dict[str, str] = {}
    for key, value in data.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValueError(
                f"Criteria JSON in {source} must map string labels to string descriptions."
            )
        parsed[key] = value
    return parsed


def _resolve_local_criteria_path(
    filename: str,
    criterias_dir: str,
    base_dir: Path | None = None,
) -> Path:
    """Resolve a criteria JSON file from base_dir, cwd, or package/repo root."""
    rel = Path(criterias_dir) / filename
    candidates: list[Path] = []
    if base_dir is not None:
        candidates.append(Path(base_dir) / rel)
    cwd_candidate = Path.cwd() / rel
    if cwd_candidate not in candidates:
        candidates.append(cwd_candidate)

    module_path = Path(__file__).resolve()
    # parents[2] -> /var/task in AWS Lambda; parents[3] -> repo root locally
    for parent_idx in (2, 3):
        if len(module_path.parents) > parent_idx:
            candidate = module_path.parents[parent_idx] / rel
            if candidate not in candidates:
                candidates.append(candidate)

    bundled_candidate = module_path.parent / "default_criterias" / filename
    if bundled_candidate not in candidates:
        candidates.append(bundled_candidate)

    for candidate in candidates:
        if candidate.is_file():
            return candidate

    searched = ", ".join(str(p) for p in candidates)
    raise FileNotFoundError(f"Criteria file '{filename}' not found. Searched: {searched}")


def _try_load_from_s3(settings: Settings, key: str) -> dict[str, str] | None:
    """Attempt to load criteria JSON from S3; return None if the object is absent."""
    import boto3
    from botocore.exceptions import ClientError

    bucket_name = settings.resolved_s3_bucket_name
    if not bucket_name:
        return None

    client_kwargs: dict[str, Any] = {
        "service_name": "s3",
        "region_name": settings.aws_region,
    }
    if settings.aws_access_key_id:
        client_kwargs["aws_access_key_id"] = settings.aws_access_key_id
    if settings.aws_secret_access_key:
        client_kwargs["aws_secret_access_key"] = (
            settings.aws_secret_access_key.get_secret_value()
        )
    if settings.aws_session_token:
        client_kwargs["aws_session_token"] = settings.aws_session_token.get_secret_value()

    client = boto3.client(**client_kwargs)
    try:
        response = client.get_object(Bucket=bucket_name, Key=key)
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code in {"NoSuchKey", "404", "NotFound"}:
            logger.info(
                "Criteria s3://%s/%s not found; falling back to local criterias.",
                bucket_name,
                key,
            )
            return None
        raise

    raw_text = response["Body"].read().decode("utf-8")
    return _parse_criteria_json(raw_text, f"s3://{bucket_name}/{key}")


def _try_load_from_gcs(settings: Settings, blob_name: str) -> dict[str, str] | None:
    """Attempt to load criteria JSON from GCS; return None if the object is absent."""
    from expense_ai.storage.gcs import create_gcs_client, get_gcs_not_found_error

    bucket_name = settings.resolved_gcs_bucket_name
    if not bucket_name:
        return None

    not_found_error = get_gcs_not_found_error()
    client = create_gcs_client(settings)
    blob = client.bucket(bucket_name).blob(blob_name)
    try:
        raw_text = blob.download_as_text(encoding="utf-8")
    except not_found_error:
        logger.info(
            "Criteria gs://%s/%s not found; falling back to local criterias.",
            bucket_name,
            blob_name,
        )
        return None

    return _parse_criteria_json(raw_text, f"gs://{bucket_name}/{blob_name}")


def load_criteria(filename: str, settings: Settings | None = None) -> dict[str, str]:
    """Load criteria mapping from cloud storage (when running on cloud) or local JSON file."""
    criterias_dir = settings.criterias_dir if settings is not None else "criterias"
    prefix = criterias_dir.strip("/")
    remote_key = f"{prefix}/{filename}" if prefix else filename

    if settings is not None and settings.run_env == "cloud":
        if settings.cloud_provider == "aws" and settings.resolved_s3_bucket_name:
            loaded = _try_load_from_s3(settings, remote_key)
            if loaded is not None:
                return loaded
        elif settings.cloud_provider == "gcp" and settings.resolved_gcs_bucket_name:
            loaded = _try_load_from_gcs(settings, remote_key)
            if loaded is not None:
                return loaded

    base_dir = Path(settings.base_dir) if settings is not None else None
    path = _resolve_local_criteria_path(filename, criterias_dir, base_dir=base_dir)
    return _parse_criteria_json(path.read_text(encoding="utf-8"), str(path))


def load_exclusion_criteria(settings: Settings | None = None) -> dict[str, str]:
    """Load exclusion criteria from `criterias/exclusions.json`."""
    return load_criteria(EXCLUSIONS_FILENAME, settings=settings)


def load_category_criteria(settings: Settings | None = None) -> dict[str, str]:
    """Load category criteria from `criterias/categories.json`."""
    return load_criteria(CATEGORIES_FILENAME, settings=settings)


if TYPE_CHECKING:
    EXCLUSION_CRITERIA: dict[str, str]
    CATEGORY_CRITERIA: dict[str, str]


def __getattr__(name: str) -> Any:
    if name == "EXCLUSION_CRITERIA":
        return load_exclusion_criteria()
    if name == "CATEGORY_CRITERIA":
        return load_category_criteria()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def validate_criteria_against_enums(
    exclusion_criteria: dict[str, str],
    category_criteria: dict[str, str],
) -> dict[str, list[str]]:
    """Report label drift between JSON criteria files and Python domain enums."""
    enum_exclusions = {e.value for e in ExclusionReason}
    json_exclusions = set(exclusion_criteria)
    enum_categories = {c.value for c in ExpenseCategory}
    json_categories = set(category_criteria)
    return {
        "extra_exclusions": sorted(json_exclusions - enum_exclusions),
        "missing_exclusions": sorted(enum_exclusions - json_exclusions),
        "extra_categories": sorted(json_categories - enum_categories),
        "missing_categories": sorted(enum_categories - json_categories),
    }


def compute_criteria_hash(
    exclusion_criteria: dict[str, str],
    category_criteria: dict[str, str],
) -> str:
    """Return a deterministic short SHA-256 hash for a pair of criteria mappings."""
    canonical = json.dumps(
        {
            "exclusions": exclusion_criteria,
            "categories": category_criteria,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
