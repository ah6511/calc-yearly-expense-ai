"""Transaction classification criteria, rule cache, and TypeSafe classifier."""

from typing import TYPE_CHECKING, Any

from expense_ai.classification import criteria as _criteria
from expense_ai.classification.criteria import (
    compute_criteria_hash,
    load_category_criteria,
    load_exclusion_criteria,
    validate_criteria_against_enums,
)
from expense_ai.classification.rules import (
    MerchantRule,
    RuleCachedClassifier,
    extract_merchant_aliases,
    load_rules,
    promote_rule,
    save_rules,
)
from expense_ai.classification.typesafe_classifier import (
    TransactionClassifier,
    TypeSafeClassifier,
)

if TYPE_CHECKING:
    CATEGORY_CRITERIA: dict[str, str]
    EXCLUSION_CRITERIA: dict[str, str]


def __getattr__(name: str) -> Any:
    if name in ("EXCLUSION_CRITERIA", "CATEGORY_CRITERIA"):
        return getattr(_criteria, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "CATEGORY_CRITERIA",
    "EXCLUSION_CRITERIA",
    "MerchantRule",
    "RuleCachedClassifier",
    "TransactionClassifier",
    "TypeSafeClassifier",
    "compute_criteria_hash",
    "extract_merchant_aliases",
    "load_category_criteria",
    "load_exclusion_criteria",
    "load_rules",
    "promote_rule",
    "save_rules",
    "validate_criteria_against_enums",
]
