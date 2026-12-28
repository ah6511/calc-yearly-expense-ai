"""Storage backends for reading statement PDFs and saving extracted results."""

from expense_ai.config import Settings, get_settings
from expense_ai.storage.base import StorageBackend
from expense_ai.storage.gcs import GCSStorage
from expense_ai.storage.local import LocalStorage
from expense_ai.storage.s3 import S3Storage


def create_storage(settings: Settings | None = None) -> StorageBackend:
    """Create the storage backend required by `run_env` and `cloud_provider`.

    - `run_env == "local"` -> `LocalStorage`
    - `run_env == "cloud"` and `cloud_provider == "aws"` -> `S3Storage`
    - `run_env == "cloud"` and `cloud_provider == "gcp"` -> `GCSStorage`
    """
    cfg = settings or get_settings()
    if cfg.run_env == "local":
        return LocalStorage(settings=cfg)
    if cfg.cloud_provider == "aws":
        return S3Storage(settings=cfg)
    if cfg.cloud_provider == "gcp":
        return GCSStorage(settings=cfg)
    raise ValueError(
        "CLOUD_PROVIDER ('aws' or 'gcp') must be configured when RUN_ENV is 'cloud'."
    )


__all__ = ["StorageBackend", "LocalStorage", "S3Storage", "GCSStorage", "create_storage"]
