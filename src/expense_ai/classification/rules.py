"""Deterministic merchant rule overrides and content-addressed classification cache."""

import json
import logging
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, model_validator

from expense_ai.analytics.merchants import normalize_merchant
from expense_ai.classification.typesafe_classifier import TransactionClassifier
from expense_ai.config import Settings
from expense_ai.models import ClassificationResult, ExclusionReason, ExpenseCategory

logger = logging.getLogger(__name__)

_UNCACHEABLE_MERCHANT_KEYS: frozenset[str] = frozenset(
    {"check_payment", "atm_withdrawal", "unknown_merchant"}
)


class MerchantRule(BaseModel):
    """User-confirmed deterministic override rule for a merchant or regex pattern."""

    merchant_key: str | None = None
    pattern: str | None = None
    exclude: bool = False
    exclusion_choice: str = ExclusionReason.OTHER.value
    category: str = ExpenseCategory.OTHER.value
    merchant_display: str | None = None

    @model_validator(mode="after")
    def _validate_matcher(self) -> "MerchantRule":
        if not self.merchant_key and not self.pattern:
            raise ValueError("MerchantRule requires at least one of 'merchant_key' or 'pattern'.")
        if self.exclude and self.exclusion_choice == ExclusionReason.OTHER.value:
            self.exclusion_choice = ExclusionReason.DEPOSIT.value
        if self.pattern:
            re.compile(self.pattern, re.IGNORECASE)
        return self


def _resolve_rules_path(settings: Settings | None = None) -> Path:
    base_dir = Path(settings.base_dir) if settings is not None else Path.cwd()
    criterias_dir = settings.criterias_dir if settings is not None else "criterias"
    rules_filename = settings.rules_filename if settings is not None else "rules.json"
    return base_dir / criterias_dir / rules_filename


def load_rules(settings: Settings | None = None, *, path: Path | None = None) -> list[MerchantRule]:
    """Load merchant override rules from JSON; return empty list if absent."""
    rules_path = path if path is not None else _resolve_rules_path(settings)
    if not rules_path.is_file():
        return []
    raw_text = rules_path.read_text(encoding="utf-8")
    data: Any = json.loads(raw_text)
    if isinstance(data, dict) and isinstance(data.get("rules"), list):
        items = data["rules"]
    elif isinstance(data, list):
        items = data
    else:
        raise ValueError(f"Rules file {rules_path} must be a JSON array or {{'rules': [...]}}.")
    return [MerchantRule.model_validate(item) for item in items]


def save_rules(path: Path, rules: list[MerchantRule]) -> Path:
    """Persist merchant override rules to JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = [rule.model_dump(mode="json", exclude_none=True) for rule in rules]
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def promote_rule(path: Path, rule: MerchantRule) -> list[MerchantRule]:
    """Upsert a confirmed rule into `rules.json` by `merchant_key` or `pattern`."""
    existing = load_rules(path=path)
    updated: list[MerchantRule] = []
    replaced = False
    for current in existing:
        same_key = rule.merchant_key is not None and current.merchant_key == rule.merchant_key
        same_pattern = (
            rule.merchant_key is None
            and rule.pattern is not None
            and current.pattern == rule.pattern
        )
        if same_key or same_pattern:
            updated.append(rule)
            replaced = True
        else:
            updated.append(current)
    if not replaced:
        updated.append(rule)
    save_rules(path, updated)
    return updated


def extract_merchant_aliases(rules: list[MerchantRule]) -> dict[str, str]:
    """Extract `{merchant_key: merchant_display}` alias overrides from rules."""
    aliases: dict[str, str] = {}
    for rule in rules:
        if rule.merchant_key and rule.merchant_display:
            aliases[rule.merchant_key] = rule.merchant_display
    return aliases


class RuleCachedClassifier(TransactionClassifier):
    """Two-tier deterministic rule + content-addressed cache wrapper for a classifier."""

    def __init__(
        self,
        delegate: TransactionClassifier,
        *,
        rules: list[MerchantRule] | None = None,
        criteria_hash: str = "default",
        cache_path: Path | None = None,
    ) -> None:
        self.delegate = delegate
        self.rules = list(rules or [])
        self.criteria_hash = criteria_hash
        self.cache_path = cache_path
        self._compiled_patterns: list[tuple[re.Pattern[str], MerchantRule]] = [
            (re.compile(rule.pattern, re.IGNORECASE), rule)
            for rule in self.rules
            if rule.pattern
        ]
        self._rules_by_key: dict[str, MerchantRule] = {
            rule.merchant_key: rule for rule in self.rules if rule.merchant_key
        }
        self._cache: dict[str, ClassificationResult] = self._load_cache()
        self.stats: dict[str, int] = {
            "rule_hits": 0,
            "cache_hits": 0,
            "delegate_calls": 0,
        }

    def _load_cache(self) -> dict[str, ClassificationResult]:
        if self.cache_path is None or not self.cache_path.is_file():
            return {}
        try:
            raw: dict[str, Any] = json.loads(self.cache_path.read_text(encoding="utf-8"))
            return {
                key: ClassificationResult.model_validate(val)
                for key, val in raw.items()
                if isinstance(val, dict)
            }
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            logger.warning("Ignoring unreadable classification cache %s: %s", self.cache_path, exc)
            return {}

    def _save_cache(self) -> None:
        if self.cache_path is None:
            return
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {k: v.model_dump(mode="json") for k, v in sorted(self._cache.items())}
        self.cache_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def _cache_key(self, merchant_key: str) -> str:
        return f"{self.criteria_hash}:{merchant_key}"

    def _match_rule(self, description: str, merchant_key: str) -> MerchantRule | None:
        if merchant_key in self._rules_by_key:
            return self._rules_by_key[merchant_key]
        for pattern, rule in self._compiled_patterns:
            if pattern.search(description):
                return rule
        return None

    @staticmethod
    def _result_from_rule(rule: MerchantRule) -> ClassificationResult:
        exclusion_choice = (
            rule.exclusion_choice if rule.exclude else ExclusionReason.OTHER.value
        )
        return ClassificationResult(
            exclusion_choice=exclusion_choice,
            exclusion_confidence=1.0,
            exclusion_probabilities={exclusion_choice: 1.0},
            category_choice=rule.category,
            category_confidence=1.0,
            category_probabilities={rule.category: 1.0},
        )

    def _resolve_local(self, description: str) -> tuple[ClassificationResult | None, str]:
        merchant_key = normalize_merchant(description).merchant_key
        rule = self._match_rule(description, merchant_key)
        if rule is not None:
            self.stats["rule_hits"] += 1
            return self._result_from_rule(rule), merchant_key
        if merchant_key in _UNCACHEABLE_MERCHANT_KEYS:
            return None, merchant_key
        cache_key = self._cache_key(merchant_key)
        if cache_key in self._cache:
            self.stats["cache_hits"] += 1
            return self._cache[cache_key], merchant_key
        return None, merchant_key

    def classify(self, description: str) -> ClassificationResult:
        """Classify via Tier 1 rules, Tier 2 cache, or Tier 3 delegate."""
        hit, merchant_key = self._resolve_local(description)
        if hit is not None:
            return hit
        self.stats["delegate_calls"] += 1
        result = self.delegate.classify(description)
        if merchant_key not in _UNCACHEABLE_MERCHANT_KEYS:
            self._cache[self._cache_key(merchant_key)] = result
            self._save_cache()
        return result

    async def classify_many(self, descriptions: list[str]) -> list[ClassificationResult]:
        """Classify batch concurrently, forwarding only uncached misses to the delegate."""
        if not descriptions:
            return []

        results: list[ClassificationResult | None] = [None] * len(descriptions)
        miss_indices_by_key: dict[str, list[int]] = {}
        miss_desc_by_key: dict[str, str] = {}
        uncacheable_misses: list[tuple[int, str]] = []

        for idx, desc in enumerate(descriptions):
            hit, merchant_key = self._resolve_local(desc)
            if hit is not None:
                results[idx] = hit
            elif merchant_key in _UNCACHEABLE_MERCHANT_KEYS:
                uncacheable_misses.append((idx, desc))
            else:
                if merchant_key not in miss_desc_by_key:
                    miss_desc_by_key[merchant_key] = desc
                miss_indices_by_key.setdefault(merchant_key, []).append(idx)

        ordered_keys = list(miss_desc_by_key)
        ordered_descs = [miss_desc_by_key[k] for k in ordered_keys]
        uncacheable_descs = [desc for _, desc in uncacheable_misses]
        all_delegate_descs = ordered_descs + uncacheable_descs

        if all_delegate_descs:
            self.stats["delegate_calls"] += len(all_delegate_descs)
            delegate_results = await self.delegate.classify_many(all_delegate_descs)
            split_idx = len(ordered_descs)
            cacheable_results = delegate_results[:split_idx]
            uncacheable_results = delegate_results[split_idx:]

            for key, res in zip(ordered_keys, cacheable_results, strict=True):
                self._cache[self._cache_key(key)] = res
                for idx in miss_indices_by_key[key]:
                    results[idx] = res

            for (idx, _), res in zip(uncacheable_misses, uncacheable_results, strict=True):
                results[idx] = res

            if ordered_keys:
                self._save_cache()

        return [r for r in results if r is not None]
