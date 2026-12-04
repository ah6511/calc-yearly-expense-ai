"""Structured logging configuration."""

import logging
import sys


def configure_logging(level: str = "INFO") -> None:
    """Configure root application logger with consistent formatting."""
    resolved = getattr(logging, level.upper(), None)
    numeric_level = resolved if isinstance(resolved, int) else logging.INFO

    root = logging.getLogger()
    if root.handlers:
        # AWS Lambda pre-attaches a root handler before invoking the handler,
        # which makes logging.basicConfig() a no-op unless levels are updated directly.
        root.setLevel(numeric_level)
        for handler in root.handlers:
            handler.setLevel(numeric_level)
    else:
        logging.basicConfig(
            level=numeric_level,
            format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
            stream=sys.stdout,
        )

    # Reduce noise from third-party libraries
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("httpcore2").setLevel(logging.WARNING)
    logging.getLogger("botocore").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("pypdf").setLevel(logging.CRITICAL)
