"""Compiled rule and ruleset domain models (Rule Language §1.1, §1.2)."""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from app.domain.constants import FraudFamilyReason, RuleDecision
from app.domain.features import GRADABLE_RESPONSE_FACT_NAMES
from app.rules.ast_nodes import ConditionNode, collect_referenced_identifiers, condition_to_dict
from app.schemas.events import RuleDefaultBlock


@dataclass(frozen=True, slots=True)
class CompiledOutcome:
    """Compiled 'then' block of a rule (Rule Language §1.1, §1.2)."""

    decision: RuleDecision
    reason: FraudFamilyReason
    freeze: bool = False

    def __post_init__(self) -> None:
        # Rule Language §1.2: "then.freeze: Only on DECLINE rules. Not said means false."
        if self.freeze and self.decision != RuleDecision.DECLINE:
            raise ValueError("freeze=True is only permitted on DECLINE rules")

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "decision": self.decision.value,
            "reason": self.reason.value,
            "freeze": self.freeze,
        }
        return payload


@dataclass(frozen=True, slots=True)
class CompiledRule:
    """Immutable compiled representation of a single Night Watch fraud rule."""

    id: str
    priority: int
    enabled: bool
    source_text: str
    when: ConditionNode
    then: CompiledOutcome
    stop: bool
    referenced_facts: tuple[str, ...]

    @classmethod
    def create(
        cls,
        *,
        rule_id: str,
        priority: int,
        enabled: bool,
        source_text: str,
        when: ConditionNode,
        then: CompiledOutcome,
        stop: bool,
    ) -> "CompiledRule":
        return cls(
            id=rule_id,
            priority=priority,
            enabled=enabled,
            source_text=source_text,
            when=when,
            then=then,
            stop=stop,
            referenced_facts=collect_referenced_identifiers(when),
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize into the canonical §1.1 compiled rule structure."""
        return {
            "id": self.id,
            "when": condition_to_dict(self.when),
            "then": self.then.to_dict(),
            "stop": self.stop,
        }


@dataclass(frozen=True, slots=True)
class CompiledRuleset:
    """
    Immutable compiled ruleset ready for O(1) lookup of sorted enabled rules
    and pre-computed response.facts identifiers (CompiledRulesetFactProtocol).
    """

    version: str
    default: RuleDefaultBlock
    rules: tuple[CompiledRule, ...]
    sorted_enabled_rules: tuple[CompiledRule, ...]
    enabled_all_identifiers: tuple[str, ...]
    enabled_gradable_facts: tuple[str, ...]

    @classmethod
    def from_compiled_rules(
        cls,
        *,
        version: str,
        default: RuleDefaultBlock,
        rules: Iterable[CompiledRule],
    ) -> "CompiledRuleset":
        all_rules = tuple(rules)
        # Rule Language §1.2: "Lower is evaluated first. Ties are broken by id in ascending
        # code-point order." "enabled: false: the rule is skipped completely."
        enabled_sorted = tuple(
            sorted(
                (r for r in all_rules if r.enabled),
                key=lambda r: (r.priority, r.id),
            )
        )

        seen_all: set[str] = set()
        ordered_all: list[str] = []
        seen_gradable: set[str] = set()
        ordered_gradable: list[str] = []

        for rule in enabled_sorted:
            for ident in rule.referenced_facts:
                if ident not in seen_all:
                    seen_all.add(ident)
                    ordered_all.append(ident)
                if ident in GRADABLE_RESPONSE_FACT_NAMES and ident not in seen_gradable:
                    seen_gradable.add(ident)
                    ordered_gradable.append(ident)

        return cls(
            version=version,
            default=default,
            rules=all_rules,
            sorted_enabled_rules=enabled_sorted,
            enabled_all_identifiers=tuple(ordered_all),
            enabled_gradable_facts=tuple(ordered_gradable),
        )

    def get_enabled_required_facts(self) -> tuple[str, ...]:
        """Implements CompiledRulesetFactProtocol for FactFeatureEngine."""
        return self.enabled_gradable_facts


__all__ = [
    "CompiledOutcome",
    "CompiledRule",
    "CompiledRuleset",
]
