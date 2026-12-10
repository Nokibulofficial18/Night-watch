"""Deterministic recursive-descent grammar parser for Night Watch Rule Language (§1.1 - §1.8)."""

from dataclasses import dataclass
import re
from typing import Any

from app.domain.constants import FraudFamilyReason, RuleDecision
from app.domain.errors import CompilationFailedError
from app.rules.ast_nodes import (
    AllCondition,
    AnyCondition,
    ConditionNode,
    LeafCondition,
    NotCondition,
    Operator,
)
from app.rules.lexer import QSTR_TOKEN_RE, LexedRuleText, lex_rule_text
from app.rules.models import CompiledOutcome, CompiledRule
from app.rules.resolver import (
    AGE_BAND_PLAIN_ALIASES,
    ENTRY_MODE_PLAIN_ALIASES,
    EVENT_TYPE_PLAIN_ALIASES,
    RAIL_PLAIN_ALIASES,
    SEGMENT_PLAIN_ALIASES,
    extract_entity_scope,
    extract_historical_event_set,
    lookup_feature_by_semantics,
    resolve_subject_identifier,
    try_resolve_plain_enum_value,
)
from app.domain.feature_catalog import AggregationKind, EventFilterKind
from app.domain.history import EntityKey

MAX_NESTING_DEPTH = 32

# ---------------------------------------------------------------------------
# 1. Outcome & Stop Clause Extraction (§1.2, §1.7, §2 Page 15)
# ---------------------------------------------------------------------------

_FORBIDDEN_OUTCOME_SYNONYM_RE = re.compile(
    r"\b(?:(?:block|reject|flag|allow)(?:s|ed|ing)?|stop)\s+"
    r"(?:it|this|the\s+(?:payment|transfer|transaction|cash[- ]?out|bill\s+payment|card\s+payment|event))\b",
    re.IGNORECASE,
)

_STOP_CLAUSE_RE = re.compile(
    r"(?:(?:once|when|if)\s+(?:that|this|it)\s+matches\s*,\s*)?"
    r"(?:[,;.]\s*)?(?:(?:and|then)\s+)?"
    r"(?:"
    r"(?P<stop_true>(?:don't|do\s+not)\s+check\s+any\s+further\s+rules)"
    r"|"
    r"(?P<stop_false>keep\s+checking\s+the\s+rest(?:\s+of\s+the\s+rules)?)"
    r")\s*\.?",
    re.IGNORECASE,
)

_REASON_MAP: dict[str, FraudFamilyReason] = {
    "account takeover": FraudFamilyReason.ACCOUNT_TAKEOVER,
    "mule activity": FraudFamilyReason.MULE_ACTIVITY,
    "social engineering scam": FraudFamilyReason.SOCIAL_ENGINEERING_SCAM,
    "card testing": FraudFamilyReason.CARD_TESTING,
    "dormant reactivation": FraudFamilyReason.DORMANT_REACTIVATION,
    "no fraud reason": FraudFamilyReason.NONE,
}

_DECISION_MAP: dict[str, RuleDecision] = {
    "approve": RuleDecision.APPROVE,
    "hold": RuleDecision.HOLD,
    "decline": RuleDecision.DECLINE,
}

_ACTION_CLAUSE_RE = re.compile(
    r"\b(?P<decision>approve|hold|decline)"
    r"(?:\s+(?:it|this|the\s+(?:payment|transaction|transfer|mfs\s+cash[- ]?out|cash[- ]?out|card\s+payment|bill\s+payment|event)))?"
    r"(?:\s+for\s+(?:the\s+)?analysts)?"
    r"(?:\s*,?\s*(?:and\s+)?(?P<freeze_pre>freeze\s+the\s+account))?"
    r"\s+(?:as\s+(?:an?\s+)?(?P<reason_as>account\s+takeover|mule\s+activity|social\s+engineering\s+scam|card\s+testing|dormant\s+reactivation|no\s+fraud\s+reason)"
    r"|with\s+(?P<reason_with>no\s+fraud\s+reason))"
    r"(?:\s*,?\s*(?:and\s+)?(?P<freeze_post>freeze\s+the\s+account))?",
    re.IGNORECASE,
)

_LEFTOVER_OUTCOME_WORDS_RE = re.compile(
    r"(?:\bfreeze\b|\b(?:approve|hold|decline)\s+(?:it|this|the\s+(?:payment|transaction|transfer|account|event))\b)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class _ExtractedEnvelope:
    condition_template: str
    outcome: CompiledOutcome
    stop: bool


def _extract_outcome_and_condition(lexed: LexedRuleText) -> _ExtractedEnvelope:
    tmpl = lexed.template

    if _FORBIDDEN_OUTCOME_SYNONYM_RE.search(tmpl):
        raise CompilationFailedError(
            "Forbidden outcome synonym ('stop/block/reject/flag/allow') in §1.7 rule text"
        )

    stop_matches = list(_STOP_CLAUSE_RE.finditer(tmpl))
    if len(stop_matches) != 1:
        raise CompilationFailedError(
            f"Rule must contain exactly one stop/continue directive, found {len(stop_matches)}"
        )
    stop_match = stop_matches[0]
    stop_flag = stop_match.group("stop_true") is not None

    # Excise the stop clause first so we can cleanly locate the action clause and condition
    without_stop = (tmpl[: stop_match.start()] + " " + tmpl[stop_match.end() :]).strip()
    without_stop = re.sub(r"\s+", " ", without_stop)

    action_matches = list(_ACTION_CLAUSE_RE.finditer(without_stop))
    if len(action_matches) != 1:
        raise CompilationFailedError(
            f"Rule must contain exactly one complete decision+reason outcome, found {len(action_matches)}"
        )
    act = action_matches[0]
    decision_word = act.group("decision").lower()
    decision = _DECISION_MAP[decision_word]

    raw_reason = (act.group("reason_as") or act.group("reason_with") or "").lower()
    raw_reason = re.sub(r"\s+", " ", raw_reason)
    reason = _REASON_MAP[raw_reason]

    has_freeze = bool(act.group("freeze_pre") or act.group("freeze_post"))
    if has_freeze and decision != RuleDecision.DECLINE:
        raise CompilationFailedError("freeze=true is only permitted on DECLINE rules (§1.2)")

    outcome = CompiledOutcome(decision=decision, reason=reason, freeze=has_freeze)

    before_action = without_stop[: act.start()].strip()
    after_action = without_stop[act.end() :].strip()

    # Layout A: Condition first, Action at the end (e.g. "If <COND>, [then] <ACTION> [, <STOP>].")
    if before_action and after_action in ("", ".", ",", ";"):
        # Strip trailing ", then" / "; then" / " then" / "," / "." from condition
        cond_str = re.sub(r"(?:[,;.]\s*(?:then)?|\s+then)\s*$", "", before_action, flags=re.IGNORECASE).strip()
        cond_str = re.sub(r"^(?:if|when|whenever|where)\s+", "", cond_str, flags=re.IGNORECASE).strip()
    # Layout B: Action at the very beginning, Condition after "when" / "if" / "whenever"
    elif not before_action and after_action:
        cleaned_after = re.sub(r"^[,;.]\s*", "", after_action).strip()
        cleaned_after = re.sub(
            r"^(?:(?:do\s+this|this\s+applies|match|apply\s+this)\s+)?",
            "",
            cleaned_after,
            flags=re.IGNORECASE,
        )
        m_intro = re.match(r"^(?:when|if|whenever|where)\s+(?P<cond>.+)$", cleaned_after, flags=re.IGNORECASE)
        if m_intro is None:
            raise CompilationFailedError(
                "Outcome-first rule must introduce its condition with 'when' or 'if'"
            )
        cond_str = m_intro.group("cond").strip()
    else:
        raise CompilationFailedError("Malformed arrangement of condition and outcome clauses")

    cond_str = re.sub(r"[.;,]+\s*$", "", cond_str).strip()
    if not cond_str:
        raise CompilationFailedError("Rule is missing a condition")

    if _LEFTOVER_OUTCOME_WORDS_RE.search(cond_str):
        raise CompilationFailedError(
            "Unexpected leftover outcome or freeze keyword inside condition"
        )

    return _ExtractedEnvelope(
        condition_template=cond_str,
        outcome=outcome,
        stop=stop_flag,
    )


# ---------------------------------------------------------------------------
# 2. Value & List Parsing (§1.4, §1.7)
# ---------------------------------------------------------------------------

_TYPE_ANNOTATED_INT_RE = re.compile(r"^(?:the\s+)?(?:number|integer)\s+(?P<num>-?\d+)$", re.IGNORECASE)
_TYPE_ANNOTATED_STR_RE = re.compile(r"^(?:the\s+)?string\s+\uFFF0Q(?P<idx>\d+)\uFFF1$", re.IGNORECASE)
_TYPE_ANNOTATED_BOOL_RE = re.compile(r"^(?:the\s+)?boolean\s+(?P<bval>true|false)$", re.IGNORECASE)
_SINGLE_QSTR_RE = re.compile(r"^\uFFF0Q(?P<idx>\d+)\uFFF1$")
_INT_WITH_OPTIONAL_UNIT_RE = re.compile(
    r"^(?P<num>-?\d+)(?:\s+(?:taka|minutes?|days?|percent|%))?$",
    re.IGNORECASE,
)


def _parse_single_value(raw_rhs: str, fact_name: str, literals: tuple[str, ...]) -> Any:
    token = raw_rhs.strip()
    token = re.sub(r"[.;]+$", "", token).strip()
    if not token:
        raise CompilationFailedError("Missing comparison value")

    m_tint = _TYPE_ANNOTATED_INT_RE.match(token)
    if m_tint:
        return int(m_tint.group("num"))

    m_tstr = _TYPE_ANNOTATED_STR_RE.match(token)
    if m_tstr:
        return literals[int(m_tstr.group("idx"))]

    m_tbool = _TYPE_ANNOTATED_BOOL_RE.match(token)
    if m_tbool:
        return m_tbool.group("bval").lower() == "true"

    m_qstr = _SINGLE_QSTR_RE.match(token)
    if m_qstr:
        return literals[int(m_qstr.group("idx"))]

    low = token.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low == "null":
        return None

    # Check published plain-word enum BEFORE plain integer so age_band "60+" / "18-25" matches first
    enum_val = try_resolve_plain_enum_value(fact_name, token)
    if enum_val is not None:
        return enum_val

    m_int = _INT_WITH_OPTIONAL_UNIT_RE.match(token)
    if m_int:
        return int(m_int.group("num"))

    raise CompilationFailedError(f"Invalid or unquoted literal value: {token!r}")


def _split_list_elements(raw_list: str) -> list[str]:
    """Split a spoken list ('A, B, or C' / 'A, B and C' / 'A') into individual raw value tokens."""
    cleaned = raw_list.strip()
    cleaned = re.sub(r"^\[(.*)\]$", r"\1", cleaned).strip()
    if not cleaned:
        raise CompilationFailedError("Empty value list without explicit empty-list phrasing")

    # Split by commas and final 'or'/'and' outside parentheses
    parts: list[str] = []
    comma_chunks = [c.strip() for c in cleaned.split(",") if c.strip()]
    for idx, chunk in enumerate(comma_chunks):
        if idx > 0:
            chunk = re.sub(r"^(?:or|and)\s+", "", chunk, flags=re.IGNORECASE).strip()
        # Handle 2-element list without comma: e.g. '"A" or "B"' or 'NPSB or BEFTN'
        sub = re.split(r"\s+(?:or|and)\s+", chunk, flags=re.IGNORECASE)
        for item in sub:
            if item.strip():
                parts.append(item.strip())
    if not parts:
        raise CompilationFailedError(f"Could not parse list elements from: {raw_list!r}")
    return parts


def _parse_value_list(
    raw_list: str,
    fact_name: str,
    literals: tuple[str, ...],
    *,
    require_strings_only: bool = False,
) -> list[Any]:
    raw_items = _split_list_elements(raw_list)
    parsed: list[Any] = []
    for raw_item in raw_items:
        val = _parse_single_value(raw_item, fact_name, literals)
        if require_strings_only and type(val) is not str:
            raise CompilationFailedError(
                f"Operator contains_any requires string literals only, got {type(val).__name__}"
            )
        parsed.append(val)
    return parsed


# ---------------------------------------------------------------------------
# 3. Boolean Structure & Parenthesis / Correlative Group Parser (§1.3, §1.7)
# ---------------------------------------------------------------------------

_SPOKEN_COUNT_WORDS: dict[str, int] = {
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}

_EMPTY_ALL_GROUP_RE = re.compile(
    r"^(?:all|every\s+one)\s+of\s+an\s+empty\s+(?:list|group|set)\s+of\s+conditions"
    r"(?:\s+(?:are|is)\s+(?:met|true))?(?:\s*,\s*which\s+is\s+always\s+true)?$",
    re.IGNORECASE,
)

_EMPTY_ANY_GROUP_RE = re.compile(
    r"^(?:any(?:\s+one)?|at\s+least\s+one)\s+of\s+an\s+empty\s+(?:list|group|set)\s+of\s+conditions"
    r"(?:\s+(?:are|is)\s+(?:met|true))?(?:\s*,\s*which\s+is\s+never\s+true)?$",
    re.IGNORECASE,
)

_ALL_COLON_HEADER_RE = re.compile(
    r"^(?:"
    r"all\s+of\s+these(?:\s+conditions)?(?:\s+(?:are\s+(?:true|met)|hold|apply))?"
    r"|every\s+one\s+of\s+these(?:\s+conditions)?(?:\s+(?:is\s+(?:true|met)|holds|applies))?"
    r"|(?P<both_hdr>both\s+of\s+these(?:\s+conditions)?(?:\s+(?:are\s+(?:true|met)|hold|apply))?)"
    r"|(?:all\s+)?(?P<count>\d+|two|three|four|five|six|seven|eight|nine|ten)\s+(?:things|conditions)"
    r"(?:\s+(?:come\s+together|are\s+(?:met|true)|hold|apply))?"
    r")$",
    re.IGNORECASE,
)

_ANY_COLON_HEADER_RE = re.compile(
    r"^(?:"
    r"any(?:\s+one)?\s+of\s+these(?:\s+conditions)?(?:\s+(?:is\s+(?:true|met)|are\s+(?:true|met)|holds|applies))?"
    r"|at\s+least\s+one\s+of\s+these(?:\s+conditions)?(?:\s+(?:is\s+(?:true|met)|holds|applies))?"
    r"|either(?:\s+one)?\s+of\s+these(?:\s+conditions)?(?:\s+(?:is\s+(?:true|met)|holds|applies))?"
    r")$",
    re.IGNORECASE,
)

# Phrases where 'and' or 'or' is strictly internal to a leaf (never a condition split)
_INTERNAL_LEAF_CONJ_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bor\s+more\b",
        r"\bor\s+less\b",
        r"\bor\s+older\b",
        r"\bor\s+fewer\b",
        r"\bmissing\s+or\s+null\b",
        r"\bnull\s+or\s+missing\b",
        r"\babsent\s+or\s+null\b",
        r"\bcity\s+(?:or|and)\s+district\b",
        r"\bonline\s+or\s+at\s+a\s+point\s+of\s+sale\b",
        r"\bat\s+this\s+bank\s+or\s+another\b",
        r"\bcard\s+(?:payments?|transactions?)\s+(?:or|and)\s+(?:an?\s+)?bill\s+(?:payments?|pays?)\b",
        r"\btransfers?\s+(?:or|and)\s+logins?\b",
        r"\blogins?\s+(?:or|and)\s+transfers?\b",
        r"\btransfers?\s+(?:or|and)\s+mfs\s+cash[- ]?outs?\b",
        r"\bmfs\s+cash[- ]?outs?\s+(?:or|and)\s+transfers?\b",
        r"\bbetween\s+-?\d+\s+and\s+-?\d+\b",
    )
)


def _is_explanatory_event_parens(paren_inner: str) -> bool:
    """Return True if `(...)` is an explanatory event-type list like '(transfers, MFS cash-outs, ...)'."""
    low = paren_inner.strip().lower()
    return bool(
        re.match(
            r"^(?:an?\s+|the\s+)?transfers?\s*,\s*(?:an?\s+)?mfs\s+cash[- ]?outs?\s*,\s*"
            r"(?:an?\s+)?card\s+(?:payments?|transactions?)\s+(?:or|and)\s+(?:an?\s+)?bill\s+(?:payments?|pays?)$",
            low,
        )
    )


def _has_enclosing_outer_parens(text: str) -> bool:
    if not (text.startswith("(") and text.endswith(")")):
        return False
    depth = 0
    for idx, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0 and idx < len(text) - 1:
                return False
    return depth == 0 and not _is_explanatory_event_parens(text[1:-1])


def _find_protected_spans(text: str) -> list[tuple[int, int]]:
    """Return (start, end) character spans where 'and'/'or' is part of an internal leaf phrase."""
    spans: list[tuple[int, int]] = []
    for pat in _INTERNAL_LEAF_CONJ_PATTERNS:
        for m in pat.finditer(text):
            spans.append((m.start(), m.end()))
    return spans


def _pos_in_spans(pos: int, spans: list[tuple[int, int]]) -> bool:
    return any(s <= pos < e for s, e in spans)


def _looks_like_condition_fragment(fragment: str) -> bool:
    """
    Quick structural check distinguishing a condition clause (which has a verb, comparison,
    negation, group header, or paren group) from a bare list element like '"RTGS"' or 'BEFTN'.
    """
    s = fragment.strip()
    if not s:
        return False
    if s.startswith("("):
        return True
    low = s.lower()
    return bool(
        re.search(
            r"\b(?:is|are|was|were|equals|equal|has|have|had|contains|sent|made|aged|elderly|"
            r"student|salaried|business|expat|general|worked|succeeded|failed|confirmed|"
            r"both|either|all\s+of|any\s+of|any\s+one\s+of|at\s+least\s+one\s+of|"
            r"it\s+is\s+not\s+the\s+case|it's|things\s+come\s+together)\b",
            low,
        )
    )


def _find_top_level_colon_header(text: str) -> tuple[str, str] | None:
    """
    If `text` starts with a boolean group header followed by ':' at paren depth 0
    (and NOT a leaf list colon like 'is one of these:' / 'contains any of these, ignoring case:'),
    return (header, body).
    """
    depth = 0
    for idx, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == ":" and depth == 0:
            header = text[:idx].strip()
            body = text[idx + 1 :].strip()
            if _ALL_COLON_HEADER_RE.match(header) or _ANY_COLON_HEADER_RE.match(header):
                return header, body
            return None
    return None


def _split_colon_group_items(body: str, group_op: str) -> list[str]:
    """
    Split the items following an `all of these:` or `any one of these:` or `three things:` header.
    Items may be separated by `;`, `, and` / `, or`, or `,` between complete condition clauses
    at paren depth 0 and correlative (`both`/`either`) depth 0.
    """
    protected = _find_protected_spans(body)
    items: list[str] = []
    paren_depth = 0
    corr_stack: list[str] = []  # "both" | "either"
    in_nested_colon_group = False
    last_cut = 0
    i = 0
    n = len(body)

    while i < n:
        ch = body[i]
        if ch == "(":
            paren_depth += 1
            i += 1
            continue
        if ch == ")":
            paren_depth -= 1
            i += 1
            continue

        if paren_depth == 0 and not _pos_in_spans(i, protected):
            if ch == ":" and not in_nested_colon_group:
                cand_hdr = re.sub(
                    r"^(?:it\s+is|it's)\s+not\s+the\s+case\s+that\s+",
                    "",
                    body[last_cut:i].strip(),
                    flags=re.IGNORECASE,
                ).strip()
                if _ALL_COLON_HEADER_RE.match(cand_hdr) or _ANY_COLON_HEADER_RE.match(cand_hdr):
                    in_nested_colon_group = True
                    i += 1
                    continue
            # Track correlative 'both ... and ...' and 'either ... or ...' nesting
            m_word = re.match(r"\b(both|either|and|or)\b", body[i:], flags=re.IGNORECASE)
            if m_word and (i == 0 or not body[i - 1].isalnum()):
                w = m_word.group(1).lower()
                if w == "both":
                    # Only push if not "both of those" / "both of these"
                    if not re.match(r"both\s+of\s+th(?:ose|ese)\b", body[i:], flags=re.IGNORECASE):
                        corr_stack.append("both")
                        i += len(w)
                        continue
                elif w == "either":
                    if not re.match(r"either\s+(?:one\s+)?of\s+th(?:ose|ese)\b", body[i:], flags=re.IGNORECASE):
                        corr_stack.append("either")
                        i += len(w)
                        continue
                elif w == "and" and corr_stack and corr_stack[-1] == "both":
                    corr_stack.pop()
                    i += len(w)
                    continue
                elif w == "or" and corr_stack and corr_stack[-1] == "either":
                    # Pop 'either' only when the right side after 'or' is a condition (not 'or more')
                    corr_stack.pop()
                    i += len(w)
                    continue

            if not corr_stack:
                # Semicolon separator at top level (also closes any nested colon group)
                if ch == ";":
                    in_nested_colon_group = False
                    left = body[last_cut:i].strip()
                    rest = body[i + 1 :].strip()
                    # Strip optional leading 'and ' / 'or ' after semicolon
                    m_lead = re.match(r"^(?:(and|or)\s+)(.+)$", rest, flags=re.IGNORECASE)
                    if m_lead:
                        conn = m_lead.group(1).lower()
                        if (group_op == "all" and conn == "or") or (group_op == "any" and conn == "and"):
                            raise CompilationFailedError(
                                f"Mismatched connector '{conn}' inside '{group_op}' colon group"
                            )
                        items.append(left)
                        # Advance past '; <conn> '
                        semi_and_match = re.match(r"^;\s*(?:and|or)\s+", body[i:], flags=re.IGNORECASE)
                        assert semi_and_match is not None
                        i += semi_and_match.end()
                        last_cut = i
                        continue
                    items.append(left)
                    i += 1
                    last_cut = i
                    continue

                # Comma separator (only when NOT inside a nested colon group's body!)
                if ch == "," and not in_nested_colon_group:
                    m_comma = re.match(
                        r"^,\s*(?:(?P<conn>and|or)\s+(?:on\s+top\s+of\s+(?:both|all)\s+of\s+those\s+)?)?",
                        body[i:],
                        flags=re.IGNORECASE,
                    )
                    assert m_comma is not None
                    conn = (m_comma.group("conn") or "").lower()
                    left = body[last_cut:i].strip()
                    right_preview = body[i + m_comma.end() :].strip()
                    # Do NOT split on ', counted on a calendar in Dhaka,' or ', ignoring case:'
                    if (
                        not re.match(
                            r"^(?:counted\s+on\s+a\s+calendar|when\s+this\s+event\s+happened|rounded\s+down|ignoring\s+case|including\s+this|counting\s+this|not\s+counting\s+this|excluding\s+this|which\s+is\s+(?:always|never)\s+true)\b",
                            right_preview,
                            flags=re.IGNORECASE,
                        )
                        and _looks_like_condition_fragment(left)
                        and _looks_like_condition_fragment(right_preview)
                    ):
                        if conn and (
                            (group_op == "all" and conn == "or")
                            or (group_op == "any" and conn == "and")
                        ):
                            raise CompilationFailedError(
                                f"Ambiguous mixed connector '{conn}' inside '{group_op}' colon group"
                            )
                        items.append(left)
                        i += m_comma.end()
                        last_cut = i
                        continue

        i += 1

    tail = body[last_cut:].rstrip(" ,;").strip()
    if tail:
        items.append(tail)

    items = [it.rstrip(" ,;").strip() for it in items if it.rstrip(" ,;").strip()]

    # If there were no commas/semicolons (e.g. "all of these: A and B"), fall back to top-level splitter
    if len(items) == 1:
        split_kind, sub_items = _try_split_top_level_boolean(items[0])
        if split_kind is not None:
            if split_kind != group_op:
                raise CompilationFailedError(
                    f"Mismatched '{split_kind}' conjunction inside '{group_op}' colon group"
                )
            return sub_items

    return items


def _try_split_correlative_group(text: str) -> tuple[str, list[str]] | None:
    """
    If the ENTIRE `text` is a correlative group `both <A> and <B>` or `either <A> or <B> [or <C>]`
    (with no trailing top-level sibling after it), return ('all'|'any', parts).
    """
    m_open = re.match(r"^(both|either)\s+", text, flags=re.IGNORECASE)
    if m_open is None:
        return None
    if re.match(r"^(?:both|either)\s+(?:one\s+)?of\s+th(?:ese|ose)\b", text, flags=re.IGNORECASE):
        return None

    kind = m_open.group(1).lower()  # "both" | "either"
    target_conn = "and" if kind == "both" else "or"
    inner = text[m_open.end() :]
    protected = _find_protected_spans(inner)

    parts: list[str] = []
    paren_depth = 0
    nested_corr: list[str] = []
    colon_shield = False
    last_cut = 0
    i = 0
    n = len(inner)

    while i < n:
        ch = inner[i]
        if ch == "(":
            paren_depth += 1
            i += 1
            continue
        if ch == ")":
            paren_depth -= 1
            i += 1
            continue

        if paren_depth == 0 and not _pos_in_spans(i, protected):
            if ch == ":":
                # Check if a nested colon group started
                prefix_seg = inner[last_cut:i].strip()
                if _ALL_COLON_HEADER_RE.match(prefix_seg) or _ANY_COLON_HEADER_RE.match(prefix_seg):
                    colon_shield = True

            m_word = re.match(r"\b(both|either|and|or)\b", inner[i:], flags=re.IGNORECASE)
            if m_word and (i == 0 or not inner[i - 1].isalnum()):
                w = m_word.group(1).lower()
                if w == "both" and not re.match(
                    r"both\s+of\s+th(?:ose|ese)\b", inner[i:], flags=re.IGNORECASE
                ):
                    nested_corr.append("both")
                    i += len(w)
                    continue
                if w == "either" and not re.match(
                    r"either\s+(?:one\s+)?of\s+th(?:ose|ese)\b", inner[i:], flags=re.IGNORECASE
                ):
                    nested_corr.append("either")
                    i += len(w)
                    continue
                if w == "and" and nested_corr and nested_corr[-1] == "both":
                    nested_corr.pop()
                    i += len(w)
                    continue
                if w == "or" and nested_corr and nested_corr[-1] == "either":
                    nested_corr.pop()
                    i += len(w)
                    continue

                if not nested_corr and not colon_shield:
                    if w == target_conn:
                        left = inner[last_cut:i].rstrip(" ,;").strip()
                        right = inner[i + len(w) :].strip()
                        if _looks_like_condition_fragment(left) and _looks_like_condition_fragment(
                            right
                        ):
                            if kind == "both" and len(parts) >= 1:
                                # 'both A and B' already found its matching 'and'; a second top-level 'and'
                                # means `text` is '(both A and B) and C' -> let outer top-level splitter handle!
                                return None
                            parts.append(left)
                            i += len(w)
                            last_cut = i
                            continue
                    elif w in ("and", "or") and w != target_conn:
                        # If we already closed 'both A and B' (len(parts) == 1) or 'either A or B' (len(parts) >= 1)
                        # and encounter the opposite connector at depth 0 (e.g. 'either A or B, and C'),
                        # then the outer expression is NOT a single correlative group!
                        left_check = inner[last_cut:i].rstrip(" ,;").strip()
                        right_check = inner[i + len(w) :].strip()
                        if (
                            parts
                            and _looks_like_condition_fragment(left_check)
                            and _looks_like_condition_fragment(right_check)
                        ):
                            return None

        i += 1

    tail = inner[last_cut:].strip()
    if not parts or not tail:
        return None
    parts.append(tail)
    return ("all" if kind == "both" else "any", parts)


def _try_split_top_level_boolean(text: str) -> tuple[str | None, list[str]]:
    """
    Scan `text` at paren depth 0 and correlative depth 0 for top-level 'and' / 'or' connectors
    between complete condition clauses.
    Enforces Rule Language §1.7 Grouping: bare mixed 'A and B or C' raises CompilationFailedError!
    """
    protected = _find_protected_spans(text)
    splits: list[tuple[int, int, str]] = []  # (conn_start, conn_end, "all"|"any")
    paren_depth = 0
    corr_stack: list[str] = []
    i = 0
    n = len(text)

    while i < n:
        ch = text[i]
        if ch == "(":
            paren_depth += 1
            i += 1
            continue
        if ch == ")":
            paren_depth -= 1
            i += 1
            continue

        if paren_depth == 0 and not _pos_in_spans(i, protected):
            # Track correlative 'both ... and' / 'either ... or' blocks so their internal
            # connectors are not treated as outer top-level splits
            m_word = re.match(r"\b(both|either)\b", text[i:], flags=re.IGNORECASE)
            if m_word and (i == 0 or not text[i - 1].isalnum()):
                w = m_word.group(1).lower()
                if not re.match(
                    r"(?:both|either)\s+(?:one\s+)?of\s+th(?:ose|ese)\b",
                    text[i:],
                    flags=re.IGNORECASE,
                ):
                    corr_stack.append(w)
                    i += len(w)
                    continue

            if corr_stack:
                m_close = re.match(r"\b(and|or)\b", text[i:], flags=re.IGNORECASE)
                if m_close and not text[i - 1].isalnum():
                    cw = m_close.group(1).lower()
                    if (cw == "and" and corr_stack[-1] == "both") or (
                        cw == "or" and corr_stack[-1] == "either"
                    ):
                        right_after = text[i + len(cw) :].strip()
                        if _looks_like_condition_fragment(right_after):
                            corr_stack.pop()
                            i += len(cw)
                            continue

            if not corr_stack:
                # Match optional preceding comma/semicolon + 'and'/'or' + optional Night-0 connector
                m_conn = re.match(
                    r"(?:[,;]\s*)?\b(?P<op>and|or)\b"
                    r"(?:\s+(?:on\s+top\s+of\s+(?:both|all)\s+of\s+those|in\s+addition|also|furthermore))?(?=\s|\()",
                    text[i:],
                    flags=re.IGNORECASE,
                )
                if m_conn and (i == 0 or not text[i - 1].isalnum()):
                    prev_cut = splits[-1][1] if splits else 0
                    left_seg = text[prev_cut:i].strip()
                    right_seg = text[i + m_conn.end() :].strip()
                    if _looks_like_condition_fragment(left_seg) and _looks_like_condition_fragment(
                        right_seg
                    ):
                        op_kind = "all" if m_conn.group("op").lower() == "and" else "any"
                        splits.append((i, i + m_conn.end(), op_kind))
                        i += m_conn.end()
                        continue

        i += 1

    if not splits:
        return None, [text]

    distinct_ops = {op_kind for _, _, op_kind in splits}
    if len(distinct_ops) > 1:
        # Rule Language §1.7 Grouping: "Never a bare 'A and B or C'."
        raise CompilationFailedError(
            "Ambiguous ungrouped combination of 'and' and 'or' (§1.7 forbids bare 'A and B or C')"
        )

    chosen_op = next(iter(distinct_ops))
    segments: list[str] = []
    prev = 0
    for s_start, s_end, _ in splits:
        segments.append(text[prev:s_start].rstrip(" ,;").strip())
        prev = s_end
    segments.append(text[prev:].rstrip(" ,;").strip())
    return chosen_op, segments


# ---------------------------------------------------------------------------
# 4. Leaf Condition Grammar & Predicate Parser (§1.4, §1.5, §1.6, §1.7)
# ---------------------------------------------------------------------------

_VAGUE_BOUNDARY_RE = re.compile(
    r"(?:"
    r"\b(?:is\s+|was\s+|are\s+)?(?:over|under|above|below|up\s+to|around|about|approximately|roughly|nearly)\s+-?\d+\b"
    r"|\bbetween\s+-?\d+(?:\s+\w+)?\s+and\s+-?\d+\b"
    r"|\bwithin\s+(?:the\s+(?:last|past)\s+)?-?\d+\s+(?:minutes?|days?|hours?|seconds?)\b"
    r")",
    re.IGNORECASE,
)

_SPELLED_NUMBER_THRESHOLD_RE = re.compile(
    r"(?:"
    r"\b(?:at\s+least|at\s+most|no\s+more\s+than|more\s+than|less\s+than|fewer\s+than|greater\s+than|equals|equal\s+to)\s+"
    r"(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|twenty-five|thirty|forty|forty-five|fifty|sixty|seventy|eighty|ninety|hundred|thousand)\b"
    r"|\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|twenty-five|thirty|forty|forty-five|fifty|sixty|ninety|hundred|thousand)\s+"
    r"(?:taka|minutes?|days?|hours?|percent|times)\b"
    r")",
    re.IGNORECASE,
)


def _parse_embedded_numeric_cmp(cmp_text: str) -> tuple[Operator, int] | None:
    """Parse an embedded numeric threshold like '2 or more', 'at least 1', '60 ... or less', 'more than 5'."""
    s = cmp_text.strip()
    patterns: tuple[tuple[str, Operator], ...] = (
        (r"^at\s+least\s+(?P<n>-?\d+)$", Operator.GTE),
        (r"^(?P<n>-?\d+)(?:\s+(?:taka|minutes?|days?|percent|%|times))?\s+or\s+more$", Operator.GTE),
        (r"^(?:no\s+more\s+than|at\s+most)\s+(?P<n>-?\d+)$", Operator.LTE),
        (r"^(?P<n>-?\d+)(?:\s+(?:taka|minutes?|days?|percent|%|times))?\s+or\s+less$", Operator.LTE),
        (r"^(?:more|greater)\s+than\s+(?P<n>-?\d+)$", Operator.GT),
        (r"^(?:less|fewer)\s+than\s+(?P<n>-?\d+)$", Operator.LT),
        (r"^(?:exactly\s+)?(?P<n>-?\d+)$", Operator.EQ),
    )
    for pat, op in patterns:
        m = re.match(pat, s, flags=re.IGNORECASE)
        if m:
            return op, int(m.group("n"))
    return None


def _try_parse_time_ago_leaf(clause: str) -> LeafCondition | None:
    """
    Parse natural active/passive time-ago clauses, e.g.:
    - "the customer's SIM was swapped 60 minutes ago or less"
    - "the customer's latest SIM swap was 60 minutes ago or less"
    - "their SIM was swapped at least 10 minutes ago"
    - "this customer added this payee as a beneficiary 5 minutes ago or less"
    - "the customer first paid this payee less than 7 days ago"
    - "the customer's account was opened less than 30 days ago"
    - "the customer was last active 90 days ago or more"
    """
    m = re.match(
        r"^(?P<prefix>.+?)\s+"
        r"(?P<cmp>(?:at\s+least|no\s+more\s+than|at\s+most|more\s+than|greater\s+than|less\s+than|fewer\s+than|exactly)?\s*-?\d+)"
        r"\s+(?P<unit>minutes?|days?)\s+ago(?P<suffix>\s+or\s+(?:more|less))?"
        r"(?:\s*,\s*counted\s+on\s+a\s+calendar\s+in\s+dhaka)?$",
        clause,
        flags=re.IGNORECASE,
    )
    if m is None:
        return None

    cmp_raw = (m.group("cmp") + (m.group("suffix") or "")).strip()
    parsed_cmp = _parse_embedded_numeric_cmp(cmp_raw)
    if parsed_cmp is None:
        return None
    op, num = parsed_cmp
    unit = m.group("unit").lower()
    prefix_low = m.group("prefix").strip().lower()

    if unit.startswith("day"):
        if re.search(r"\bfirst\s+paid\s+(?:this|the)\s+payee\b", prefix_low):
            return LeafCondition("counterparty.first_seen_days", op, num)
        if re.search(r"\baccount\s+was\s+opened\b", prefix_low):
            return LeafCondition("event.customer.account_age_days", op, num)
        if re.search(r"\blast\s+active\b", prefix_low):
            return LeafCondition("event.customer.last_active_days", op, num)
        return LeafCondition("undefined.feature_days_ago", op, num)

    # unit == minutes
    if re.search(r"\bbeneficiary\b", prefix_low) and re.search(r"\badded\b", prefix_low):
        return LeafCondition("counterparty.mins_since_beneficiary_add", op, num)

    # Convert active verb prefix into a canonical "minutes since <prefix>" probe for resolver
    ev_set = extract_historical_event_set(prefix_low)
    if ev_set is None:
        return LeafCondition("undefined.feature_mins_ago", op, num)

    filt = EventFilterKind.NONE
    if re.search(
        r"\bfailed\b|\bunsuccessful\b|\bdid\s+not\s+(?:work|succeed)\b|\bsuccess\s+(?:is|equals)\s+false\b",
        prefix_low,
    ):
        filt = EventFilterKind.LOGIN_FAILED
    elif re.search(
        r"\bsuccessful(?:ly)?\b|\bsucceeded\b|\bworked\b|\bsuccess\s+(?:is|equals)\s+true\b|\blogged\s+in\b",
        prefix_low,
    ):
        filt = EventFilterKind.LOGIN_SUCCEEDED

    entity = extract_entity_scope(prefix_low, default_for_events=ev_set) or EntityKey.CUSTOMER_ID
    feat_name = lookup_feature_by_semantics(
        aggregation=AggregationKind.MINS_SINCE_LATEST,
        target_field=None,
        entity_key=entity,
        event_types=ev_set,
        filter_kind=filt,
        window_minutes=None,
        include_current_explicit=False,
    )
    return LeafCondition(feat_name, op, num)


def _try_parse_active_window_verb_leaf(clause: str) -> LeafCondition | None:
    """
    Parse active-verb windowed feature clauses where the numeric threshold is embedded in the verb phrase:
    - "the customer has failed to log in 2 or more times in the 45 minutes before this event"
    - "this account already made at least 1 outgoing payment (...) in the 10 minutes before this one"
    - "the account has already sent 1 or more outgoing payments (...) in the 10 minutes before this one"
    - "3 or more different accounts have sent transfers to this payee in the 30 minutes before this event, including this one"
    - "the account has sent a total of 50000 Taka or more across outgoing payments (...) in the 30 minutes before this event"
    """
    low = clause.lower()
    if not re.search(r"\bin\s+the\s+(?:last\s+|past\s+)?\d+\s+minutes?\b", low):
        return None
    # Noun-phrase metric subjects ("the number of ...", "how many ...", "the sum of ...", "whether ...")
    # always evaluate their final comparison via L2a-L2g, even when containing an embedded amount filter.
    if re.match(
        r"^(?:(?:the\s+)?(?:number|count|sum|total|largest|maximum|max|highest|biggest)\s+of\b|how\s+many\b|whether\b)",
        low,
    ):
        return None
    # Skip if the numeric comparison is at the very end after 'is'/'was'/'equals' (handled by L2)
    if re.search(
        r"\b(?:is|was|equals|equal\s+to)\s+(?:(?:at\s+least|no\s+more\s+than|at\s+most|more\s+than|greater\s+than|less\s+than|fewer\s+than|not\s+equal\s+to|something\s+other\s+than)\s+)?-?\d+(?:\s+taka)?(?:\s+or\s+(?:more|less))?$",
        low,
    ):
        return None

    # Pattern A: "<CMP> different/distinct <targets> have <verb> ... in the W minutes..."
    m_lead_dist = re.match(
        r"^(?P<cmp>(?:at\s+least\s+-?\d+|(?:no\s+more\s+than|at\s+most)\s+-?\d+|(?:more|greater|less|fewer)\s+than\s+-?\d+|-?\d+\s+or\s+(?:more|less)|-?\d+))\s+"
        r"(?P<rest>(?:different|distinct)\s+.+)$",
        clause,
        flags=re.IGNORECASE,
    )
    if m_lead_dist:
        parsed_cmp = _parse_embedded_numeric_cmp(m_lead_dist.group("cmp"))
        if parsed_cmp is not None:
            op, num = parsed_cmp
            feat = resolve_subject_identifier("the number of " + m_lead_dist.group("rest"))
            return LeafCondition(feat, op, num)

    # Pattern B: "<subject> [has/have] [already] <verb> [a total/sum of] <CMP> [Taka / times / different ...] <rest_with_window>"
    m_verb = re.match(
        r"^(?P<subj>.+?)\s+"
        r"(?:(?:has|have|had)\s+)?(?:already\s+)?"
        r"(?P<verb>failed\s+to\s+log\s+in|logged\s+in(?:\s+on|\s+from)?|tried\s+to\s+log\s+in(?:\s+on|\s+from)?|"
        r"sent|made|paid|taken(?:\s+out)?|had|used|been\s+used\s+for|received)\s+"
        r"(?P<sum_kw>(?:a\s+)?(?:total|sum)\s+of\s+)?"
        r"(?P<cmp>at\s+least\s+-?\d+|(?:no\s+more\s+than|at\s+most)\s+-?\d+|(?:more|greater|less|fewer)\s+than\s+-?\d+|-?\d+(?:\s+taka)?\s+or\s+(?:more|less)|exactly\s+-?\d+|-?\d+)"
        r"(?:\s+(?:taka|times))?\s*"
        r"(?P<rest>.*)$",
        clause,
        flags=re.IGNORECASE,
    )
    if m_verb is None:
        return None

    parsed_cmp = _parse_embedded_numeric_cmp(m_verb.group("cmp"))
    if parsed_cmp is None:
        return None
    op, num = parsed_cmp

    already_flag = "already" if re.search(r"\balready\b", clause, re.IGNORECASE) else ""
    prefix_kind = "the sum of amount across" if m_verb.group("sum_kw") else "the number of"
    synthetic_subject = (
        f"{prefix_kind} {already_flag} {m_verb.group('verb')} {m_verb.group('rest')} "
        f"of {m_verb.group('subj')}"
    )
    feat = resolve_subject_identifier(synthetic_subject)
    return LeafCondition(feat, op, num)


def _try_parse_pct_monthly_avg_leaf(clause: str) -> LeafCondition | None:
    """Parse 'the amount is 200 percent or more of the customer's average monthly outgoing [amount]'."""
    m = re.match(
        r"^(?:the\s+|this\s+)?amount\s+(?:is|equals)\s+"
        r"(?P<cmp>at\s+least\s+-?\d+|(?:no\s+more\s+than|at\s+most)\s+-?\d+|(?:more|greater|less|fewer)\s+than\s+-?\d+|-?\d+\s+percent\s+or\s+(?:more|less)|-?\d+\s+or\s+(?:more|less)|-?\d+)"
        r"(?:\s+percent|\s*%)?\s+of\s+(?:the\s+|this\s+)?(?:customer's\s+)?average\s+monthly\s+outgoing(?:\s+amount)?(?:\s+in\s+taka)?$",
        clause,
        flags=re.IGNORECASE,
    )
    if m is None:
        return None
    cmp_clean = re.sub(r"\s+percent\b", "", m.group("cmp"), flags=re.IGNORECASE)
    parsed_cmp = _parse_embedded_numeric_cmp(cmp_clean)
    if parsed_cmp is None:
        return None
    op, num = parsed_cmp
    return LeafCondition("txn.amount_pct_of_monthly_avg", op, num)


def _try_parse_natural_predicate_leaf(clause: str, literals: tuple[str, ...]) -> LeafCondition | None:
    """
    Parse natural spoken predicates where the boolean or published-enum RHS is implicit in English:
    - counterparty.is_new ("it's a transfer to a payee they have never paid before", "the payee is new")
    - counterparty.confirmed_fraud ("analysts have confirmed this payee as a fraudster")
    - txn.geo_is_home ("made in the customer's usual city", "made outside the customer's usual city")
    - event.success ("the login succeeded", "the login failed")
    - event.rail ("sent by RTGS", "it's an internal transfer")
    - event.customer.segment ("elderly customers", "the customer is elderly")
    - event.customer.age_band ("aged 60 or more", "the customer is aged 26-35")
    - event.entry_mode ("used online", "at a point of sale")
    - event.type ("it's a transfer", "this event is a card payment")
    - event.geo ("made in \"Dhaka\"", "made from \"Sylhet\"")
    """
    s = clause.strip()

    # Guard: if the clause ends with an explicit type-mismatch comparison (e.g.
    # 'whether the payee is new equals the number 1' or '... is missing or null'),
    # let L2 handle the explicit operator + value!
    if re.search(
        r"\b(?:equals|is\s+equal\s+to|is\s+not\s+equal\s+to|is\s+something\s+other\s+than|"
        r"is\s+missing\s+or\s+null|is\s+one\s+of|is\s+none\s+of|contains\s+any\s+of)\b",
        s,
        flags=re.IGNORECASE,
    ):
        return None

    # 1. counterparty.is_new
    if re.match(
        r"^(?:(?:it's|it\s+is|this\s+is)\s+a\s+transfer\s+to\s+a\s+payee\s+(?:they|this\s+customer|the\s+customer)\s+(?:have|has)\s+never\s+paid\s+before|"
        r"(?:they|this\s+customer|the\s+customer)\s+(?:have|has)\s+never\s+paid\s+(?:this|the)\s+payee\s+before|"
        r"(?:this|the)\s+payee\s+is\s+new|"
        r"(?:it's|it\s+is|this\s+is)\s+a\s+transfer\s+to\s+a\s+new\s+payee)$",
        s,
        flags=re.IGNORECASE,
    ):
        return LeafCondition("counterparty.is_new", Operator.EQ, True)

    if re.match(
        r"^(?:(?:they|this\s+customer|the\s+customer)\s+(?:have|has)\s+paid\s+(?:this|the)\s+payee\s+before|"
        r"(?:this|the)\s+payee\s+is\s+not\s+new)$",
        s,
        flags=re.IGNORECASE,
    ):
        return LeafCondition("counterparty.is_new", Operator.EQ, False)

    # 2. counterparty.confirmed_fraud
    if re.match(
        r"^(?:(?:the\s+bank(?:'s\s+analysts)?|(?:the\s+)?analysts)\s+(?:has|have)\s+confirmed\s+(?:this|the)\s+(?:payee|counterparty)\s+as\s+a\s+fraudster|"
        r"(?:this|the)\s+(?:payee|counterparty)\s+(?:is|has\s+been)\s+confirmed(?:\s+by\s+(?:the\s+bank(?:'s\s+analysts)?|(?:the\s+)?analysts))?\s+as\s+a\s+fraudster|"
        r"(?:this|the)\s+(?:payee|counterparty)\s+is\s+a\s+confirmed\s+fraudster)$",
        s,
        flags=re.IGNORECASE,
    ):
        return LeafCondition("counterparty.confirmed_fraud", Operator.EQ, True)

    if re.match(
        r"^(?:(?:the\s+bank(?:'s\s+analysts)?|(?:the\s+)?analysts)\s+(?:has|have)\s+not\s+confirmed\s+(?:this|the)\s+(?:payee|counterparty)\s+as\s+a\s+fraudster|"
        r"(?:this|the)\s+(?:payee|counterparty)\s+is\s+not\s+(?:confirmed\s+as\s+)?a\s*(?:confirmed\s+)?fraudster)$",
        s,
        flags=re.IGNORECASE,
    ):
        return LeafCondition("counterparty.confirmed_fraud", Operator.EQ, False)

    # 3. txn.geo_is_home
    if re.match(
        r"^(?:(?:this|the|it)\s+(?:(?:event|transfer|mfs\s+cash[- ]?out|cash[- ]?out|payment|transaction)\s+)?(?:is|was)\s+made\s+in\s+(?:the\s+|this\s+)?customer's\s+(?:usual|home)\s+(?:city(?:\s+or\s+district)?|district|place|location)|"
        r"where\s+(?:this|the)\s+(?:event|payment|transaction|transfer|cash[- ]?out)\s+was\s+made\s+is\s+(?:exactly\s+)?(?:the\s+|this\s+)?customer's\s+(?:usual|home)\s+(?:city(?:\s+or\s+district)?|district|place|location)|"
        r"(?:the|this)\s+(?:(?:event|payment|transaction|transfer|cash[- ]?out)(?:'s)?\s+)?(?:place|city(?:\s+or\s+district)?|district|location|geo)\s+matches\s+(?:exactly\s+)?(?:the\s+|this\s+)?customer's\s+(?:usual|home)\s+(?:city(?:\s+or\s+district)?|district|place|location|geo))$",
        s,
        flags=re.IGNORECASE,
    ):
        return LeafCondition("txn.geo_is_home", Operator.EQ, True)

    if re.match(
        r"^(?:(?:this|the|it)\s+(?:(?:event|transfer|mfs\s+cash[- ]?out|cash[- ]?out|payment|transaction)\s+)?(?:is|was)\s+(?:made\s+(?:outside|away\s+from)|not\s+made\s+in)\s+(?:the\s+|this\s+)?customer's\s+(?:usual|home)\s+(?:city(?:\s+or\s+district)?|district|place|location)|"
        r"where\s+(?:this|the)\s+(?:event|payment|transaction|transfer|cash[- ]?out)\s+was\s+made\s+is\s+not\s+(?:exactly\s+)?(?:the\s+|this\s+)?customer's\s+(?:usual|home)\s+(?:city(?:\s+or\s+district)?|district|place|location)|"
        r"(?:the|this)\s+(?:(?:event|payment|transaction|transfer|cash[- ]?out)(?:'s)?\s+)?(?:place|city(?:\s+or\s+district)?|district|location|geo)\s+does\s+not\s+match\s+(?:exactly\s+)?(?:the\s+|this\s+)?customer's\s+(?:usual|home)\s+(?:city(?:\s+or\s+district)?|district|place|location|geo))$",
        s,
        flags=re.IGNORECASE,
    ):
        return LeafCondition("txn.geo_is_home", Operator.EQ, False)

    # 4. event.success
    if re.match(r"^(?:the|this)\s+login\s+(?:worked|succeeded)$", s, flags=re.IGNORECASE):
        return LeafCondition("event.success", Operator.EQ, True)
    if re.match(
        r"^(?:the|this)\s+login\s+(?:failed|did\s+not\s+(?:work|succeed))$",
        s,
        flags=re.IGNORECASE,
    ):
        return LeafCondition("event.success", Operator.EQ, False)

    # 5. event.rail ("sent by RTGS", "it is an internal transfer")
    m_rail = re.match(
        r"^(?:(?:it(?:'s|\s+is)|(?:this|the)\s+(?:transfer|payment)\s+(?:is|was))\s+)?sent\s+(?:by|over|via|through)\s+(?P<rail>npsb|beftn|rtgs|internal(?:\s+rail)?)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_rail:
        return LeafCondition(
            "event.rail",
            Operator.EQ,
            RAIL_PLAIN_ALIASES[m_rail.group("rail").lower()],
        )
    if re.match(r"^(?:it's|it\s+is|this\s+is)\s+an\s+internal\s+transfer$", s, flags=re.IGNORECASE):
        return LeafCondition("event.rail", Operator.EQ, "INTERNAL")

    # 6. event.customer.segment ("elderly customers", "the customer is elderly")
    m_seg = re.match(
        r"^(?:(?:for\s+)?(?:an?\s+)?(?P<s1>elderly|student|salaried|business|expat\s+family|general)\s+customers?|"
        r"for\s+(?:an?\s+)?(?P<s2>elderly|student|salaried|business|expat\s+family|general)|"
        r"(?:the|this)\s+customer\s+is\s+(?:an?\s+)?(?P<s3>elderly|student|salaried|business|expat\s+family|general)(?:\s+customer)?)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_seg:
        raw_seg = (m_seg.group("s1") or m_seg.group("s2") or m_seg.group("s3")).lower()
        raw_seg = re.sub(r"\s+", " ", raw_seg)
        return LeafCondition("event.customer.segment", Operator.EQ, SEGMENT_PLAIN_ALIASES[raw_seg])

    # 7. event.customer.age_band ("aged 60 or more", "the customer is aged 18-25")
    m_age = re.match(
        r"^(?:(?:the|this)\s+customer\s+is\s+)?aged\s+"
        r"(?P<ab>18-25|18\s+to\s+25|26-35|26\s+to\s+35|36-45|36\s+to\s+45|46-59|46\s+to\s+59|60\+|60\s+or\s+more|60\s+or\s+older)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_age:
        ab_key = re.sub(r"\s+", " ", m_age.group("ab").lower())
        return LeafCondition("event.customer.age_band", Operator.EQ, AGE_BAND_PLAIN_ALIASES[ab_key])

    # 8. event.entry_mode ("used online", "at a point of sale")
    m_em = re.match(
        r"^(?:(?:(?:the|this)\s+card(?:\s+payment)?\s+(?:is|was)\s+(?:used\s+|made\s+)?)?(?P<e1>at\s+a\s+point\s+of\s+sale)|"
        r"(?:the|this)\s+card(?:\s+payment)?\s+(?:is|was)\s+(?:used\s+|made\s+)?(?P<e2>online|pos)|"
        r"(?:it's|it\s+is|this\s+is)\s+an?\s+(?P<e3>online|pos|point\s+of\s+sale)\s+card\s+payment)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_em:
        em_key = re.sub(
            r"\s+",
            " ",
            (m_em.group("e1") or m_em.group("e2") or m_em.group("e3")).lower(),
        )
        return LeafCondition("event.entry_mode", Operator.EQ, ENTRY_MODE_PLAIN_ALIASES[em_key])

    # 9. event.type ("it's a transfer", "this event is an MFS cash-out", "it is not a bill payment")
    m_et = re.match(
        r"^(?:it's|it\s+is|this\s+is|(?:this|the)\s+event\s+is)\s+(?P<neg>not\s+)?(?:an?\s+)?"
        r"(?P<et>login(?:\s+attempt)?|device\s+change|sim\s+swap|password\s+reset|beneficiary\s+add|"
        r"transfer|mfs\s+cash[- ]?out|card\s+payment|card\s+transaction|bill\s+payment|bill\s+pay|"
        r"salary\s+credit|incoming\s+remittance|analyst\s+verdict|analysts'\s+verdict)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_et:
        et_key = re.sub(r"\s+", " ", m_et.group("et").lower())
        et_val = EVENT_TYPE_PLAIN_ALIASES[et_key]
        op = Operator.NEQ if m_et.group("neg") else Operator.EQ
        return LeafCondition("event.type", op, et_val)

    # 10. event.geo ("made in \"Dhaka\"", "made from \"Sylhet\"")
    m_geo = re.match(
        r"^(?:(?:it(?:'s|\s+is)|(?:this|the)\s+(?:event|transfer|mfs\s+cash[- ]?out|cash[- ]?out|login|payment)\s+(?:is|was))\s+)?"
        r"made\s+(?:in|from)\s+(?P<qstr>\uFFF0Q\d+\uFFF1)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_geo:
        return LeafCondition(
            "event.geo",
            Operator.EQ,
            _parse_single_value(m_geo.group("qstr"), "event.geo", literals),
        )

    return None


def _parse_leaf_condition(clause: str, literals: tuple[str, ...]) -> LeafCondition:
    s = re.sub(r"\s+", " ", clause.strip())
    s = re.sub(r"[.;,]+\s*$", "", s).strip()
    if not s:
        raise CompilationFailedError("Empty leaf condition")

    # Reject vague boundaries ("over 50000", "under 100", "between 10 and 20", "within 30 minutes")
    if _VAGUE_BOUNDARY_RE.search(s):
        raise CompilationFailedError(f"Forbidden vague boundary comparison in §1.7 rule: {s!r}")

    # Reject spelled-out number thresholds ("sixty minutes", "two or more times", "at least five")
    if _SPELLED_NUMBER_THRESHOLD_RE.search(s):
        raise CompilationFailedError(f"Spelled-out numeric threshold forbidden in §1.7 rule: {s!r}")

    # L1a: Percentage of monthly average outgoing ("the amount is 200 percent or more of ...")
    pct_leaf = _try_parse_pct_monthly_avg_leaf(s)
    if pct_leaf is not None:
        return pct_leaf

    # L1b: Natural spoken predicates (enums, event types, counterparty.is_new, confirmed_fraud, geo_is_home)
    pred_leaf = _try_parse_natural_predicate_leaf(s, literals)
    if pred_leaf is not None:
        return pred_leaf

    # L1c: Time-ago clauses ("SIM was swapped 60 minutes ago or less", "first paid 7 days ago")
    ago_leaf = _try_parse_time_ago_leaf(s)
    if ago_leaf is not None:
        return ago_leaf

    # L1d: Active-verb windowed feature clauses ("has failed to log in 2 or more times in the 45 minutes...")
    verb_win_leaf = _try_parse_active_window_verb_leaf(s)
    if verb_win_leaf is not None:
        return verb_win_leaf

    # L2a: is_missing ("<subject> is missing or null")
    m_miss = re.match(
        r"^(?P<subj>.+?)\s+(?:is|was)\s+(?:missing\s+or\s+null|null\s+or\s+missing)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_miss:
        fact = resolve_subject_identifier(m_miss.group("subj"))
        return LeafCondition(fact, Operator.IS_MISSING, None)

    # L2b: contains_any (empty list & non-empty list)
    m_cany_empty = re.match(
        r"^(?P<subj>.+?)\s+contains\s+any\s+of\s+an\s+empty\s+list\s+of\s+(?:values|strings|words)"
        r"(?:\s*,?\s*ignoring\s+case)?(?:\s*,\s*which\s+is\s+never\s+true)?$",
        s,
        flags=re.IGNORECASE,
    )
    if m_cany_empty:
        fact = resolve_subject_identifier(m_cany_empty.group("subj"))
        return LeafCondition(fact, Operator.CONTAINS_ANY, [])

    m_cany = re.match(
        r"^(?P<subj>.+?)\s+(?:"
        r"contains\s+any\s+of\s+(?:these(?:\s+(?:words|strings|values|substrings))?\s*,?\s*ignoring\s+case\s*:?\s*|ignoring\s+case\s*:?\s*)(?P<rhs1>.+)"
        r"|ignoring\s+case\s*,\s*contains\s+any\s+of\s+(?:these(?:\s+(?:words|strings|values|substrings))?\s*:?\s*)?(?P<rhs2>.+)"
        r"|contains\s+any\s+of\s+(?:these\s*:?\s*)?(?P<rhs3>.+?)\s*,?\s*ignoring\s+case"
        r")$",
        s,
        flags=re.IGNORECASE,
    )
    if m_cany:
        fact = resolve_subject_identifier(m_cany.group("subj"))
        rhs_raw = m_cany.group("rhs1") or m_cany.group("rhs2") or m_cany.group("rhs3")
        vals = _parse_value_list(rhs_raw, fact, literals, require_strings_only=True)
        return LeafCondition(fact, Operator.CONTAINS_ANY, vals)

    # Reject 'contains' without 'ignoring case' / 'any of' (malformed contains_any)
    if re.search(r"\bcontains\b", s, flags=re.IGNORECASE):
        raise CompilationFailedError(f"Malformed contains_any syntax (must specify 'ignoring case'): {s!r}")

    # L2c: Empty list 'in' and 'not_in'
    m_in_empty = re.match(
        r"^(?P<subj>.+?)\s+(?:is|was|equals)\s+(?P<kw>one|none)\s+of\s+an\s+empty\s+list\s+of\s+values"
        r"(?:\s*,\s*which\s+is\s+(?:never|always)\s+true)?$",
        s,
        flags=re.IGNORECASE,
    )
    if m_in_empty:
        fact = resolve_subject_identifier(m_in_empty.group("subj"))
        op = Operator.IN if m_in_empty.group("kw").lower() == "one" else Operator.NOT_IN
        return LeafCondition(fact, op, [])

    # L2d: Non-empty 'in' and 'not_in' ("is one of ...", "is none of these: \"BD\"")
    m_in = re.match(
        r"^(?P<subj>.+?)\s+(?:is|was|equals)\s+(?P<kw>one|none)\s+of\s+(?:these(?:\s+values)?\s*:\s*)?(?P<rhs>.+)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_in:
        fact = resolve_subject_identifier(m_in.group("subj"))
        op = Operator.IN if m_in.group("kw").lower() == "one" else Operator.NOT_IN
        vals = _parse_value_list(m_in.group("rhs"), fact, literals)
        return LeafCondition(fact, op, vals)

    # L2e: Explicit 'neq' ("is not equal to", "is something other than", "does not equal")
    neq_matches = list(
        re.finditer(
            r"\s+(?:(?:is|was)\s+(?:not\s+equal\s+to|something\s+other\s+than|other\s+than)|does\s+not\s+equal)\s+",
            s,
            flags=re.IGNORECASE,
        )
    )
    if neq_matches:
        last_neq = neq_matches[-1]
        fact = resolve_subject_identifier(s[: last_neq.start()].strip())
        val = _parse_single_value(s[last_neq.end() :].strip(), fact, literals)
        return LeafCondition(fact, Operator.NEQ, val)

    # L2f: Numeric boundary operators (gte, lte, gt, lt) on the final comparison of the clause.
    # Anchored at '$' so embedded feature filters (e.g. "with an amount of at most 100 Taka"
    # or "with an amount of at least 10000 Taka") stay inside `subj` rather than splitting early.
    # Check age_band "60 or more" exception before numeric `or more`.
    m_num_op = re.match(
        r"^(?P<subj>.+?)\s+(?:"
        r"(?:(?:is|was|equals)\s+)?at\s+least\s+(?P<gte1>-?\d+)"
        r"|(?:is|was|equals)\s+(?P<gte2>-?\d+)(?:\s+(?:taka|minutes?|days?|percent|%|times))?\s+or\s+more"
        r"|(?:(?:is|was|equals)\s+)?(?:no\s+more\s+than|at\s+most)\s+(?P<lte1>-?\d+)"
        r"|(?:is|was|equals)\s+(?P<lte2>-?\d+)(?:\s+(?:taka|minutes?|days?|percent|%|times))?\s+or\s+less"
        r"|(?:(?:is|was)\s+)?(?:more|greater)\s+than\s+(?P<gt1>-?\d+)"
        r"|exceeds\s+(?P<gt2>-?\d+)"
        r"|(?:(?:is|was)\s+)?(?:less|fewer)\s+than\s+(?P<lt1>-?\d+)"
        r")(?:\s+(?:taka|minutes?|days?|percent|%|times|events?|payments?|transfers?|logins?|cash[- ]?outs?|transactions?|agents?|devices?|accounts?|customers?|people|senders?|payers?|bills?))?$",
        s,
        flags=re.IGNORECASE,
    )
    if m_num_op:
        subj_raw = m_num_op.group("subj")
        fact = resolve_subject_identifier(subj_raw)
        # Special case: "the customer's age band is 60 or more" -> age_band == "60+"
        if fact == "event.customer.age_band" and m_num_op.group("gte2") == "60":
            return LeafCondition("event.customer.age_band", Operator.EQ, "60+")
        if m_num_op.group("gte1") is not None or m_num_op.group("gte2") is not None:
            raw_n = m_num_op.group("gte1") or m_num_op.group("gte2")
            return LeafCondition(fact, Operator.GTE, int(raw_n))
        if m_num_op.group("lte1") is not None or m_num_op.group("lte2") is not None:
            raw_n = m_num_op.group("lte1") or m_num_op.group("lte2")
            return LeafCondition(fact, Operator.LTE, int(raw_n))
        if m_num_op.group("gt1") is not None or m_num_op.group("gt2") is not None:
            raw_n = m_num_op.group("gt1") or m_num_op.group("gt2")
            return LeafCondition(fact, Operator.GT, int(raw_n))
        raw_n = m_num_op.group("lt1")
        return LeafCondition(fact, Operator.LT, int(raw_n))

    # L2g: Equality ('equals', 'is equal to', 'is', 'was') and 'is not <val>' -> neq
    # Match the LAST copula before the RHS so subjects containing 'was'/'is' or an embedded
    # feature filter (e.g. "with an amount of at most 100 Taka ... is equal to 1") stay intact
    # on the LHS while malformed numeric RHS expressions (e.g. 'is at least "fifty"') still fail!
    copula_matches = list(
        re.finditer(
            r"\s+(?P<cop>equals|(?:is|was)\s+equal\s+to|(?:is|was)\s+not|(?:is|was))\s+",
            s,
            flags=re.IGNORECASE,
        )
    )
    if copula_matches:
        last_cop = copula_matches[-1]
        subj_part = s[: last_cop.start()].strip()
        rhs_part = s[last_cop.end() :].strip()
        if re.search(
            r"^(?:at\s+least|no\s+more\s+than|at\s+most|more\s+than|greater\s+than|less\s+than|fewer\s+than)\b"
            r"|\s+or\s+(?:more|less)$",
            rhs_part,
            flags=re.IGNORECASE,
        ):
            raise CompilationFailedError(
                f"Numeric boundary operator requires an integer value: {s!r}"
            )
        cop_low = re.sub(r"\s+", " ", last_cop.group("cop").lower())
        fact = resolve_subject_identifier(subj_part)
        val = _parse_single_value(rhs_part, fact, literals)
        op = Operator.NEQ if cop_low in ("is not", "was not") else Operator.EQ
        return LeafCondition(fact, op, val)

    if re.search(
        r"\b(?:at\s+least|no\s+more\s+than|at\s+most|more\s+than|greater\s+than|less\s+than|fewer\s+than)\b",
        s,
        flags=re.IGNORECASE,
    ):
        raise CompilationFailedError(f"Numeric boundary operator requires an integer value: {s!r}")

    raise CompilationFailedError(f"Unrecognized or incomplete condition clause: {s!r}")


# ---------------------------------------------------------------------------
# 5. Recursive-Descent Condition Dispatcher
# ---------------------------------------------------------------------------


def parse_condition_tree(
    text: str,
    literals: tuple[str, ...],
    *,
    depth: int = 1,
) -> ConditionNode:
    """Parse a normalized condition template string into a ConditionNode AST."""
    if depth > MAX_NESTING_DEPTH:
        raise CompilationFailedError(f"Condition nesting exceeds maximum depth ({MAX_NESTING_DEPTH})")

    s = re.sub(r"\s+", " ", text.strip())
    s = re.sub(r"[.;]+\s*$", "", s).strip()
    if not s:
        raise CompilationFailedError("Empty condition expression")

    # 1. Outer enclosing parentheses `(<condition>)`
    if _has_enclosing_outer_parens(s):
        return parse_condition_tree(s[1:-1], literals, depth=depth + 1)

    # 2. Empty boolean group phrases (§1.3, §1.7)
    if _EMPTY_ALL_GROUP_RE.match(s):
        return AllCondition(())
    if _EMPTY_ANY_GROUP_RE.match(s):
        return AnyCondition(())

    # 3. Top-level colon-headed group ("all of these: ...", "any one of these: ...", "three things come together: ...")
    colon_hdr = _find_top_level_colon_header(s)
    if colon_hdr is not None:
        header, body = colon_hdr
        if not body:
            raise CompilationFailedError(f"Empty group body after '{header}:'")
        m_all = _ALL_COLON_HEADER_RE.match(header)
        if m_all is not None:
            expected_count: int | None = None
            if m_all.group("both_hdr"):
                expected_count = 2
            elif m_all.group("count"):
                raw_cnt = m_all.group("count").lower()
                expected_count = (
                    int(raw_cnt) if raw_cnt.isdigit() else _SPOKEN_COUNT_WORDS[raw_cnt]
                )
            raw_items = _split_colon_group_items(body, "all")
            if expected_count is not None and len(raw_items) != expected_count:
                raise CompilationFailedError(
                    f"Group header '{header}' declared {expected_count} conditions, parsed {len(raw_items)}"
                )
            children = tuple(
                parse_condition_tree(item, literals, depth=depth + 1) for item in raw_items
            )
            return AllCondition(children)

        raw_items = _split_colon_group_items(body, "any")
        children = tuple(
            parse_condition_tree(item, literals, depth=depth + 1) for item in raw_items
        )
        return AnyCondition(children)

    # 4. Whole-expression correlative group ("both <A> and <B>", "either <A> or <B>")
    corr = _try_split_correlative_group(s)
    if corr is not None:
        corr_op, corr_parts = corr
        children = tuple(
            parse_condition_tree(part, literals, depth=depth + 1) for part in corr_parts
        )
        return AllCondition(children) if corr_op == "all" else AnyCondition(children)

    # 5. If `s` starts with "it is not the case that <inner>" and `<inner>` is an explicit
    # group (colon header, correlative `both`/`either`, or parenthesized `(...)`) spanning to the end,
    # negate the entire group BEFORE checking top-level splits!
    m_not = re.match(
        r"^(?:it\s+is|it's)\s+not\s+the\s+case\s+that\s+(?P<inner>.+)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_not is not None:
        inner = m_not.group("inner").strip()
        if (
            _has_enclosing_outer_parens(inner)
            or _find_top_level_colon_header(inner) is not None
            or _try_split_correlative_group(inner) is not None
            or _EMPTY_ALL_GROUP_RE.match(inner) is not None
            or _EMPTY_ANY_GROUP_RE.match(inner) is not None
        ):
            return NotCondition(parse_condition_tree(inner, literals, depth=depth + 1))

    # 6. Top-level homogeneous conjunction / disjunction chain ("A, and B, and C" or "A or B")
    split_op, parts = _try_split_top_level_boolean(s)
    if split_op is not None and len(parts) > 1:
        children = tuple(
            parse_condition_tree(part, literals, depth=depth + 1) for part in parts
        )
        return AllCondition(children) if split_op == "all" else AnyCondition(children)

    # 7. Unary negation over a single leaf (or single remaining expression)
    if m_not is not None:
        return NotCondition(
            parse_condition_tree(m_not.group("inner"), literals, depth=depth + 1)
        )

    # 8. Atomic leaf condition
    return _parse_leaf_condition(s, literals)


def parse_single_rule(
    *,
    rule_id: str,
    priority: int,
    enabled: bool,
    text: str,
) -> CompiledRule:
    """Lex and parse a single RawRuleItem into an immutable CompiledRule AST."""
    lexed = lex_rule_text(text, rule_id=rule_id)
    envelope = _extract_outcome_and_condition(lexed)
    when_ast = parse_condition_tree(envelope.condition_template, lexed.literals, depth=1)
    return CompiledRule.create(
        rule_id=rule_id,
        priority=priority,
        enabled=enabled,
        source_text=text,
        when=when_ast,
        then=envelope.outcome,
        stop=envelope.stop,
    )


__all__ = [
    "MAX_NESTING_DEPTH",
    "parse_condition_tree",
    "parse_single_rule",
]
