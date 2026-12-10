"""Lexical analysis and §1.7 lexical invariant enforcement for Night Watch rule texts."""

from dataclasses import dataclass
import re

from app.domain.errors import CompilationFailedError
from app.domain.facts import ALL_BUILTIN_FACT_NAMES, ALL_EVENT_FIELD_NAMES
from app.domain.feature_catalog import ALL_FEATURE_NAMES

# Private-use sentinel wrapping extracted double-quoted literals so user text can never collide
_QSTR_PREFIX = "\uFFF0Q"
_QSTR_SUFFIX = "\uFFF1"
QSTR_TOKEN_RE = re.compile(r"\uFFF0Q(?P<idx>\d+)\uFFF1")

# Forbidden dotted code identifiers (Rule Language §1.7: "Never a code name")
_DOTTED_CODE_NAME_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:f|event|account|txn|counterparty)\.[A-Za-z_][A-Za-z0-9_.]*"
)

# Forbidden snake_case field / event-type / outcome code identifiers in unquoted English prose
_FORBIDDEN_CODE_KEYWORDS: frozenset[str] = (
    frozenset(ALL_BUILTIN_FACT_NAMES)
    | frozenset(ALL_EVENT_FIELD_NAMES)
    | frozenset(ALL_FEATURE_NAMES)
    | frozenset(
        {
            # Event type code names containing underscores or ALL-CAPS code tokens
            "SESSION_START",
            "RULES_UPDATE",
            "SESSION_END",
            "DEVICE_CHANGE",
            "SIM_SWAP",
            "PASSWORD_RESET",
            "BENEFICIARY_ADD",
            "MFS_CASHOUT",
            "CARD_TXN",
            "BILL_PAY",
            "SALARY_CREDIT",
            "REMITTANCE_IN",
            "ANALYST_VERDICT",
            # Field snake_case code names
            "account_id",
            "customer_id",
            "device_id",
            "old_device_id",
            "new_device_id",
            "card_id",
            "agent_id",
            "home_geo",
            "account_age_days",
            "last_active_days",
            "avg_monthly_out",
            "first_seen",
            "biller_category",
            "source_country",
            "entry_mode",
            "ref_seq",
            "age_band",
            # Fraud-family snake_case code names
            "ACCOUNT_TAKEOVER",
            "MULE_ACTIVITY",
            "SOCIAL_ENGINEERING_SCAM",
            "CARD_TESTING",
            "DORMANT_REACTIVATION",
        }
    )
)

_FORBIDDEN_SNAKE_TOKENS_LOWER: frozenset[str] = frozenset(
    kw.lower() for kw in _FORBIDDEN_CODE_KEYWORDS if "_" in kw
)

# ALL-CAPS single-word event-type code keywords (excluding published enums like POS, RTGS, FRAUD)
_FORBIDDEN_ALLCAPS_EVENT_CODES: frozenset[str] = frozenset(
    {
        "LOGIN",
        "TRANSFER",
        "APPROVE",
        "HOLD",
        "DECLINE",
    }
)

# Rule Language §1.7 Numbers: never with comma separators, decimals, or unit abbreviations (50k, 10m)
_COMMA_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])-?\d{1,3}(?:,\d{3})+(?![A-Za-z0-9_])")
_DECIMAL_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])-?\d+\.\d+(?![A-Za-z0-9_])")
_ABBREV_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_-])-?\d+(?:[kKmMbB]|ms|sec|secs|min|mins|hr|hrs|h|d)\b"
)
_SPELLED_HOUR_RE = re.compile(
    r"\b(?:an\s+hour|one\s+hour|half\s+an\s+hour|a\s+couple\s+of\s+(?:minutes|hours))\b",
    re.IGNORECASE,
)

# Rule Language §1.7 Not and missing: "'Unless' is never used."
_UNLESS_RE = re.compile(r"\bunless\b", re.IGNORECASE)

# Forbidden symbolic programming operators in unquoted English prose
_SYMBOLIC_OP_RE = re.compile(r"(?:==|!=|>=|<=|&&|\|\||(?<!\w)[<>](?!\w))")

# Rule ID code pattern (e.g., R-ATO-02, RULE_1)
_RULE_ID_CODE_RE = re.compile(r"^[A-Za-z]+[-_][A-Za-z0-9_-]+$")


@dataclass(frozen=True, slots=True)
class LexedRuleText:
    """
    Normalized unquoted prose template + exact preserved double-quoted open string literals.
    Inside `template`, each quoted literal is replaced by `\\uFFF0Q{idx}\\uFFF1`.
    """

    original_text: str
    template: str
    literals: tuple[str, ...]

    def restore_quotes_for_debug(self, snippet: str) -> str:
        def _repl(match: re.Match[str]) -> str:
            idx = int(match.group("idx"))
            return f'"{self.literals[idx]}"'

        return QSTR_TOKEN_RE.sub(_repl, snippet)


def make_qstr_placeholder(index: int) -> str:
    return f"{_QSTR_PREFIX}{index}{_QSTR_SUFFIX}"


def lex_rule_text(text: str, *, rule_id: str | None = None) -> LexedRuleText:
    """
    Perform lexical analysis on a natural-language rule text:
    1. Extract double-quoted string literals preserving exact case, whitespace, and Bangla Unicode.
    2. Reject unclosed quotes, unbalanced parentheses, symbolic code operators, forbidden code
       identifiers (§1.7 Names), comma/abbreviated/decimal numbers (§1.7 Numbers), and 'unless'.
    3. Normalize typographic apostrophes/dashes and collapse whitespace outside quoted literals.
    """
    if type(text) is not str or not text.strip():
        raise CompilationFailedError("Rule text must be a non-empty string")

    if "\uFFF0" in text or "\uFFF1" in text:
        raise CompilationFailedError("Invalid private-use control character in rule text")

    literals: list[str] = []
    out_chars: list[str] = []
    i = 0
    n = len(text)

    while i < n:
        ch = text[i]
        if ch == '"':
            i += 1
            buf: list[str] = []
            closed = False
            while i < n:
                c = text[i]
                if c == "\\" and i + 1 < n and text[i + 1] in ('"', "\\"):
                    buf.append(text[i + 1])
                    i += 2
                    continue
                if c == '"':
                    closed = True
                    i += 1
                    break
                buf.append(c)
                i += 1
            if not closed:
                raise CompilationFailedError("Unclosed double-quoted string literal in rule text")
            lit_idx = len(literals)
            literals.append("".join(buf))
            out_chars.append(f" {make_qstr_placeholder(lit_idx)} ")
        else:
            out_chars.append(ch)
            i += 1

    unquoted = "".join(out_chars)

    # Normalize typographic apostrophes and en-dashes outside quoted literals only
    unquoted = (
        unquoted.replace("’", "'")
        .replace("‘", "'")
        .replace("–", "-")
        .replace("—", " - ")
    )

    # Reject typographic curly double quotes in unquoted text (unclosed or non-ASCII quotes)
    if "“" in unquoted or "”" in unquoted:
        raise CompilationFailedError("Open text literals must use standard double quotes")

    # Enforce balanced parentheses outside quoted strings
    paren_depth = 0
    for ch in unquoted:
        if ch == "(":
            paren_depth += 1
        elif ch == ")":
            paren_depth -= 1
            if paren_depth < 0:
                raise CompilationFailedError("Unbalanced closing parenthesis ')' in rule text")
    if paren_depth != 0:
        raise CompilationFailedError("Unclosed opening parenthesis '(' in rule text")

    # Reject symbolic code operators (==, !=, >=, <=, &&, ||, <, >)
    if _SYMBOLIC_OP_RE.search(unquoted):
        raise CompilationFailedError("Symbolic code operators are forbidden in §1.7 rule text")

    # Reject dotted code identifiers (f.*, event.*, account.*, txn.*, counterparty.*)
    if _DOTTED_CODE_NAME_RE.search(unquoted):
        raise CompilationFailedError("Dotted code identifiers are forbidden in §1.7 rule text")

    # Reject snake_case code keywords and ALL-CAPS event/decision code keywords in unquoted prose
    for word_match in re.finditer(r"[A-Za-z_][A-Za-z0-9_]*", unquoted):
        token = word_match.group(0)
        if token in _FORBIDDEN_ALLCAPS_EVENT_CODES:
            raise CompilationFailedError(f"Code keyword '{token}' is forbidden in §1.7 rule text")
        if token.lower() in _FORBIDDEN_SNAKE_TOKENS_LOWER:
            raise CompilationFailedError(
                f"Code identifier '{token}' is forbidden in §1.7 rule text"
            )

    # Reject rule's own rule_id appearing inside text (§1.7: "no rule id")
    if rule_id and _RULE_ID_CODE_RE.match(rule_id):
        rule_id_re = re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(rule_id)}(?![A-Za-z0-9_-])")
        if rule_id_re.search(unquoted):
            raise CompilationFailedError(f"Rule id '{rule_id}' must never appear in rule text")

    # Reject forbidden number notations (§1.7 Numbers)
    if _COMMA_NUMBER_RE.search(unquoted):
        raise CompilationFailedError("Comma separators in numbers are forbidden in §1.7 rule text")
    if _DECIMAL_NUMBER_RE.search(unquoted):
        raise CompilationFailedError("Non-integer decimal numbers are forbidden in §1.7 rule text")
    if _ABBREV_NUMBER_RE.search(unquoted):
        raise CompilationFailedError("Abbreviated numbers (e.g. 50k, 10m) are forbidden in §1.7")
    if _SPELLED_HOUR_RE.search(unquoted):
        raise CompilationFailedError("Abbreviated durations ('an hour') are forbidden in §1.7")

    # Reject forbidden 'unless' (§1.7 Not and missing)
    if _UNLESS_RE.search(unquoted):
        raise CompilationFailedError("'unless' is forbidden in §1.7 rule text")

    normalized_template = re.sub(r"\s+", " ", unquoted).strip()
    return LexedRuleText(
        original_text=text,
        template=normalized_template,
        literals=tuple(literals),
    )


__all__ = [
    "LexedRuleText",
    "QSTR_TOKEN_RE",
    "lex_rule_text",
    "make_qstr_placeholder",
]
