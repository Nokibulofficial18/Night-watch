"""Deterministic natural-language ruleset compiler with content-hash AST caching."""

from dataclasses import dataclass
import hashlib
import re

from app.domain.errors import CompilationFailedError
from app.rules.ast_nodes import ConditionNode
from app.rules.models import CompiledOutcome, CompiledRule, CompiledRuleset
from app.rules.parser import parse_single_rule
from app.schemas.events import RawRuleItem, RulesetBlock

_RULE_ID_CODE_RE = re.compile(r"^[A-Za-z]+[-_][A-Za-z0-9_-]+$")


@dataclass(frozen=True, slots=True)
class _CachedRuleAst:
    when: ConditionNode
    then: CompiledOutcome
    stop: bool


class DeterministicRuleCompiler:
    """
    Production natural-language rule compiler implementing RuleCompilerProtocol.

    Guarantees:
    - 100% deterministic compilation (zero runtime LLM or external network dependency).
    - Never uses eval(), exec(), or dynamic Python code execution.
    - Compiles all rules in a RulesetBlock atomically before returning CompiledRuleset;
      if any rule has invalid grammar, raises CompilationFailedError (HTTP 422) without
      mutating any active session state.
    - Caches immutable (when, then, stop) ASTs by SHA-256 of rule text for sub-ms compilation.
    """

    def __init__(self, *, enable_cache: bool = True) -> None:
        self._enable_cache = enable_cache
        self._cache: dict[str, _CachedRuleAst] = {}

    @property
    def cache_size(self) -> int:
        return len(self._cache)

    def compile_rule_item(self, item: RawRuleItem) -> CompiledRule:
        """Compile a single RawRuleItem into a CompiledRule AST."""
        if self._enable_cache:
            digest = hashlib.sha256(item.text.encode("utf-8")).hexdigest()
            cached = self._cache.get(digest)
            if cached is not None:
                # Still enforce §1.7 "no rule id" check against this item's own id on cache hit
                self._verify_rule_id_absent_outside_quotes(item.id, item.text)
                return CompiledRule.create(
                    rule_id=item.id,
                    priority=item.priority,
                    enabled=item.enabled,
                    source_text=item.text,
                    when=cached.when,
                    then=cached.then,
                    stop=cached.stop,
                )

        compiled = parse_single_rule(
            rule_id=item.id,
            priority=item.priority,
            enabled=item.enabled,
            text=item.text,
        )

        if self._enable_cache:
            digest = hashlib.sha256(item.text.encode("utf-8")).hexdigest()
            self._cache[digest] = _CachedRuleAst(
                when=compiled.when,
                then=compiled.then,
                stop=compiled.stop,
            )

        return compiled

    def compile_ruleset(self, ruleset: RulesetBlock) -> CompiledRuleset:
        """
        Atomically compile an entire RulesetBlock into an immutable CompiledRuleset.
        Raises CompilationFailedError if duplicate rule IDs exist or any rule fails grammar checks.
        """
        seen_ids: set[str] = set()
        compiled_rules: list[CompiledRule] = []

        for item in ruleset.rules:
            if item.id in seen_ids:
                raise CompilationFailedError(f"Duplicate rule id within ruleset: {item.id!r}")
            seen_ids.add(item.id)
            compiled_rules.append(self.compile_rule_item(item))

        return CompiledRuleset.from_compiled_rules(
            version=ruleset.version,
            default=ruleset.default,
            rules=compiled_rules,
        )

    @staticmethod
    def _verify_rule_id_absent_outside_quotes(rule_id: str, text: str) -> None:
        if not rule_id or not _RULE_ID_CODE_RE.match(rule_id):
            return
        # Strip double-quoted literals before checking for rule_id
        unquoted_chars: list[str] = []
        i = 0
        n = len(text)
        while i < n:
            if text[i] == '"':
                i += 1
                while i < n:
                    if text[i] == "\\" and i + 1 < n:
                        i += 2
                        continue
                    if text[i] == '"':
                        i += 1
                        break
                    i += 1
                unquoted_chars.append(" ")
            else:
                unquoted_chars.append(text[i])
                i += 1
        unquoted = "".join(unquoted_chars)
        if re.search(rf"(?<![A-Za-z0-9_-]){re.escape(rule_id)}(?![A-Za-z0-9_-])", unquoted):
            raise CompilationFailedError(f"Rule id '{rule_id}' must never appear in rule text")


__all__ = ["DeterministicRuleCompiler"]
