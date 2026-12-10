"""AST nodes and operator definitions for the Night Watch Rule Language (§1.1, §1.3, §1.4)."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class Operator(StrEnum):
    """All 10 official operators defined in Rule Language §1.4 (page 5)."""

    EQ = "eq"
    NEQ = "neq"
    GT = "gt"
    GTE = "gte"
    LT = "lt"
    LTE = "lte"
    IN = "in"
    NOT_IN = "not_in"
    CONTAINS_ANY = "contains_any"
    IS_MISSING = "is_missing"


ALL_OPERATORS: frozenset[Operator] = frozenset(Operator)


@dataclass(frozen=True, slots=True)
class LeafCondition:
    """
    Atomic comparison node: {"fact": keyword, "op": operator, "value": value}.
    When a valid §1.7 sentence references a concept or window absent from the Keyword Table,
    fact is bound to an 'undefined.<slug>' identifier (which resolves to None/missing at runtime
    and is omitted from response.facts, per Rule Language §1.1, §1.5, §1.6 item 5).
    """

    fact: str
    op: Operator
    value: Any = None


@dataclass(frozen=True, slots=True)
class AllCondition:
    """Logical conjunction: {"all": [c1, c2, ...]}. Empty all: () evaluates to True (§1.3)."""

    children: tuple["ConditionNode", ...]


@dataclass(frozen=True, slots=True)
class AnyCondition:
    """Logical disjunction: {"any": [c1, c2, ...]}. Empty any: () evaluates to False (§1.3)."""

    children: tuple["ConditionNode", ...]


@dataclass(frozen=True, slots=True)
class NotCondition:
    """Logical negation: {"not": child}. Inverts child boolean (including missing->False->True)."""

    child: "ConditionNode"


ConditionNode = LeafCondition | AllCondition | AnyCondition | NotCondition


def ast_depth(node: ConditionNode) -> int:
    """Return the nesting depth of a ConditionNode tree (LeafCondition has depth 1)."""
    if isinstance(node, LeafCondition):
        return 1
    if isinstance(node, NotCondition):
        return 1 + ast_depth(node.child)
    if isinstance(node, (AllCondition, AnyCondition)):
        if not node.children:
            return 1
        return 1 + max(ast_depth(c) for c in node.children)
    raise TypeError(f"Unsupported ConditionNode: {type(node).__name__}")


def collect_referenced_identifiers(node: ConditionNode) -> tuple[str, ...]:
    """
    Return all unique fact/feature identifiers referenced in node in deterministic
    depth-first left-to-right order.
    """
    ordered: list[str] = []
    seen: set[str] = set()

    def _visit(curr: ConditionNode) -> None:
        if isinstance(curr, LeafCondition):
            if curr.fact not in seen:
                seen.add(curr.fact)
                ordered.append(curr.fact)
        elif isinstance(curr, NotCondition):
            _visit(curr.child)
        elif isinstance(curr, (AllCondition, AnyCondition)):
            for child in curr.children:
                _visit(child)
        else:
            raise TypeError(f"Unsupported ConditionNode: {type(curr).__name__}")

    _visit(node)
    return tuple(ordered)


def condition_to_dict(node: ConditionNode) -> dict[str, Any]:
    """Serialize a ConditionNode into the official §1.1 JSON AST dictionary structure."""
    if isinstance(node, LeafCondition):
        return {
            "fact": node.fact,
            "op": node.op.value,
            "value": node.value,
        }
    if isinstance(node, AllCondition):
        return {"all": [condition_to_dict(c) for c in node.children]}
    if isinstance(node, AnyCondition):
        return {"any": [condition_to_dict(c) for c in node.children]}
    if isinstance(node, NotCondition):
        return {"not": condition_to_dict(node.child)}
    raise TypeError(f"Unsupported ConditionNode: {type(node).__name__}")


__all__ = [
    "ALL_OPERATORS",
    "AllCondition",
    "AnyCondition",
    "ConditionNode",
    "LeafCondition",
    "NotCondition",
    "Operator",
    "ast_depth",
    "collect_referenced_identifiers",
    "condition_to_dict",
]
