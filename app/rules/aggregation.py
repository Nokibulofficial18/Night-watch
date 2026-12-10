"""Isolated multi-rule match aggregation function (Organizer Clarifications 1 & 2)."""

from collections.abc import Sequence
from typing import Any

from app.domain.constants import FraudFamilyReason, RuleDecision
from app.domain.ledger_models import RuleEvaluationResult
from app.rules.models import CompiledRule
from app.schemas.events import RuleDefaultBlock

# Authoritative severity precedence (Organizer Clarification 1): DECLINE > HOLD > APPROVE.
_DECISION_PRECEDENCE: dict[RuleDecision, int] = {
    RuleDecision.APPROVE: 1,
    RuleDecision.HOLD: 2,
    RuleDecision.DECLINE: 3,
}


def aggregate_matched_rules(
    matched_rules: Sequence[CompiledRule],
    default_outcome: RuleDefaultBlock,
    facts: dict[str, Any],
) -> RuleEvaluationResult:
    """
    Aggregate zero, one, or multiple matched rules into a single Step-4 RuleEvaluationResult.

    Official requirements & authoritative Organizer Clarifications enforced here:
    - If no rule matched: use ruleset default {decision, reason}, matched_rules=[], freeze=False
      (Rule Language §1.2; Problem Statement §8.2).
    - matched_rules: all matching rule IDs in evaluation order (Problem Statement §8.2).
    - Organizer Clarification 1 (Decision precedence): select the strictest decision across
      matched rules using DECLINE > HOLD > APPROVE.
    - Organizer Clarification 2 (Winning-decision reason_codes): collect reason codes ONLY from
      matched rules whose decision equals the winning rule-engine decision (excluding reasons
      from lower-priority decisions), preserving deterministic first-seen evaluation order,
      deduplicating repeated codes, stripping 'NONE' when non-'NONE' codes exist on winning
      rules, and falling back to ['NONE'] if all winning rules had 'NONE'.
    - any_matched_decline_freeze: True iff at least one matched DECLINE rule has freeze=True
      (Problem Statement §10.2 Step 6 checks final_decision == DECLINE and this flag).
    """
    if not matched_rules:
        return RuleEvaluationResult(
            decision=default_outcome.decision,
            reason_codes=[default_outcome.reason.value],
            matched_rules=[],
            any_matched_decline_freeze=False,
            facts=facts,
        )

    winning_decision = max(
        (rule.then.decision for rule in matched_rules),
        key=lambda d: _DECISION_PRECEDENCE[d],
    )

    matched_ids = [rule.id for rule in matched_rules]

    seen_reasons: set[str] = set()
    non_none_reasons: list[str] = []
    for rule in matched_rules:
        if rule.then.decision != winning_decision:
            continue
        code = rule.then.reason.value
        if rule.then.reason != FraudFamilyReason.NONE and code not in seen_reasons:
            seen_reasons.add(code)
            non_none_reasons.append(code)

    reason_codes = non_none_reasons if non_none_reasons else [FraudFamilyReason.NONE.value]

    any_matched_decline_freeze = any(
        rule.then.decision == RuleDecision.DECLINE and rule.then.freeze
        for rule in matched_rules
    )

    return RuleEvaluationResult(
        decision=winning_decision,
        reason_codes=reason_codes,
        matched_rules=matched_ids,
        any_matched_decline_freeze=any_matched_decline_freeze,
        facts=facts,
    )


__all__ = ["aggregate_matched_rules"]
