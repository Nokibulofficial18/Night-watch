"""Deterministic natural-language rule compiler and strict AST evaluation package."""

from app.rules.aggregation import aggregate_matched_rules
from app.rules.ast_nodes import (
    ALL_OPERATORS,
    AllCondition,
    AnyCondition,
    ConditionNode,
    LeafCondition,
    NotCondition,
    Operator,
    ast_depth,
    collect_referenced_identifiers,
    condition_to_dict,
)
from app.rules.compiler import DeterministicRuleCompiler
from app.rules.evaluator import AstRuleEvaluator, evaluate_condition, evaluate_operator
from app.rules.models import CompiledOutcome, CompiledRule, CompiledRuleset

__all__ = [
    "ALL_OPERATORS",
    "AllCondition",
    "AnyCondition",
    "AstRuleEvaluator",
    "CompiledOutcome",
    "CompiledRule",
    "CompiledRuleset",
    "ConditionNode",
    "DeterministicRuleCompiler",
    "LeafCondition",
    "NotCondition",
    "Operator",
    "aggregate_matched_rules",
    "ast_depth",
    "collect_referenced_identifiers",
    "condition_to_dict",
    "evaluate_condition",
    "evaluate_operator",
]
