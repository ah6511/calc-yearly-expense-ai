"""Unit tests for configure_logging behavior locally and under pre-configured handlers."""

import logging

from expense_ai.logging_config import configure_logging


def test_configure_logging_updates_existing_lambda_root_handler() -> None:
    root = logging.getLogger()
    original_handlers = list(root.handlers)
    original_level = root.level
    try:
        lambda_handler = logging.NullHandler()
        lambda_handler.setLevel(logging.WARNING)
        root.handlers = [lambda_handler]
        root.setLevel(logging.WARNING)

        configure_logging("DEBUG")

        assert root.level == logging.DEBUG
        assert lambda_handler.level == logging.DEBUG
        assert root.handlers == [lambda_handler]
        assert logging.getLogger("httpcore").level == logging.WARNING
        assert logging.getLogger("httpcore2").level == logging.WARNING
        assert logging.getLogger("httpx2").level == logging.WARNING
    finally:
        root.handlers = original_handlers
        root.setLevel(original_level)


def test_configure_logging_falls_back_to_info_on_invalid_level() -> None:
    root = logging.getLogger()
    original_handlers = list(root.handlers)
    original_level = root.level
    try:
        handler = logging.NullHandler()
        root.handlers = [handler]
        root.setLevel(logging.WARNING)

        configure_logging("NOT_A_LEVEL")

        assert root.level == logging.INFO
        assert handler.level == logging.INFO
    finally:
        root.handlers = original_handlers
        root.setLevel(original_level)
