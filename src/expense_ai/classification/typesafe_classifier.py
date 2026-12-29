"""TypeSafe System One classifier for transaction exclusion and categorization."""

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from typing import Protocol, TypeVar

from typesafe_sdk import (
    AsyncTypeSafeClient,
    Choice,
    TypeSafeAPIConnectionError,
    TypeSafeClient,
    TypeSafeInternalServerError,
    TypeSafeRateLimitError,
)

from expense_ai.classification.criteria import (
    CATEGORY_INSTRUCTIONS,
    EXCLUSION_INSTRUCTIONS,
    load_category_criteria,
    load_exclusion_criteria,
)
from expense_ai.config import Settings, get_settings
from expense_ai.models import ClassificationResult

logger = logging.getLogger(__name__)

R = TypeVar("R")

# Transient failures worth retrying (rate limits, 5xx, connection errors and timeouts).
RETRYABLE_TYPESAFE_ERRORS: tuple[type[Exception], ...] = (
    TypeSafeRateLimitError,
    TypeSafeInternalServerError,
    TypeSafeAPIConnectionError,
)


def _backoff_delay(attempt: int, base_delay: float) -> float:
    """Exponential backoff with jitter: base * 2^attempt * [0.5, 1.5)."""
    return base_delay * (2**attempt) * (0.5 + random.random())


def call_with_retry(
    fn: Callable[[], R],
    *,
    max_retries: int,
    base_delay: float,
    description: str,
    sleep: Callable[[float], None] = time.sleep,
) -> R:
    """Call `fn`, retrying transient TypeSafe errors with exponential backoff."""
    for attempt in range(max_retries + 1):
        try:
            return fn()
        except RETRYABLE_TYPESAFE_ERRORS as exc:
            if attempt >= max_retries:
                raise
            delay = _backoff_delay(attempt, base_delay)
            logger.warning(
                "TypeSafe call for %r failed (%s); retry %d/%d in %.1fs.",
                description,
                type(exc).__name__,
                attempt + 1,
                max_retries,
                delay,
            )
            sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover


async def call_with_retry_async(
    fn: Callable[[], Awaitable[R]],
    *,
    max_retries: int,
    base_delay: float,
    description: str,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> R:
    """Async variant of `call_with_retry`."""
    for attempt in range(max_retries + 1):
        try:
            return await fn()
        except RETRYABLE_TYPESAFE_ERRORS as exc:
            if attempt >= max_retries:
                raise
            delay = _backoff_delay(attempt, base_delay)
            logger.warning(
                "TypeSafe call for %r failed (%s); retry %d/%d in %.1fs.",
                description,
                type(exc).__name__,
                attempt + 1,
                max_retries,
                delay,
            )
            await sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover


class TransactionClassifier(Protocol):
    """Protocol for classifying transaction descriptions."""

    def classify(self, description: str) -> ClassificationResult:
        """Classify a single transaction description synchronously."""
        ...

    async def classify_many(self, descriptions: list[str]) -> list[ClassificationResult]:
        """Classify a batch of transaction descriptions asynchronously."""
        ...


class TypeSafeClassifier(TransactionClassifier):
    """Transaction classifier powered by TypeSafe AI System One."""

    def __init__(
        self,
        settings: Settings | None = None,
        model: str | None = None,
        api_key: str | None = None,
        exclusion_criteria: dict[str, str] | None = None,
        category_criteria: dict[str, str] | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.model = model or self.settings.typesafe_model
        resolved_key = api_key or (
            self.settings.typesafe_api_key.get_secret_value()
            if self.settings.typesafe_api_key
            else None
        )
        self._api_key = resolved_key
        self.exclusion_criteria = (
            exclusion_criteria
            if exclusion_criteria is not None
            else load_exclusion_criteria(self.settings)
        )
        self.category_criteria = (
            category_criteria
            if category_criteria is not None
            else load_category_criteria(self.settings)
        )
        self._sync_client: TypeSafeClient | None = None

    @property
    def sync_client(self) -> TypeSafeClient:
        if self._sync_client is None:
            self._sync_client = TypeSafeClient(api_key=self._api_key, model=self.model)
        return self._sync_client

    def _build_questions(self) -> dict[str, Choice]:
        return {
            "exclude": Choice(
                instructions=EXCLUSION_INSTRUCTIONS,
                criteria=self.exclusion_criteria,
            ),
            "category": Choice(
                instructions=CATEGORY_INSTRUCTIONS,
                criteria=self.category_criteria,
            ),
        }

    @staticmethod
    def _parse_response(description: str, response: object) -> ClassificationResult:
        choices = getattr(response, "choices", {})
        exclusion = choices["exclude"]
        expense_category = choices["category"]

        result = ClassificationResult(
            exclusion_choice=str(exclusion.choice),
            exclusion_confidence=float(exclusion.confidence),
            exclusion_probabilities=dict(exclusion.probabilities or {}),
            category_choice=str(expense_category.choice),
            category_confidence=float(expense_category.confidence),
            category_probabilities=dict(expense_category.probabilities or {}),
        )
        if result.should_exclude:
            logger.info(
                "Excluded transaction %r -> reason=%s (conf=%.3f), category=%s (conf=%.3f)",
                description,
                result.exclusion_choice,
                result.exclusion_confidence,
                result.category_choice,
                result.category_confidence,
            )
        return result

    def classify(self, description: str) -> ClassificationResult:
        """Classify a single transaction description synchronously."""
        questions = self._build_questions()
        response = call_with_retry(
            lambda: self.sync_client.system_one(state=description, questions=questions),
            max_retries=self.settings.typesafe_max_retries,
            base_delay=self.settings.typesafe_retry_base_delay,
            description=description,
        )
        return self._parse_response(description, response)

    async def classify_many(self, descriptions: list[str]) -> list[ClassificationResult]:
        """Classify multiple transaction descriptions concurrently with bounded concurrency."""
        if not descriptions:
            return []

        semaphore = asyncio.Semaphore(self.settings.typesafe_max_concurrency)
        questions = self._build_questions()

        async with AsyncTypeSafeClient(api_key=self._api_key, model=self.model) as client:

            async def _one(desc: str) -> ClassificationResult:
                async with semaphore:
                    response = await call_with_retry_async(
                        lambda: client.system_one(state=desc, questions=questions),
                        max_retries=self.settings.typesafe_max_retries,
                        base_delay=self.settings.typesafe_retry_base_delay,
                        description=desc,
                    )
                    return self._parse_response(desc, response)

            return list(await asyncio.gather(*(_one(d) for d in descriptions)))


if __name__ == "__main__":
    from expense_ai.logging_config import configure_logging

    configure_logging()
    classifier = TypeSafeClassifier()
    result = classifier.classify("U IL Tuition Pmt ACH Pay 383906943 Web ID: 9376000511")
    assert result.exclusion_choice == "tuition payment"
    logger.info(result)
