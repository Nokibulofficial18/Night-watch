"""Strict AST condition evaluator and Step-4 RuleEvaluator implementation (§1.2 - §1.5)."""

from collections.abc import Callable
from typing import Any
import unicodedata

from app.domain.constants import MONEY_OUT_EVENT_TYPES
from app.domain.features import FactFeatureEngine
from app.domain.ledger import MoneyOutEvent
from app.domain.ledger_models import RuleEvaluationResult
from app.rules.aggregation import aggregate_matched_rules
from app.rules.ast_nodes import (
    AllCondition,
    AnyCondition,
    ConditionNode,
    LeafCondition,
    NotCondition,
    Operator,
)
from app.rules.models import CompiledRule, CompiledRuleset
from app.storage.base import SessionState

FactLookupFn = Callable[[str], Any]


def _json_scalar_kind(value: Any) -> str:
    """
    Classify a Python value into its strict JSON scalar type.
    CRITICAL (Rule Language §1.4): booleans are NOT numbers (type(True) is bool != int),
    and floats are never valid rule integers.
    """
    if value is None:
        return "null"
    val_type = type(value)
    if val_type is bool:
        return "bool"
    if val_type is int:
        return "int"
    if val_type is str:
        return "str"
    return "other"


def _nfc_lower(text: str) -> str:
    """Apply Unicode NFC normalization followed by lower-casing (Rule Language §1.4)."""
    return unicodedata.normalize("NFC", text).lower()


def evaluate_operator(op: Operator, fact_value: Any, target_value: Any) -> bool:
    """
    Evaluate one of the 10 official operators with strict JSON typing and missing-fact
    propagation (Rule Language §1.4, page 5).
    Never raises an error on missing values or type mismatches; always returns strict bool.
    """
    if op == Operator.IS_MISSING:
        return fact_value is None

    # Rule Language §1.4 Wanted Box:
    # "For every operator except is_missing, the leaf is false if the fact is missing, null,
    # or of a type the operator or value does not accept. This includes neq and not_in."
    if fact_value is None:
        return False

    fact_kind = _json_scalar_kind(fact_value)
    if fact_kind not in ("int", "bool", "str"):
        return False

    if op == Operator.EQ:
        target_kind = _json_scalar_kind(target_value)
        if fact_kind != target_kind:
            return False
        return bool(fact_value == target_value)

    if op == Operator.NEQ:
        target_kind = _json_scalar_kind(target_value)
        if fact_kind != target_kind:
            return False
        return bool(fact_value != target_value)

    if op in (Operator.GT, Operator.GTE, Operator.LT, Operator.LTE):
        if fact_kind != "int" or _json_scalar_kind(target_value) != "int":
            return False
        if op == Operator.GT:
            return bool(fact_value > target_value)
        if op == Operator.GTE:
            return bool(fact_value >= target_value)
        if op == Operator.LT:
            return bool(fact_value < target_value)
        return bool(fact_value <= target_value)

    if op == Operator.IN:
        if not isinstance(target_value, (list, tuple)):
            return False
        for elem in target_value:
            if _json_scalar_kind(elem) == fact_kind and fact_value == elem:
                return True
        return False

    if op == Operator.NOT_IN:
        if not isinstance(target_value, (list, tuple)):
            return False
        for elem in target_value:
            if _json_scalar_kind(elem) == fact_kind and fact_value == elem:
                return False
        return True

    if op == Operator.CONTAINS_ANY:
        if fact_kind != "str" or not isinstance(target_value, (list, tuple)):
            return False
        if not all(type(elem) is str for elem in target_value):
            return False
        if not target_value:
            return False
        normalized_haystack = _nfc_lower(fact_value)
        return any(_nfc_lower(needle) in normalized_haystack for needle in target_value)

    raise ValueError(f"Unsupported operator: {op!r}")


def evaluate_condition(node: ConditionNode, lookup: FactLookupFn) -> bool:
    """
    Evaluate an arbitrary ConditionNode AST to strict Python True or False (§1.3).
    - Empty AllCondition -> True.
    - Empty AnyCondition -> False.
    - NotCondition -> logical inversion of child (turning missing->False into True).
    """
    if isinstance(node, LeafCondition):
        fact_val = lookup(node.fact)
        return evaluate_operator(node.op, fact_val, node.value)

    if isinstance(node, AllCondition):
        return all(evaluate_condition(child, lookup) for child in node.children)

    if isinstance(node, AnyCondition):
        return any(evaluate_condition(child, lookup) for child in node.children)

    if isinstance(node, NotCondition):
        return not evaluate_condition(node.child, lookup)

    raise TypeError(f"Unsupported ConditionNode: {type(node).__name__}")


class AstRuleEvaluator:
    """
    Production Step-4 rule evaluator implementing RuleEvaluatorProtocol.
    Evaluates CompiledRuleset rules in (priority ASC, id ASC) order using FactFeatureEngine,
    computes the exact Problem Statement §8.2 response.facts dictionary, and delegates
    outcome aggregation to aggregate_matched_rules.
    """

    def __init__(self, feature_engine: FactFeatureEngine | None = None) -> None:
        self._feature_engine = (
            feature_engine if feature_engine is not None else FactFeatureEngine()
        )

    def evaluate(
        self,
        session: SessionState,
        event: MoneyOutEvent,
    ) -> RuleEvaluationResult:
        if event.type not in MONEY_OUT_EVENT_TYPES:
            raise ValueError(
                f"Rule engine may only evaluate money-out events, got {event.type.value}"
            )

        compiled = session.compiled_ruleset

        # Rule Language §1.8: After a 422 failed SESSION_START, the session exists with
        # config & accounts but no rules; every Step-4 event gets the ruleset's default.
        if compiled is None:
            default_block = (
                session.active_raw_ruleset.default
                if session.active_raw_ruleset is not None
                else session.fallback_default
            )
            return RuleEvaluationResult(
                decision=default_block.decision,
                reason_codes=[default_block.reason.value],
                matched_rules=[],
                any_matched_decline_freeze=False,
                facts={},
            )

        # Support synthetic test stubs (e.g. PassthroughRuleCompiler / PreMappedRuleCompiler)
        # that inject non-AST ruleset mocks without .sorted_enabled_rules.
        if not isinstance(compiled, CompiledRuleset):
            default_block = (
                session.active_raw_ruleset.default
                if session.active_raw_ruleset is not None
                else session.fallback_default
            )
            facts = self._feature_engine.compute_active_ruleset_response_facts(session, event)
            return RuleEvaluationResult(
                decision=default_block.decision,
                reason_codes=[default_block.reason.value],
                matched_rules=[],
                any_matched_decline_freeze=False,
                facts=facts,
            )

        # Per-event memoized lookup cache so each fact/feature/event.* path is computed once
        memo: dict[str, Any] = {}

        def _lookup(identifier: str) -> Any:
            if identifier not in memo:
                memo[identifier] = self._feature_engine.resolve_identifier(
                    identifier, session, event
                )
            return memo[identifier]

        # Problem Statement §8.2: compute every built-in fact and f.* feature read by any
        # enabled rule of the live ruleset (excluding event.*, disabled rules, and undefined.*).
        response_facts: dict[str, Any] = {
            fact_name: _lookup(fact_name)
            for fact_name in compiled.enabled_gradable_facts
        }

        matched_rules: list[CompiledRule] = []
        for rule in compiled.sorted_enabled_rules:
            if evaluate_condition(rule.when, _lookup):
                matched_rules.append(rule)
                if rule.stop:
                    break

        return aggregate_matched_rules(
            matched_rules=matched_rules,
            default_outcome=compiled.default,
            facts=response_facts,
        )


__all__ = [
    "AstRuleEvaluator",
    "FactLookupFn",
    "evaluate_condition",
    "evaluate_operator",
]
