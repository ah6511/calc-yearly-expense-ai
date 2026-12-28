"""Unit tests for criteria enum validation, rule promotion, and RuleCachedClassifier."""

from pathlib import Path

from tests.conftest import FakeClassifier

from expense_ai.classification import (
    MerchantRule,
    RuleCachedClassifier,
    compute_criteria_hash,
    load_rules,
    promote_rule,
    validate_criteria_against_enums,
)
from expense_ai.models import ClassificationResult, ExclusionReason, ExpenseCategory


def test_validate_criteria_against_enums_reports_drift() -> None:
    clean_excl = {e.value: "desc" for e in ExclusionReason}
    clean_cat = {c.value: "desc" for c in ExpenseCategory}
    assert validate_criteria_against_enums(clean_excl, clean_cat) == {
        "extra_exclusions": [],
        "missing_exclusions": [],
        "extra_categories": [],
        "missing_categories": [],
    }

    drifted_cat = dict(clean_cat)
    drifted_cat.pop(ExpenseCategory.OTHER.value)
    drifted_cat["groceries"] = "Grocery store"
    drift = validate_criteria_against_enums(clean_excl, drifted_cat)
    assert drift["extra_categories"] == ["groceries"]
    assert drift["missing_categories"] == ["other"]


def test_promote_rule_upserts_and_persists(tmp_path: Path) -> None:
    rules_path = tmp_path / "criterias" / "rules.json"
    promote_rule(
        rules_path,
        MerchantRule(
            merchant_key="acme_utility",
            category="utility expense",
            merchant_display="Acme Electric",
        ),
    )
    promote_rule(
        rules_path,
        MerchantRule(
            merchant_key="acme_utility",
            category="communication expense",
            merchant_display="Acme Fiber",
        ),
    )
    loaded = load_rules(path=rules_path)
    assert len(loaded) == 1
    assert loaded[0].category == "communication expense"
    assert loaded[0].merchant_display == "Acme Fiber"


async def test_rule_cached_classifier_tiers_and_criteria_hash_invalidation(
    tmp_path: Path,
) -> None:
    cache_path = tmp_path / "analytics" / "classification_cache.json"
    calls: list[str] = []

    class CountingClassifier(FakeClassifier):
        def classify(self, description: str) -> ClassificationResult:
            calls.append(description)
            return super().classify(description)

        async def classify_many(self, descriptions: list[str]) -> list[ClassificationResult]:
            return [self.classify(d) for d in descriptions]

    delegate = CountingClassifier(
        mapping={
            "City Water PPD ID: 100001": ClassificationResult(
                exclusion_choice="other",
                category_choice="utility expense",
                category_confidence=0.92,
            ),
            "City Water PPD ID: 100002": ClassificationResult(
                exclusion_choice="other",
                category_choice="utility expense",
                category_confidence=0.92,
            ),
        }
    )
    rules = [
        MerchantRule(
            pattern=r"acme payroll",
            exclude=True,
            exclusion_choice="payroll",
            category="other",
        )
    ]
    h1 = compute_criteria_hash({"other": "keep"}, {"utility expense": "u"})
    cached = RuleCachedClassifier(
        delegate,
        rules=rules,
        criteria_hash=h1,
        cache_path=cache_path,
    )

    # Batch has 1 rule hit + 2 descriptions that normalize to the same merchant key.
    batch = await cached.classify_many(
        [
            "ACME PAYROLL PPD ID: 999999",
            "City Water PPD ID: 100001",
            "City Water PPD ID: 100002",
        ]
    )
    assert batch[0].should_exclude is True
    assert batch[0].exclusion_choice == "payroll"
    assert batch[1].category_choice == "utility expense"
    assert batch[2].category_choice == "utility expense"
    assert len(calls) == 1
    assert cached.stats["rule_hits"] == 1

    # New instance with same criteria hash reads persisted cache without calling delegate.
    cached2 = RuleCachedClassifier(
        delegate,
        rules=rules,
        criteria_hash=h1,
        cache_path=cache_path,
    )
    hit = cached2.classify("City Water PPD ID: 100003")
    assert hit.category_choice == "utility expense"
    assert len(calls) == 1
    assert cached2.stats["cache_hits"] == 1

    # Different criteria hash invalidates cache entry and triggers delegate.
    h2 = compute_criteria_hash({"other": "keep"}, {"utility expense": "changed"})
    cached3 = RuleCachedClassifier(
        delegate,
        rules=rules,
        criteria_hash=h2,
        cache_path=cache_path,
    )
    cached3.classify("City Water PPD ID: 100003")
    assert len(calls) == 2
