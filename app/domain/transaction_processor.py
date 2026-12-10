"""Official 7-step banking decision pipeline and analyst verdict processor (§10.2 - §10.5)."""

import copy
import json
from typing import Any, Protocol

from app.domain.constants import (
    CANONICAL_ACK_RESPONSE,
    Decision,
    FraudFamilyReason,
    RuleDecision,
    SystemReasonCode,
)
from app.domain.features import FactFeatureEngine
from app.domain.ledger import MoneyInEvent, MoneyOutEvent, SessionLedger
from app.domain.ledger_models import RuleEvaluationResult
from app.rules.evaluator import AstRuleEvaluator
from app.schemas.events import (
    AnalystVerdictEvent,
    BillPayEvent,
    CardTxnEvent,
    FreezeAction,
    MfsCashoutEvent,
    MoneyDecisionResponseModel,
    RemittanceInEvent,
    SalaryCreditEvent,
    TransferEvent,
)
from app.storage.base import SessionState


class RuleEvaluatorProtocol(Protocol):
    """
    Isolated Step 4 rule-engine decision interface.
    Phase 3 provides DefaultRuleEvaluatorStub (using the session's ruleset default);
    Phases 4 and 5 plug in full feature computation and deterministic AST evaluation.
    """

    def evaluate(
        self,
        session: SessionState,
        event: MoneyOutEvent,
    ) -> RuleEvaluationResult:
        """Evaluate the live ruleset for a money-out event reaching Step 4."""


class DefaultRuleEvaluatorStub:
    """
    Deterministic default rule evaluator using the active ruleset's default outcome
    (or session fallback_default after a 422 failed SESSION_START, per Rule Language §1.8),
    while computing all required response.facts via FactFeatureEngine when active rules
    expose referenced_facts.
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


class TransactionProcessor:
    """
    Executes the official 7-step money decision pipeline (Problem Statement §10.2)
    and ANALYST_VERDICT state transitions (§10.4) atomically against SessionState.
    """

    def __init__(self, rule_evaluator: RuleEvaluatorProtocol | None = None) -> None:
        self._rule_evaluator: RuleEvaluatorProtocol = (
            rule_evaluator if rule_evaluator is not None else AstRuleEvaluator()
        )

    def process_money_event(
        self,
        session: SessionState,
        event: MoneyInEvent | MoneyOutEvent,
    ) -> dict[str, Any]:
        """
        Execute Steps 1-7 of Problem Statement §10.2 in strict order.
        Guarantees full rollback of session.ledger if an unexpected error occurs before completion.
        """
        ledger: SessionLedger = session.ledger
        snapshot = ledger.take_snapshot()
        try:
            response_model = self._run_pipeline(session, ledger, event)
            wire_body = response_model.to_wire_dict()
        except BaseException:
            ledger.restore_snapshot(snapshot)
            raise

        # Append to session history only after the entire pipeline and response construction succeed
        session.history.append(event)
        return wire_body

    def process_analyst_verdict(
        self,
        session: SessionState,
        event: AnalystVerdictEvent,
    ) -> dict[str, Any]:
        """Apply ANALYST_VERDICT effects (§10.4) atomically and return canonical ACK."""
        session.ledger.apply_analyst_verdict(event)
        session.history.append(event)
        return copy.deepcopy(CANONICAL_ACK_RESPONSE)

    def _run_pipeline(
        self,
        session: SessionState,
        ledger: SessionLedger,
        event: MoneyInEvent | MoneyOutEvent,
    ) -> MoneyDecisionResponseModel:
        # ------------------------------------------------------------------
        # Step 1. Money coming in (SALARY_CREDIT, REMITTANCE_IN):
        # Credit the amount; respond APPROVE with ["NONE"]. No rules.
        # ------------------------------------------------------------------
        if isinstance(event, (SalaryCreditEvent, RemittanceInEvent)):
            balance_after = ledger.apply_incoming_credit(event)
            return MoneyDecisionResponseModel(
                decision=Decision.APPROVE,
                reason_codes=[FraudFamilyReason.NONE.value],
                matched_rules=[],
                actions=[],
                balance_after=balance_after,
                facts=None,
                explanation=(
                    f"APPROVE incoming {event.type.value} of {event.amount} Taka "
                    f"to {event.account_id}; balance_after={balance_after}."
                ),
            )

        assert isinstance(
            event,
            (TransferEvent, MfsCashoutEvent, CardTxnEvent, BillPayEvent),
        )

        # ------------------------------------------------------------------
        # Step 2. Frozen account:
        # account_id is frozen -> DECLINE with ["ACCOUNT_FROZEN"]. No rules.
        # ------------------------------------------------------------------
        if ledger.is_frozen(event.account_id):
            balance_after = ledger.apply_declined_money_out(event, freeze_account=False)
            return MoneyDecisionResponseModel(
                decision=Decision.DECLINE,
                reason_codes=[SystemReasonCode.ACCOUNT_FROZEN.value],
                matched_rules=[],
                actions=[],
                balance_after=balance_after,
                facts=None,
                explanation=f"DECLINE (ACCOUNT_FROZEN): account {event.account_id} is frozen.",
            )

        # ------------------------------------------------------------------
        # Step 3. Funds:
        # Available balance lower than amount -> DECLINE with ["INSUFFICIENT_FUNDS"]. No rules.
        # ------------------------------------------------------------------
        available_before = ledger.get_available_balance(event.account_id)
        if available_before < event.amount:
            balance_after = ledger.apply_declined_money_out(event, freeze_account=False)
            return MoneyDecisionResponseModel(
                decision=Decision.DECLINE,
                reason_codes=[SystemReasonCode.INSUFFICIENT_FUNDS.value],
                matched_rules=[],
                actions=[],
                balance_after=balance_after,
                facts=None,
                explanation=(
                    f"DECLINE (INSUFFICIENT_FUNDS): available {available_before} < "
                    f"requested {event.amount} Taka on {event.account_id}."
                ),
            )

        # ------------------------------------------------------------------
        # Step 4. Rule engine:
        # Evaluate live ruleset against pre-event state & history.
        # ------------------------------------------------------------------
        eval_result = self._rule_evaluator.evaluate(session, event)
        final_decision = Decision(eval_result.decision.value)
        reason_codes = (
            list(eval_result.reason_codes)
            if eval_result.reason_codes
            else [FraudFamilyReason.NONE.value]
        )
        matched_rules = list(eval_result.matched_rules)

        # ------------------------------------------------------------------
        # Step 5. Hold capacity:
        # If HOLD and this Dhaka clock hour's capacity is used up -> APPROVE
        # with ["HOLD_CAPACITY_EXCEEDED"]; matched_rules does not change.
        # ------------------------------------------------------------------
        if final_decision == Decision.HOLD and not ledger.has_hold_capacity_for_ts(event.ts):
            final_decision = Decision.APPROVE
            reason_codes = [SystemReasonCode.HOLD_CAPACITY_EXCEEDED.value]

        # ------------------------------------------------------------------
        # Step 6. Freeze:
        # If final decision is DECLINE and any matched DECLINE rule has freeze=true ->
        # emit FREEZE action and freeze account permanently.
        # ------------------------------------------------------------------
        should_freeze = (
            final_decision == Decision.DECLINE and eval_result.any_matched_decline_freeze
        )
        actions = (
            [FreezeAction(account_id=event.account_id)] if should_freeze else []
        )

        # ------------------------------------------------------------------
        # Step 7. Apply and store:
        # Apply the money effect and compute balance_after.
        # ------------------------------------------------------------------
        if final_decision == Decision.APPROVE:
            balance_after = ledger.apply_approved_money_out(event)
        elif final_decision == Decision.HOLD:
            balance_after = ledger.apply_held_money_out(event)
        else:
            balance_after = ledger.apply_declined_money_out(
                event,
                freeze_account=should_freeze,
            )

        return MoneyDecisionResponseModel(
            decision=final_decision,
            reason_codes=reason_codes,
            matched_rules=matched_rules,
            actions=actions,
            balance_after=balance_after,
            facts=dict(eval_result.facts),
            explanation=_format_rule_explanation(
                final_decision,
                reason_codes,
                matched_rules,
                eval_result.facts,
            ),
        )


def _format_rule_explanation(
    decision: Decision,
    reason_codes: list[str],
    matched_rules: list[str],
    facts: dict[str, Any],
) -> str:
    rules_part = ", ".join(matched_rules) if matched_rules else "default"
    reasons_part = ", ".join(reason_codes)
    if facts:
        facts_part = ", ".join(
            f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in facts.items()
        )
        return f"{decision.value} by {rules_part} ({reasons_part}); facts: {facts_part}."
    return f"{decision.value} by {rules_part} ({reasons_part})."
