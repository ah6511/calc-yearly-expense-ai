"""Root entrypoint for GCP Cloud Run Functions (Buildpacks default `main.py`)."""

import sys
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent / "src"
if _SRC_DIR.is_dir() and str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from handlers.cloud_run_handler import (  # noqa: E402
    cloud_run_gcs_event_handler,
    cloud_run_handler,
)

__all__ = ["cloud_run_handler", "cloud_run_gcs_event_handler"]
