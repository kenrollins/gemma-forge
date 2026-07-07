# NOTE: Do NOT add `from __future__ import annotations` to this module.
# ADK's FunctionTool parser requires real type objects, not lazy strings.

"""Ralph loop — skill-agnostic reflexion harness.

Architecture (based on Shinn et al. NeurIPS 2023 + Anthropic harness patterns):

  OUTER LOOP: Architect picks a work item from remaining list
  INNER LOOP (time-budgeted per item):
    1. Architect plans approach (informed by episodic memory)
    2. Worker generates fix/change
    3. HARNESS validates against banned approaches
    4. HARNESS executes via skill's Executor
    5. HARNESS evaluates via skill's Evaluator → EvalResult with FailureMode
    6. If PASS → checkpoint progress, break inner loop
    7. If FAIL → triage failure mode, revert via Checkpoint, reflect, retry
  Escalation: time_budget | retry_ceiling | architect_preemptive

The harness operates on five abstract interfaces (WorkQueue, Executor,
Evaluator, Checkpoint, WorkItem) — see interfaces.py. Skills implement
these for their domain. The harness never imports skill-specific modules.

Memory tiers:
  - Working: per-attempt conversation (cleared each try via fresh ADK session)
  - Episodic: per-item attempts + reflections (cleared when item resolved)
  - Semantic: cross-task banned approaches + preferred tools (persists entire run)

Model decisions: which item, which approach, what fix, why it failed
Harness decisions: retry policy, validation, revert, evaluation triage, termination
"""

import asyncio
import contextlib
import json
import logging
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

import yaml
from google.adk.agents.llm_agent import Agent
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from gemma_forge.harness.agents import (
    ARCHITECT_INSTRUCTION,
    REFLECTOR_INSTRUCTION,
    WORKER_INSTRUCTION,
)
from gemma_forge.harness.interfaces import (
    EvalResult,
    FailureMode,
    SkillRuntime,
    WorkItem,
)
from gemma_forge.harness.ordering import (
    OrderingConstraint,
    filter_deferred,
    load_constraints_from_manifest,
)
from gemma_forge.harness.task_graph import TaskGraph
from gemma_forge.memory.reflector_parser import (
    TIPS_JSON_INSTRUCTIONS,
    parse_tips_json,
)
from gemma_forge.memory.retrieval import (
    assemble_tips_for_rule,
    log_retrievals,
    update_retrieval_attempt_ids,
    update_retrieval_outcomes,
)
from gemma_forge.memory.tip_writer import Tip, TipWriter
from gemma_forge.models.vllm_llm import VllmLlm
from gemma_forge.skills.base import Skill
from gemma_forge.skills.loader import load_skill

logger = logging.getLogger(__name__)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)


# -- Context budget helpers ---------------------------------------------------
#
# See docs/whitepaper/improvements/03-context-budget-assembly.md for design.
# Rough 4-chars-per-token estimation is within ~20% for English/code and
# good enough for budget decisions. We don't need exact tokenization.


def est_tokens(text: str) -> int:
    """Rough token count estimate (4 chars/token). Within ~20% for English."""
    if not text:
        return 0
    return len(text) // 4 + 1


def assemble_prompt(
    sections: list[tuple[int, str, str]],
    budget_tokens: int,
) -> tuple[str, dict]:
    """Assemble a prompt from prioritized sections within a token budget.

    Args:
        sections: list of (priority, label, content). Lower priority = more essential;
                  included first. Higher priority numbers get dropped/truncated when tight.
        budget_tokens: max estimated tokens for the resulting prompt body.

    Returns:
        (assembled_text, metadata) where metadata has:
          - used_tokens: estimated tokens in the assembled output
          - budget_tokens: the budget
          - sections_included: labels of sections that fit
          - sections_dropped: labels of sections that did not fit
          - sections_truncated: labels of sections that were truncated to fit
    """
    sorted_sections = sorted(sections, key=lambda s: s[0])
    included: list[tuple[int, str, str]] = []
    dropped: list[str] = []
    truncated: list[str] = []
    used = 0

    for prio, label, content in sorted_sections:
        est = est_tokens(content)
        if used + est <= budget_tokens:
            included.append((prio, label, content))
            used += est
            continue
        # Doesn't fit whole. Try to truncate if there's enough room for a useful chunk.
        remaining = budget_tokens - used
        if remaining > 50:
            # remaining tokens × 4 chars/token, minus space for a truncation marker
            take_chars = max(200, remaining * 4 - 40)
            if take_chars < len(content):
                truncated_content = content[:take_chars] + "\n[...truncated for context budget...]"
            else:
                truncated_content = content
            included.append((prio, label, truncated_content))
            used += est_tokens(truncated_content)
            truncated.append(label)
            # After truncation we've filled the remainder; drop everything else
            remaining_idx = sorted_sections.index((prio, label, content)) + 1
            dropped.extend(s[1] for s in sorted_sections[remaining_idx:])
            break
        else:
            dropped.append(label)

    # Preserve priority order in output
    included.sort(key=lambda s: s[0])
    body = "\n\n".join(content for _, _, content in included)
    meta = {
        "used_tokens": used,
        "budget_tokens": budget_tokens,
        "sections_included": [label for _, label, _ in included if label not in truncated],
        "sections_truncated": truncated,
        "sections_dropped": dropped,
    }
    return body, meta


# -- Memory tiers -------------------------------------------------------------


@dataclass
class EpisodicMemory:
    """Per-rule memory: what approaches were tried and what the Reflector distilled.

    Each attempt entry is:
      { approach: str (200 chars), result: str (80 chars),
        reflection: str (raw text, for event log), lesson: str (distilled, 120 chars) }

    For prompt assembly we prefer `lesson` (compact, LLM-distilled) over raw
    approach/result/reflection. The raw data stays in the log for post-run
    analysis but is not injected into subsequent prompts.
    """

    rule_id: str
    attempts: list = field(default_factory=list)

    def summary(self, max_attempts: int = 5, max_chars: int = 1200) -> str:
        """Compact summary using distilled lessons, capped at last N attempts.

        Also hard-caps total output to max_chars to prevent context overflow
        on high-attempt items where even 5 distilled lessons can be long.
        """
        if not self.attempts:
            return "No prior attempts."
        recent = self.attempts[-max_attempts:]
        lines = [
            f"Prior attempts on {self.rule_id} ({len(self.attempts)} total, showing last {len(recent)}):"
        ]
        base_i = len(self.attempts) - len(recent) + 1
        for offset, a in enumerate(recent):
            i = base_i + offset
            # Prefer distilled lesson; fall back to approach/result/reflection clipped hard
            lesson = a.get("lesson", "").strip()
            if lesson:
                lines.append(f"  Attempt {i}: {lesson[:200]}")
            else:
                lines.append(f"  Attempt {i}: {a.get('approach', '?')[:80]}")
                lines.append(f"    Result: {a.get('result', '?')[:80]}")
                ref = a.get("reflection", "")
                if ref:
                    lines.append(f"    Reflection: {ref[:120]}")
        result = "\n".join(lines)
        if len(result) > max_chars:
            result = result[:max_chars] + "\n[...episodic memory truncated for context budget...]"
        return result

    def full_summary(self) -> str:
        """Uncapped summary — used only for the Reflector's context when analyzing failures."""
        if not self.attempts:
            return "No prior attempts."
        lines = [f"Prior attempts on {self.rule_id} ({len(self.attempts)} total):"]
        for i, a in enumerate(self.attempts, 1):
            lesson = a.get("lesson", "").strip()
            if lesson:
                lines.append(f"  Attempt {i}: {lesson[:240]}")
            else:
                lines.append(f"  Attempt {i}: {a.get('approach', '?')[:100]}")
                lines.append(f"    Result: {a.get('result', '?')[:100]}")
                ref = a.get("reflection", "")
                if ref:
                    lines.append(f"    Reflection: {ref[:160]}")
        return "\n".join(lines)


@dataclass
class SemanticMemory:
    """Cross-task memory: banned approaches, preferred tools, lessons learned."""

    banned_patterns: list = field(default_factory=list)  # regex patterns to reject
    preferred_approaches: list = field(default_factory=list)
    lessons: list = field(default_factory=list)

    # Always-banned for safety
    ALWAYS_BANNED: ClassVar[list[str]] = [
        r"\bsystemctl\s+(stop|disable)\s+sshd",
        r"\bsystemctl\s+(stop|disable)\s+firewalld",
        r"\breboot\b",
        r"\bshutdown\b",
        r"\binit\s+[06]\b",
    ]

    def validate_script(self, script: str) -> tuple:
        """Check script against all bans. Returns (ok, reason)."""
        for pattern in self.ALWAYS_BANNED + self.banned_patterns:
            if re.search(pattern, script, re.IGNORECASE):
                return False, f"Script contains banned pattern: {pattern}"
        return True, "ok"

    def summary(self) -> str:
        lines = []
        if self.banned_patterns:
            lines.append("BANNED APPROACHES (harness will reject scripts containing these):")
            for b in self.banned_patterns[-10:]:
                lines.append(f"  ✗ {b}")
        if self.preferred_approaches:
            lines.append("PREFERRED APPROACHES:")
            for p in self.preferred_approaches[-5:]:
                lines.append(f"  ✓ {p}")
        if self.lessons:
            lines.append("STRATEGIC LESSONS (from prior runs and this run):")
            # Show up to 8 lessons. Prior-run lessons (tagged [prior run]) sort
            # first since they carry cross-run weight; within-run lessons follow.
            prior = [lesson for lesson in self.lessons if lesson.startswith("[prior run]")]
            current = [lesson for lesson in self.lessons if not lesson.startswith("[prior run]")]
            display = (prior + current)[-8:]
            for lesson in display:
                lines.append(f"  • {lesson}")
        return "\n".join(lines) if lines else ""


def categorize_rule(rule_id: str) -> str:
    """Classify a STIG rule into a coarse family for dashboards / analysis.

    DEPRECATED: Kept for backward compatibility with existing test imports.
    New code should use the skill runtime's categorization.
    """
    rid = rule_id.lower()
    name = rid.split("content_rule_", 1)[-1]
    if "aide" in rid:
        return "integrity-monitoring"
    if any(k in rid for k in ("fips", "crypto", "hash", "cipher", "ssl", "tls")):
        return "cryptography"
    # Partition/mount rules check before "audit" substring: rules like
    # partition_for_var_log_audit are filesystem-shaped even though the
    # path contains "audit". Audit rules (audit_rules_*, auditd_*) start
    # with the audit prefix, never with partition_for_ / mount_option_,
    # so they still fall through to the audit branch below.
    if name.startswith("partition_for_") or name.startswith("mount_option_"):
        return "filesystem"
    if "audit" in rid:
        return "audit"
    if "sudo" in rid or "nopasswd" in rid:
        return "privileged-access"
    if "partition" in rid or "mount" in rid:
        return "filesystem"
    if "selinux" in rid:
        return "mac"
    if any(k in rid for k in ("kernel", "sysctl", "grub", "boot")):
        return "kernel"
    if any(k in rid for k in ("firewall", "firewalld", "iptables")):
        return "network-firewall"
    if "ssh" in rid:
        return "ssh"
    if any(k in rid for k in ("password", "pam", "faillock")):
        return "authentication"
    if any(k in rid for k in ("banner", "motd", "issue")):
        return "banner"
    if any(k in rid for k in ("package", "rpm", "dnf", "gpg")):
        return "package-management"
    if any(k in rid for k in ("log", "rsyslog", "journald")):
        return "logging"
    if "service" in rid or "systemd" in rid:
        return "service-config"
    if any(k in rid for k in ("user", "account", "umask")):
        return "user-account"
    return "other"


def reflection_first_sentence(text: str) -> str:
    """Extract the first meaningful sentence for plateau detection."""
    if not text:
        return ""
    # Strip markdown / code fences
    cleaned = re.sub(r"```[a-z]*", "", text).strip()
    # Look for "Pattern identified:" marker specifically
    m = re.search(r"pattern identified:\s*([^\n\.]*\.?)", cleaned, re.IGNORECASE)
    if m:
        return m.group(1).strip().lower()[:160]
    # Fall back to first 160 chars of non-empty content
    for line in cleaned.split("\n"):
        line = line.strip()
        if len(line) > 15:
            return line.lower()[:160]
    return ""


_PLATEAU_STOPWORDS = frozenset(
    [
        "the",
        "a",
        "an",
        "is",
        "to",
        "of",
        "on",
        "in",
        "for",
        "at",
        "by",
        "as",
        "it",
        "this",
        "that",
        "these",
        "those",
        "or",
        "and",
        "but",
        "with",
        "from",
        "not",
        "be",
        "been",
        "can",
        "may",
        "will",
        "would",
        "should",
        "should",
        "must",
        "was",
        "were",
        "are",
        "have",
        "has",
        "had",
        "do",
        "does",
        "did",
        "am",
        "been",
        "being",
        "im",
        "been",
        "all",
        "any",
        "any",
        "each",
        "every",
        "some",
        "such",
        "no",
        "nor",
        "most",
        "more",
        "less",
        "than",
        "then",
        "so",
        "if",
        "because",
        "while",
        "when",
        "where",
        "what",
        "which",
        "who",
        "whom",
        "whose",
        "how",
        "whether",
    ]
)


def _keyword_set(text: str) -> frozenset[str]:
    """Extract a content-keyword frozen set from reflection text.

    Used as the atom for semantic similarity comparison. Normalization:
    - Lowercase
    - Strip code fences and punctuation
    - Prefer the "Pattern identified: ..." clause if present
    - Drop stopwords and 1-2 char tokens
    - Strip trailing 's' plurals
    """
    if not text:
        return frozenset()
    s = text.lower()
    s = re.sub(r"```[a-z]*", "", s)
    m = re.search(r"pattern identified:\s*([^\n\.]*\.?)", s)
    if m:
        s = m.group(1)
    s = re.sub(r"[^\w\s]", " ", s)
    toks = [w for w in s.split() if w not in _PLATEAU_STOPWORDS and len(w) > 2]
    toks = [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in toks]
    return frozenset(toks)


def is_similar(a: str, b: str, min_shared: int = 3) -> bool:
    """True if two strings share at least `min_shared` content keywords.

    This is what the plateau detector uses internally. Simple, robust to
    length differences, and language-agnostic enough to handle the Reflector's
    tendency to re-word the same insight with varying elaboration.
    """
    ka, kb = _keyword_set(a), _keyword_set(b)
    return len(ka & kb) >= min_shared


def parse_architect_verdict(text: str) -> dict:
    """Extract VERDICT and NEW_PLAN from an architect re-engagement response.

    The architect, in re-engagement mode, is asked to return:
        VERDICT: <CONTINUE|PIVOT|ESCALATE>
        REASONING: ...
        NEW_PLAN: ...

    But LLMs produce many variations: markdown wrapping, different cases,
    extra whitespace, prefixed prose, reordered fields. This parser tries
    to handle the realistic variations and falls back to CONTINUE (the
    safe default — keep grinding) if it cannot find a parseable verdict.

    Returns a dict with keys:
        - verdict: "CONTINUE" | "PIVOT" | "ESCALATE"
        - new_plan: str (may be empty)
        - parsed_cleanly: bool (False if we fell back to default)

    See docs/whitepaper/architecture/01-reflexive-agent-harness-failure-modes.md
    failure mode 5 (authority hierarchy gap) for the architectural context.
    """
    if not text:
        return {"verdict": "CONTINUE", "new_plan": "", "parsed_cleanly": False}

    verdict = None
    new_plan = ""

    # Find the FIRST line that asserts a verdict. Tolerate inline prefixes,
    # case variations, extra whitespace, and surrounding markdown.
    lines = text.split("\n")
    for raw in lines:
        line = raw.strip().lstrip("`*#- ").rstrip("`*").strip()
        upper = line.upper()
        # Look for "VERDICT:" anywhere in the line, not just at start —
        # tolerates "FINAL VERDICT:" or "After analysis, VERDICT:"
        if "VERDICT:" in upper and verdict is None:
            after = upper.split("VERDICT:", 1)[1].strip()
            if after.startswith("ESCALATE") or "ESCALATE" in after.split()[:2]:
                verdict = "ESCALATE"
            elif after.startswith("PIVOT") or "PIVOT" in after.split()[:2]:
                verdict = "PIVOT"
            elif after.startswith("CONTINUE") or "CONTINUE" in after.split()[:2]:
                verdict = "CONTINUE"
        if "NEW_PLAN:" in upper and not new_plan:
            after_idx = raw.upper().index("NEW_PLAN:") + len("NEW_PLAN:")
            new_plan = raw[after_idx:].strip().strip("`*").strip()

    if verdict is None:
        return {"verdict": "CONTINUE", "new_plan": new_plan, "parsed_cleanly": False}

    return {"verdict": verdict, "new_plan": new_plan[:1000], "parsed_cleanly": True}


def detect_plateau(recent_reflections: list, window: int = 3, min_shared: int = 3) -> bool:
    """True if the last `window` reflections share at least `min_shared`
    content keywords across ALL of them (set intersection).

    Replaces the naive first-sentence exact-match detector with a keyword-
    intersection approach that's robust to cosmetic rewrites. See
    docs/whitepaper/journey/14-overnight-run-findings.md Finding 2 for why
    the old detector saw 0% plateau when the real rate was ~76% (empirically
    measured against the overnight run).

    Not a stopping rule by itself — used as a metric and as a signal for
    architect re-engagement.
    """
    if len(recent_reflections) < window:
        return False
    keyword_sets = [_keyword_set(r) for r in recent_reflections[-window:]]
    if any(len(k) < min_shared for k in keyword_sets):
        return False
    intersection = set(keyword_sets[0])
    for k in keyword_sets[1:]:
        intersection &= k
    return len(intersection) >= min_shared


def match_rule_in_response(candidates: list[dict], response: str) -> dict | None:
    """Identify which candidate work item the Architect named in free text.

    The Architect replies in prose; the harness must map that back to exactly
    one candidate. Two properties matter and the naive ``rule_id in response``
    substring test violates both:

    1. **Boundary safety.** Work-item ids have prefix relationships (a STIG
       rule id can be a strict substring of a longer one). A bare ``in`` test
       matches the shorter id even when the Architect named the longer one.
       We require the character following the match to not continue the
       identifier (``[\\w-]``), and we try the **longest** ids first so the
       most specific id wins when several match. (A trailing ``.`` is treated
       as a boundary, not part of the id — work-item ids carry dots only in
       their fixed prefix, e.g. ``xccdf_org.ssgproject.content_rule_*``, and
       never end on one, so a sentence-final period still matches.)
    2. **Determinism over list order.** The naive loop returned the first
       list-order match; longest-first makes the result independent of pool
       ordering.

    Returns the matched candidate dict, or ``None`` if nothing matched (the
    caller decides the fallback — historically ``candidate_pool[0]``). A
    full-phrase title match is used only as a fallback after id matching,
    since titles are short and can appear incidentally in prose.

    Pure function (no I/O) so it is exhaustively unit-testable — see
    tests/test_harness_helpers.py::TestMatchRuleInResponse.
    """
    if not response or not candidates:
        return None
    # Longest rule_id first: when ids share a prefix, the most specific match
    # wins regardless of candidate list order.
    for rule in sorted(candidates, key=lambda r: len(r.get("rule_id", "")), reverse=True):
        rid = rule.get("rule_id", "")
        if not rid:
            continue
        # Right-boundary check: the id must not be immediately followed by a
        # character that would make it a fragment of a longer identifier.
        if re.search(re.escape(rid) + r"(?![\w-])", response):
            return rule
    # Title fallback — require the full title to appear as a phrase.
    low = response.lower()
    for rule in candidates:
        title = (rule.get("title") or "").lower().strip()
        if title and title in low:
            return rule
    return None


@dataclass
class RunState:
    """Persistent state across the entire run."""

    failing_rules: list = field(default_factory=list)
    remediated: list = field(default_factory=list)
    escalated: list = field(default_factory=list)  # failed after max retries OR time budget
    skipped: list = field(default_factory=list)
    # Deferred verification — items whose fix was applied but can't be
    # verified until an external event (reboot, service restart, etc.).
    # Populated by eval-triage when FailureMode is in the skill's
    # deferrable_failure_modes. Post-loop phase resolves + re-evaluates.
    pending_verification: list = field(default_factory=list)
    current_rule: dict | None = None
    current_iteration: int = 0
    semantic: SemanticMemory = field(default_factory=SemanticMemory)
    episodic: dict = field(default_factory=dict)  # rule_id -> EpisodicMemory

    def get_episodic(self, rule_id: str) -> EpisodicMemory:
        if rule_id not in self.episodic:
            self.episodic[rule_id] = EpisodicMemory(rule_id=rule_id)
        return self.episodic[rule_id]

    def summary_for_architect(
        self,
        budget_tokens: int = 3000,
        visible_rules: list | None = None,
    ) -> tuple[str, dict]:
        """Budgeted run-state summary for the Architect's prompt.

        Returns (text, assembly_meta). Sections are prioritized so that even
        under tight budget, the architect always sees the high-level counts,
        the top remaining rules, and the semantic memory. Dropped first when
        budget is tight: older remediated / escalated entries.

        If ``visible_rules`` is provided, the Architect's candidate pool is
        filtered to that subset (used by ordering-constraint enforcement).
        Otherwise all ``failing_rules`` are visible.
        """
        sections: list[tuple[int, str, str]] = []

        candidate_pool = visible_rules if visible_rules is not None else self.failing_rules

        # 0: Run counts — always kept
        header = (
            f"RUN STATE (iteration {self.current_iteration}):\n"
            f"  Fixed: {len(self.remediated)} | Escalated: {len(self.escalated)} | "
            f"Skipped: {len(self.skipped)} | Remaining: {len(self.failing_rules)}"
        )
        sections.append((0, "header", header))

        # 1: Top of the failing-rules list (what architect will pick from)
        if candidate_pool:
            n_show = min(15, len(candidate_pool))
            lines = [f"Remaining rules (top {n_show} of {len(candidate_pool)}):"]
            for r in candidate_pool[:n_show]:
                lines.append(f"  - {r['rule_id']}: {r['title']}")
            sections.append((1, "failing_rules", "\n".join(lines)))

        # 2: Semantic memory (banned patterns, lessons) — compact already
        sem = self.semantic.summary()
        if sem:
            sections.append((2, "semantic_memory", sem))

        # 3: Recent escalations — shows what to avoid picking again (bounded)
        if self.escalated:
            n_show = min(10, len(self.escalated))
            lines = [f"Recently escalated ({n_show} of {len(self.escalated)}) — do not reselect:"]
            for r in self.escalated[-n_show:]:
                reason = r.get("reason", "?")
                lines.append(f"  ✗ {r['rule_id']} [{reason}]")
            sections.append((3, "escalated_recent", "\n".join(lines)))

        # 4: Recent remediations — shows working patterns for reference
        if self.remediated:
            n_show = min(8, len(self.remediated))
            lines = [f"Recently remediated ({n_show} of {len(self.remediated)}):"]
            for r in self.remediated[-n_show:]:
                lines.append(f"  ✓ {r['rule_id']}: {r['title']}")
            sections.append((4, "remediated_recent", "\n".join(lines)))

        # 5: Older escalations — lowest priority, drop first
        if len(self.escalated) > 10:
            older = self.escalated[:-10]
            lines = [f"Older escalations ({len(older)}):"]
            for r in older[-20:]:  # hard cap
                lines.append(f"  ✗ {r['rule_id']}")
            sections.append((5, "escalated_older", "\n".join(lines)))

        return assemble_prompt(sections, budget_tokens=budget_tokens)


# -- Single-agent turn --------------------------------------------------------


async def _run_agent_turn(
    agent: Agent,
    session_service: InMemorySessionService,
    message: str,
    run_log=None,
    max_tool_calls: int = 1,
) -> str:
    """Run ONE agent turn with a FRESH session (working memory cleared).

    Enforces `max_tool_calls` tool invocations per turn. If the LLM attempts
    to call a tool after the limit is reached, the turn is cut short and an
    explicit tool_call_capped event is logged.

    This is the Layer 2 defense for the Worker internal retry bug — see
    docs/whitepaper/improvements/02-worker-single-action-enforcement.md and
    docs/whitepaper/journey/14-overnight-run-findings.md Finding 4.
    The outer reflexion loop is responsible for retries with reflection;
    agents should not retry tool calls on their own.
    """
    turn_start = time.time()

    runner = Runner(app_name="gemma-forge", agent=agent, session_service=session_service)
    session = session_service.create_session(app_name="gemma-forge", user_id="operator")

    response_parts: list = []
    first_token_time = None
    total_tokens = {"prompt": 0, "completion": 0}
    total_mtp = {"drafts": 0, "drafted": 0, "accepted": 0}
    tool_calls_seen = 0
    capped = False

    async for event in runner.run_async(
        user_id="operator",
        session_id=session.id,
        new_message=types.Content(role="user", parts=[types.Part(text=message)]),
    ):
        if event.content and event.content.parts:
            for part in event.content.parts:
                if part.text:
                    if first_token_time is None:
                        first_token_time = time.time()
                    logger.info("[%s] %s", event.author, part.text[:300])
                    response_parts.append(part.text)
                if part.function_call:
                    tool_calls_seen += 1
                    if tool_calls_seen > max_tool_calls:
                        # Layer 2 defense: agent tried to call a tool beyond the cap.
                        # End the turn immediately — the outer loop will handle retry with reflection.
                        logger.warning(
                            "[%s] Tool call #%d exceeds cap of %d — ending turn early (bypassed retry loop)",
                            event.author,
                            tool_calls_seen,
                            max_tool_calls,
                        )
                        if run_log:
                            run_log.log(
                                "tool_call_capped",
                                agent.name,
                                {
                                    "attempted_count": tool_calls_seen,
                                    "max_allowed": max_tool_calls,
                                    "tool": part.function_call.name,
                                },
                            )
                        capped = True
                        break  # exit parts loop
                    if first_token_time is None:
                        first_token_time = time.time()
                    logger.info(
                        "[%s] \u2192 TOOL: %s(%s)",
                        event.author,
                        part.function_call.name,
                        str(part.function_call.args)[:200],
                    )
                    if run_log:
                        run_log.log_tool_call(
                            event.author,
                            part.function_call.name,
                            dict(part.function_call.args) if part.function_call.args else {},
                        )
                if part.function_response:
                    # Cap tool response logging. The actual response seen by the model
                    # within the ADK turn can be larger, but we truncate what we log.
                    resp = str(part.function_response.response)[:1500]
                    logger.info("[%s] \u2190 RESULT: %s", event.author, resp[:200])
                    if run_log:
                        run_log.log_tool_result(
                            event.author, part.function_response.name or "unknown", resp
                        )

        if event.custom_metadata and "usage" in event.custom_metadata:
            usage = event.custom_metadata["usage"]
            total_tokens["prompt"] += usage.get("prompt_tokens", 0)
            total_tokens["completion"] += usage.get("completion_tokens", 0)
        # DEF-23: per-call MTP delta from vllm_llm.py; accumulate across
        # events in this turn so the JSONL agent_response carries it.
        if event.custom_metadata and event.custom_metadata.get("mtp"):
            _mtp = event.custom_metadata["mtp"]
            if isinstance(_mtp, dict):
                total_mtp["drafts"] += int(_mtp.get("drafts") or 0)
                total_mtp["drafted"] += int(_mtp.get("drafted") or 0)
                total_mtp["accepted"] += int(_mtp.get("accepted") or 0)

        if event.error_message:
            logger.error("[%s] ERROR: %s", event.author, event.error_message)
            if run_log:
                run_log.log_error(event.author, event.error_message)

        if capped:
            # Synthesize a closing text response so downstream logic has something sensible.
            response_parts.append(
                f"[harness] tool cap reached ({max_tool_calls}); ending turn to avoid "
                f"bypassing the reflection loop. The outer harness will retry if needed."
            )
            break  # exit the event loop cleanly

    turn_end = time.time()
    turn_elapsed = turn_end - turn_start
    ttft = (first_token_time - turn_start) if first_token_time else turn_elapsed
    tok_per_sec = (
        (total_tokens["completion"] / turn_elapsed)
        if turn_elapsed > 0 and total_tokens["completion"] > 0
        else 0
    )

    if run_log and response_parts:
        # DEF-23: surface per-call MTP delta in the JSONL alongside tokens
        # and timing. The data is already computed at the LLM layer
        # (vllm_llm._snapshot_mtp_counters); ralph.py just needs to project
        # the accumulated turn-level totals into the agent_response row.
        mtp_payload: dict | None = None
        if total_mtp["drafts"] > 0:
            acc = (
                (total_mtp["accepted"] / total_mtp["drafted"]) if total_mtp["drafted"] > 0 else None
            )
            tps = 1.0 + total_mtp["accepted"] / total_mtp["drafts"]
            mtp_payload = {
                "drafts": total_mtp["drafts"],
                "drafted": total_mtp["drafted"],
                "accepted": total_mtp["accepted"],
                "acceptance": round(acc, 3) if acc is not None else None,
                "tokens_per_step": round(tps, 3),
            }
        run_log.log(
            "agent_response",
            agent.name,
            {
                "text": "\n".join(response_parts)[:1000],
                "tokens": total_tokens if total_tokens["completion"] > 0 else None,
                "timing": {
                    "turn_elapsed_s": round(turn_elapsed, 2),
                    "ttft_s": round(ttft, 2),
                    "tok_per_sec": round(tok_per_sec, 1),
                },
                "model": agent.model.served_model_name
                if hasattr(agent.model, "served_model_name")
                else "unknown",
                "tool_calls": tool_calls_seen,
                "capped": capped,
                "mtp": mtp_payload,
            },
            include_gpu=True,
        )

    return "\n".join(response_parts).strip()


# -- Evaluation triage --------------------------------------------------------
#
# The harness classifies failure modes and routes responses:
#   HEALTH_FAILURE → immediate revert (target is broken)
#   EVALUATOR_GAP  → revert, count toward scanner-gap early escalation
#   FALSE_NEGATIVE → accept the change (evaluator passed but noise triggered)
#   CLEAN_FAILURE  → normal revert + reflect cycle


@dataclass
class TriageState:
    """Tracks per-item evaluation patterns for triage decisions."""

    evaluator_gap_count: int = 0  # consecutive health-ok but evaluator-fail
    distinct_approaches_in_gap: list = field(default_factory=list)

    def record_gap(self, approach_summary: str) -> None:
        self.evaluator_gap_count += 1
        # Track distinct approaches (by first 80 chars)
        key = approach_summary[:80]
        if key not in self.distinct_approaches_in_gap:
            self.distinct_approaches_in_gap.append(key)

    def is_scanner_gap(self, threshold: int = 3) -> bool:
        """True if we've seen enough distinct approaches fail the evaluator
        while the target stays healthy — indicates a knowledge gap, not a logic gap."""
        return (
            self.evaluator_gap_count >= threshold
            and len(self.distinct_approaches_in_gap) >= threshold
        )


# -- Main loop ----------------------------------------------------------------


def _build_skill_runtime(skill: Skill, harness_cfg: dict) -> SkillRuntime:
    """Instantiate the skill's runtime via its manifest-declared builder.

    The skill's `runtime:` block in skill.yaml names a module path + builder
    function. The harness imports the module dynamically and calls
    `<builder>(harness_cfg) -> SkillRuntime`. The builder decides what it
    needs from harness_cfg (vm, stig, cve, detection, etc.) — the harness
    has no per-skill knowledge.

    Adding a new skill is now: drop a skills/<name>/skill.yaml with a
    `runtime:` block + a runtime.py with a build_runtime() function.
    No ralph.py edit required.
    """
    rt_cfg = skill.manifest.runtime
    module_path = skill.skill_dir / rt_cfg.module
    if not module_path.is_file():
        raise RuntimeError(
            f"Skill '{skill.name}': runtime module not found at {module_path} "
            f"(declared by manifest.runtime.module='{rt_cfg.module}')"
        )

    import importlib.util

    spec = importlib.util.spec_from_file_location(
        f"skill_runtime_{skill.skill_dir.name}",
        module_path,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load skill runtime module from {module_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    builder = getattr(mod, rt_cfg.builder, None)
    if builder is None:
        raise RuntimeError(
            f"Skill '{skill.name}': runtime module {module_path} has no "
            f"'{rt_cfg.builder}' function (declared by manifest.runtime.builder)"
        )
    return builder(harness_cfg)


async def run_ralph(
    config_path: str = "config/harness.yaml",
    skill_name: str | None = None,
) -> None:
    """Run the Ralph loop — skill-agnostic reflexion harness."""

    harness_cfg: dict[str, Any] = {}
    if Path(config_path).exists():
        with open(config_path) as f:
            harness_cfg = yaml.safe_load(f) or {}

    models_cfg: dict[str, Any] = {}
    if Path("config/models.yaml").exists():
        with open("config/models.yaml") as f:
            models_cfg = yaml.safe_load(f) or {}

    loop_cfg = harness_cfg.get("loop", {})

    # Load skill and its runtime
    skill = None
    runtime: SkillRuntime | None = None
    if skill_name:
        skill = load_skill(skill_name)
        logger.info("Loaded skill: %s", skill.name)
        runtime = _build_skill_runtime(skill, harness_cfg)

    if runtime is None:
        raise RuntimeError("No skill specified — the harness requires a skill to run.")

    # DEF-28 — optional skill pre-flight: skills that opt into the
    # worker_context enrichment path benefit from pre-fetching their
    # per-item description cache once at startup. STIG implements
    # prefetch_xccdf_descriptions to pull the SCAP datastream and
    # build an in-memory lookup. Skills without this hook are
    # untouched.
    if hasattr(runtime, "prefetch_xccdf_descriptions"):
        try:
            n = await runtime.prefetch_xccdf_descriptions()
            logger.info("DEF-28 XCCDF prefetch: %d rule descriptions cached", n)
        except Exception as exc:
            logger.warning("DEF-28 XCCDF prefetch failed: %s", exc)

    # Load skill-declared ordering constraints. Empty list is a valid
    # configuration (most skills won't have any). See ordering.py for
    # the mechanism; DEF-02 for the motivating pattern.
    ordering_constraints: list[OrderingConstraint] = (
        load_constraints_from_manifest(skill.skill_dir) if skill else []
    )
    if ordering_constraints and skill:
        logger.info(
            "Ordering constraints loaded: %d from %s",
            len(ordering_constraints),
            skill.skill_dir.name,
        )
        for c in ordering_constraints:
            logger.info("  - %s (defer via %s)", c.rule_id, c.predicate)

    # Single model config — all roles share Gemma bf16 tp=4
    gemma_cfg = models_cfg.get("gemma", {})

    def _make_llm() -> VllmLlm:
        return VllmLlm(
            model="gemma-4-31B-it",
            base_url=gemma_cfg.get("endpoint", "http://localhost:8050/v1"),
            served_model_name=gemma_cfg.get("model", "/weights/gemma-4-31B-it"),
            max_tokens=gemma_cfg.get("max_tokens", 2048),
        )

    arch_prompt = skill.get_prompt("architect") if skill else ARCHITECT_INSTRUCTION
    work_prompt = skill.get_prompt("worker") if skill else WORKER_INSTRUCTION
    ref_prompt = skill.get_prompt("reflector") if skill else REFLECTOR_INSTRUCTION

    # Skill-agnostic work-item noun for harness-authored prompt framing.
    # The manifest already declares this (UIConfig.work_item — "STIG rule",
    # "CVE", "certificate"…); the harness must not hardcode "STIG rule" into
    # the Worker's user message or every non-STIG skill gets wrong-domain
    # framing injected under its skill-correct system prompt. (F-01)
    work_noun = skill.manifest.ui.work_item if skill else "work item"

    # Wire agents to skill-provided tools via the interfaces
    scan_tool = runtime.get_scan_tool()
    agent_tools = runtime.executor.get_agent_tools()

    # Skills without an Architect scan tool (e.g. network-pentest, where
    # the work-queue overview is sufficient context) return None.
    architect_tools = [scan_tool] if scan_tool is not None else []
    architect = Agent(
        name="architect", model=_make_llm(), instruction=arch_prompt, tools=architect_tools
    )
    worker = Agent(name="worker", model=_make_llm(), instruction=work_prompt, tools=agent_tools)
    reflector = Agent(name="reflector", model=_make_llm(), instruction=ref_prompt, tools=[])

    session_service = InMemorySessionService()
    max_outer = loop_cfg.get("max_iterations", 50)
    max_retries = loop_cfg.get("max_retries_per_rule", 3)
    max_rules = loop_cfg.get("max_rules_per_run", 50)
    max_wall_time_per_rule_s = loop_cfg.get("max_wall_time_per_rule_s", 1200)
    arch_reengage_every_n = loop_cfg.get("architect_reengage_every_n_attempts", 3)
    arch_reengage_on_plateau = loop_cfg.get("architect_reengage_on_plateau", True)
    scanner_gap_threshold = loop_cfg.get("scanner_gap_threshold", 3)
    run_start_wall = time.time()

    try:
        from gemma_forge.observability.otel import init_telemetry

        init_telemetry()
    except Exception:
        pass

    from gemma_forge.harness.memory_store import PostgresMemoryStore
    from gemma_forge.harness.run_logger import RunLogger

    run_log = RunLogger()
    # Per-skill memory schema inside the shared `gemma_forge` Postgres DB
    # (ADR-0016). One Postgres role per skill (forge_<skill>) with the
    # search_path pinned at bootstrap. Schema comes from the manifest's
    # `runtime.schema` field; fall back to the first hyphen-segment of
    # the skill name for older skills that don't declare it
    # (network-pentest is the first skill whose dir name doesn't equal
    # the schema name, so the legacy heuristic produced "network"
    # instead of "pentest" until this lookup landed).
    skill_schema = (skill.manifest.runtime.memory_schema if skill else None) or (
        skill_name or "stig"
    ).split("-")[0].split("/")[0]
    mem_store = PostgresMemoryStore(skill=skill_schema)
    mem_store.initialize()
    mem_run_id = mem_store.start_run(skill_name or "unknown", harness_cfg)
    # V2 Phase F-next: structured-tip writer. Shares the per-skill
    # connection pool with mem_store. Running alongside V1 lessons
    # during the transition — lessons still get saved, new tips also
    # get saved in parallel.
    tip_writer = TipWriter(skill=skill_schema)
    tips_added_count = 0

    def _persist_reflector_tips(
        ref_output: str,
        *,
        rule_id: str,
        category: str,
        source_run_id: str,
        source_rule_id: str,
        outcome_value: float | None,
        outcome_confidence: float | None,
        phase: str,
        environment_tag: str | None = None,
    ) -> int:
        """Parse TIPS_JSON out of Reflector output, persist to stig.tips,
        emit tip_added events. Returns count added. Never raises —
        malformed output is just zero tips.
        """
        nonlocal tips_added_count
        parsed = parse_tips_json(ref_output)
        if not parsed:
            return 0
        added = 0
        for p in parsed:
            tip = Tip(
                text=p["text"],
                tip_type=p["tip_type"],
                mechanism=p.get("mechanism"),
                trigger_conditions=p.get("trigger_conditions"),
                application_context=p.get("application_context") or [category],
                source_attempt_id=None,  # attempts persisted at rule_complete, FK set later
                source_run_id=source_run_id,
                source_rule_id=source_rule_id,
                outcome_at_source_value=outcome_value,
                outcome_at_source_confidence=outcome_confidence,
                environment_tag=environment_tag,
            )
            try:
                tip_id = tip_writer.write(tip)
            except Exception as exc:
                logger.warning(
                    "tip_writer: write failed for %s/%s: %s", rule_id, p["tip_type"], exc
                )
                continue
            added += 1
            tips_added_count += 1
            run_log.log(
                "tip_added",
                "reflector",
                {
                    # Core fields (already wired in the frontend)
                    "tip_id": tip_id,
                    "tip_type": p["tip_type"],
                    "text": p["text"],
                    "mechanism": p.get("mechanism"),  # required on new writes (Run 6+)
                    "rule_id": rule_id,
                    "category": category,
                    "trigger_conditions": p.get("trigger_conditions") or [],
                    "application_context": p.get("application_context") or [category],
                    "phase": phase,  # 'failure_reflection' | 'success_reflection'
                    "tips_total": tips_added_count,
                    # Enriched from Tip columns — let the Memory tab surface
                    # provenance + confidence without a second query.
                    "outcome_at_source_value": outcome_value,
                    "outcome_at_source_confidence": outcome_confidence,
                    "environment_tag": environment_tag,
                    "source_attempt_id": None,  # FK set later by attempt bulk-save
                    "source_run_id": source_run_id,
                },
            )
        if added:
            logger.info("  + %d tip(s) persisted to stig.tips (phase=%s)", added, phase)
        return added

    logger.info("=" * 60)
    logger.info("RALPH LOOP — Skill-agnostic reflexion harness (v5)")
    logger.info("=" * 60)
    logger.info("Model: Gemma 4 31B bf16 full precision, TP=4, all 4 GPUs")
    logger.info(
        "Max outer iterations: %d | Retry ceiling/rule: %d | Time budget/rule: %ds",
        max_outer,
        max_retries,
        max_wall_time_per_rule_s,
    )
    logger.info("Escalation trigger: WALL-CLOCK TIME (not attempt count)")
    logger.info(
        "Scanner-gap early escalation threshold: %d distinct approaches", scanner_gap_threshold
    )
    logger.info("Run log: %s", run_log.log_path)
    logger.info("")

    state = RunState()

    # Emit skill manifest for the UI
    if skill:
        ui = skill.manifest.ui
        run_log.log(
            "skill_manifest",
            "system",
            {
                "skill_name": skill.name,
                "skill_description": skill.description,
                "ui": {
                    "title": ui.title,
                    "work_item": ui.work_item,
                    "work_item_plural": ui.work_item_plural,
                    "id_prefix_strip": ui.id_prefix_strip,
                    "fixed_label": ui.fixed_label,
                    "outcomes": [
                        {"type": o.type, "label": o.label, "color": o.color} for o in ui.outcomes
                    ],
                },
            },
        )

    # -- Checkpoint preflight: verify baseline exists, clear stale progress --
    if not await runtime.checkpoint.exists("baseline"):
        raise RuntimeError(
            "Baseline checkpoint does not exist. The Ralph loop relies on "
            "baseline/progress checkpoints for authoritative revert. Create a "
            "baseline checkpoint before starting a run."
        )
    logger.info("Baseline checkpoint OK")
    await runtime.checkpoint.delete("progress")
    run_log.log(
        "snapshot_preflight",
        "system",
        {
            "baseline_ok": True,
            "progress_cleared": True,
        },
    )

    # -- Initial scan via skill's WorkQueue --
    logger.info("Running initial scan...")
    work_items = await runtime.work_queue.scan()
    graph = TaskGraph()
    graph.add_items(work_items)
    for item in work_items:
        # Propagate ALL WorkItem fields to the top-level dict so
        # harness-level consumers (ordering predicates, parallel
        # conflict detection, dependency resolution) can read them
        # without reaching into `_item`. WorkItem's interface has six
        # fields; the prior implementation copied only three, which
        # caused the deferrable_reboot predicate silently no-op for
        # CVE until we caught it via smoke. Fixing the full interface
        # now instead of re-fixing it one field at a time as each
        # future skill uses a field STIG never touched. dict() /
        # list() copies handle mutable-default safety.
        state.failing_rules.append(
            {
                "rule_id": item.id,
                "title": item.title,
                "category": item.category,
                "metadata": dict(item.metadata),
                "resources": list(item.resources),
                "depends_on": list(item.depends_on),
                "_item": item,
            }
        )
    logger.info("Found %d work items", len(state.failing_rules))
    run_log.log(
        "scan_complete", "system", {"failing_count": len(state.failing_rules)}, include_gpu=True
    )
    # Emit initial graph state for dashboard
    run_log.log("graph_state", "system", graph.snapshot())

    # -- Cross-run retrieval: hydrate from prior runs --------------------------
    prior_run_count = mem_store.get_run_count() - 1  # exclude current run
    if prior_run_count > 0:
        logger.info("Cross-run memory: %d prior runs found", prior_run_count)

        # Load globally banned patterns from prior runs
        prior_bans = mem_store.load_global_bans()
        for ban in prior_bans:
            if ban not in state.semantic.banned_patterns:
                state.semantic.banned_patterns.append(ban)
        if prior_bans:
            logger.info("  Loaded %d banned patterns from prior runs", len(prior_bans))

        # Load top strategic lessons — category-diverse, weight-ranked.
        # First load top global lessons, then ensure each category is represented.
        prior_lessons = mem_store.load_all_lessons(min_weight=0.2, limit=40)
        seen_texts: set = set()
        deduped: list = []
        for pl in prior_lessons:
            # Deduplicate near-identical lessons (same first 80 chars)
            key = pl.lesson[:80].lower()
            if key not in seen_texts:
                seen_texts.add(key)
                deduped.append(pl)
        # Ensure category diversity: at most 3 lessons per category in the global set
        cat_counts: dict = {}
        diverse: list = []
        for pl in deduped:
            cat_counts.setdefault(pl.category, 0)
            if cat_counts[pl.category] < 3:
                diverse.append(pl)
                cat_counts[pl.category] += 1
        # Cap the global set at 30
        for pl in diverse[:30]:
            state.semantic.lessons.append(f"[prior run] {pl.lesson}")
        if diverse:
            logger.info(
                "  Loaded %d strategic lessons (%d raw, %d after dedup, weight >= 0.2)",
                len(diverse[:30]),
                len(prior_lessons),
                len(deduped),
            )

        # Log the category difficulty model for the clutch
        cat_stats = mem_store.get_category_stats()
        if cat_stats:
            logger.info("  Category difficulty model:")
            for cs in cat_stats:
                logger.info(
                    "    %s: %.0f%% success, %.1f avg attempts, %.0fs avg time",
                    cs.category,
                    cs.success_rate * 100,
                    cs.avg_attempts,
                    cs.avg_wall_time_s,
                )

        # Snapshot the global lesson set that will live in state.semantic.lessons
        # for the whole run, so post-hoc analysis can answer
        # "what was the Worker's global cross-run context at time T?" without
        # reconstructing it from lessons_current state-at-time. (Phase E1 of
        # the V2 architecture plan; addresses Diagnostic 1's reconstruction gap.)
        global_lessons_snapshot = [
            {
                "id": pl.id,
                "category": pl.category,
                "score": round(pl.composite_score, 4),
                "weight": round(pl.weight, 3),
                "confidence": round(pl.confidence, 3) if pl.confidence is not None else None,
                "source_run_id": pl.source_run_id,
                "source_item_id": pl.source_item_id,
            }
            for pl in diverse[:30]
        ]
        run_log.log(
            "cross_run_hydration",
            "system",
            {
                "prior_runs": prior_run_count,
                "loaded_bans": len(prior_bans),
                "loaded_lessons": len(prior_lessons),
                "global_lessons_in_prompt": global_lessons_snapshot,
                "category_stats": [
                    {
                        "category": cs.category,
                        "success_rate": round(cs.success_rate, 2),
                        "avg_attempts": round(cs.avg_attempts, 1),
                        "total_items": cs.total_items,
                    }
                    for cs in cat_stats
                ]
                if cat_stats
                else [],
            },
        )
    else:
        logger.info("Cross-run memory: first run — no prior knowledge")
        run_log.log("cross_run_hydration", "system", {"prior_runs": 0})

    # -- V2 tip-retirement catch-up: surface offline eviction activity ---------
    # Eviction (Phase H) runs between runs via tools/evict_tips.py or the
    # dream pass. The retirements land in stig.tips.retired_at but never
    # reach a run's JSONL because they happen outside a run. At each
    # harness startup, query for tips retired since the previous run's
    # end_time and emit tip_retired events so the Memory tab can grey
    # them out without a separate polling path.
    try:
        from gemma_forge.harness.db import get_pool as _gp

        _pool = _gp(f"forge_{skill_schema}")
        with _pool.connection() as _c, _c.cursor() as _cur:
            _cur.execute(
                """
                SELECT t.id, t.retired_reason, t.superseded_by_id,
                       t.source_rule_id, t.tip_type
                  FROM tips t
                 WHERE t.retired_at IS NOT NULL
                   AND t.retired_at > COALESCE(
                         (SELECT MAX(ended_at) FROM runs
                          WHERE id != %s AND ended_at IS NOT NULL),
                         'epoch'::timestamptz
                       )
                 ORDER BY t.retired_at ASC
                """,
                (mem_run_id,),
            )
            _retired_rows = _cur.fetchall()
        for _tid, _reason, _sup, _src, _ttype in _retired_rows:
            run_log.log(
                "tip_retired",
                "system",
                {
                    "tip_id": _tid,
                    "reason": _reason,
                    "superseded_by_id": _sup,
                    "source_rule_id": _src,
                    "tip_type": _ttype,
                },
            )
        if _retired_rows:
            logger.info(
                "Tip retirement catch-up: emitted %d tip_retired events", len(_retired_rows)
            )
    except Exception as _exc:
        logger.warning("tip_retired catch-up failed: %s", _exc)

    # -- Adaptive concurrency (the clutch) ------------------------------------
    from gemma_forge.harness.clutch import Clutch, ClutchConfig

    clutch_cfg = ClutchConfig(
        max_workers=loop_cfg.get("max_parallel_workers", 3),
    )
    clutch = Clutch(config=clutch_cfg, mem_store=mem_store)
    clutch.initialize()
    logger.info("Clutch: %s", clutch.state.reason)
    run_log.log("clutch_initialized", "system", clutch.snapshot())

    # -- Outer loop: pick rules --
    rules_processed = 0
    for outer_iter in range(1, max_outer + 1):
        if rules_processed >= max_rules or not state.failing_rules:
            break

        state.current_iteration = outer_iter

        # Architect picks a rule
        logger.info("\n" + "=" * 60)
        logger.info(
            "OUTER ITERATION %d | fixed:%d escalated:%d remaining:%d",
            outer_iter,
            len(state.remediated),
            len(state.escalated),
            len(state.failing_rules),
        )
        logger.info("=" * 60)

        elapsed_run = time.time() - run_start_wall
        run_log.log(
            "iteration_start",
            "system",
            {
                "iteration": outer_iter,
                "failing": len(state.failing_rules),
                "remediated": len(state.remediated),
                "escalated": len(state.escalated),
                "skipped": len(state.skipped),
                "reverted": len(state.escalated),  # for frontend compat
                # Heartbeat fields: memory + learning trajectory
                "run_elapsed_s": round(elapsed_run, 1),
                "episodic_rules_tracked": len(state.episodic),
                "episodic_total_attempts": sum(len(m.attempts) for m in state.episodic.values()),
                "banned_patterns": len(state.semantic.banned_patterns),
                "preferred_approaches": len(state.semantic.preferred_approaches),
                "lessons_learned": len(state.semantic.lessons),
                "rules_per_hour": round(rules_processed * 3600 / max(elapsed_run, 1), 2),
            },
            include_gpu=True,
        )

        # Apply ordering constraints: compute which rules the Architect
        # may see this iteration. Deferred rules are hidden from the
        # candidate pool until their constraint releases (category
        # nearly-complete, etc.). See ordering.py; DEF-02.
        visible_rules, deferred_rules = filter_deferred(
            state.failing_rules,
            ordering_constraints,
        )
        if deferred_rules:
            run_log.log(
                "rules_deferred",
                "harness",
                {
                    "count": len(deferred_rules),
                    "deferrals": [
                        {
                            "rule_id": rule["rule_id"],
                            "predicate": constraint.predicate,
                            "params": dict(constraint.params),
                            "reason": constraint.reason,
                        }
                        for rule, constraint in deferred_rules
                    ],
                },
            )
        # Fall back to full list if everything ended up deferred — that
        # should never happen with well-formed constraints, but guard
        # against a bad manifest locking the harness out of all rules.
        candidate_pool = visible_rules if visible_rules else state.failing_rules

        arch_body, arch_meta = state.summary_for_architect(
            budget_tokens=3000,
            visible_rules=candidate_pool,
        )
        arch_msg = f"{arch_body}\n\nSelect ONE rule to remediate. Explain your approach."
        run_log.log(
            "prompt_assembled",
            "architect",
            {
                "phase": "rule_selection",
                **arch_meta,
            },
        )
        arch_resp = await _run_agent_turn(architect, session_service, arch_msg, run_log)

        # Check for SKIP. Match against the visible pool (not the full
        # failing list) so a SKIP can't silently retire an
        # ordering-deferred rule the Architect was never shown. Boundary-
        # aware match avoids skipping the wrong rule on a prefix collision.
        if "SKIP:" in arch_resp.upper():
            rule = match_rule_in_response(candidate_pool, arch_resp)
            if rule is not None:
                logger.info(">>> SKIPPED: %s <<<", rule["rule_id"])
                state.skipped.append({**rule, "reason": arch_resp[:150], "iteration": outer_iter})
                state.failing_rules = [
                    r for r in state.failing_rules if r["rule_id"] != rule["rule_id"]
                ]
                graph.mark_skipped(rule["rule_id"])
                run_log.log(
                    "skip", "architect", {"rule_id": rule["rule_id"], "reason": arch_resp[:150]}
                )
            continue

        # Identify selected rule — match against the visible pool only.
        # Boundary-aware, longest-id-first matching (F-03): a rule whose id
        # is a substring of another no longer steals the selection, and the
        # result is independent of candidate_pool ordering. If the Architect
        # hallucinates a deferred/unknown rule_id, fall back to the first
        # visible rule rather than silently running a deferred rule.
        selected = match_rule_in_response(candidate_pool, arch_resp)
        if selected is None:
            selected = candidate_pool[0]

        state.current_rule = selected
        # Every ``selected`` dict is built with a ``category`` key from the
        # WorkItem (scan loop above), so this is always the skill-provided
        # category. The prior ``categorize_rule(...)`` default was a STIG-
        # specific fallback that (a) never fired — the key is always present —
        # yet (b) still executed on every iteration because Python evaluates
        # default arguments eagerly. Use the key directly; the deprecated
        # STIG categorizer no longer runs from the harness. (F-06)
        rule_category = selected.get("category") or "uncategorized"
        work_item: WorkItem = selected.get(
            "_item",
            WorkItem(id=selected["rule_id"], title=selected["title"], category=rule_category),
        )
        episodic = state.get_episodic(selected["rule_id"])
        triage = TriageState()
        graph.mark_active(selected["rule_id"])
        rule_start_wall = time.time()
        approaches_tried: list = []
        logger.info("Selected: %s (%s) [%s]", selected["rule_id"], selected["title"], rule_category)
        run_log.log(
            "rule_selected",
            "architect",
            {
                "rule_id": selected["rule_id"],
                "title": selected["title"],
                "category": rule_category,
                "iteration": outer_iter,
                "time_budget_s": max_wall_time_per_rule_s,
            },
        )

        # -- Inner loop: Ralph-style. Keep grinding until time budget runs out. --
        rule_succeeded = False
        rule_deferred = False
        escalation_reason: str | None = None
        attempt = 0
        # Per-attempt retrieval_ids, so we can backfill tip_retrievals.attempt_id
        # once save_attempt returns the new attempts.id at rule-end. See DEF-27.
        retrievals_by_attempt: dict[int, list[int]] = {}
        # Track the last attempt at which the architect re-engaged, so we
        # trigger re-engagement every N attempts since the last architect touch.
        last_architect_touch = 0  # attempt #0 = initial rule selection
        reengagements_count = 0
        while True:
            attempt += 1

            # --- Escalation checks BEFORE starting a new attempt ---
            rule_elapsed = time.time() - rule_start_wall
            if rule_elapsed >= max_wall_time_per_rule_s:
                escalation_reason = "time_budget"
                logger.warning(
                    "  >>> TIME BUDGET EXHAUSTED (%ds / %ds) after %d attempts <<<",
                    int(rule_elapsed),
                    max_wall_time_per_rule_s,
                    attempt - 1,
                )
                break
            if attempt > max_retries:
                escalation_reason = "retry_ceiling"
                logger.warning(
                    "  >>> RETRY CEILING HIT (%d attempts) — this is a safety cap, not Ralph intent <<<",
                    max_retries,
                )
                break

            logger.info(
                "\n  --- Attempt %d for %s (%ds / %ds used) ---",
                attempt,
                selected["rule_id"],
                int(rule_elapsed),
                max_wall_time_per_rule_s,
            )
            run_log.log(
                "attempt_start",
                "harness",
                {
                    "rule_id": selected["rule_id"],
                    "category": rule_category,
                    "attempt": attempt,
                    "max_attempts": max_retries,  # safety ceiling
                    "time_budget_s": max_wall_time_per_rule_s,
                    "rule_elapsed_s": round(rule_elapsed, 1),
                },
            )

            attempt_phase_timing: dict = {}

            # Worker prompt — assembled under token budget.
            # Full context budget: 16K max_model_len
            #   - System instruction: ~1500 tokens
            #   - Tool schema (apply_fix): ~300 tokens
            #   - Tool call (SSH command): ~200 tokens
            #   - Tool response (SSH output): up to ~1500 tokens
            #   - Model response: up to 2048 tokens
            #   - Safety margin: ~450 tokens
            # That leaves ~10K for the user message. But on high-attempt items,
            # episodic + semantic memory can grow large. We cap at 5500 to ensure
            # the full round-trip never exceeds 16K even with large tool responses.
            # This is the fix for the 8 context overflow errors from the v3 run.
            WORKER_USER_BUDGET = 5500

            work_sections: list[tuple[int, str, str]] = []

            # 0: Rule identity and directive — always kept
            work_sections.append(
                (
                    0,
                    "rule_identity",
                    f"Fix this {work_noun}:\n  Rule: {selected['rule_id']}\n  Title: {selected['title']}",
                )
            )

            # 1: Architect's plan (bounded) — critical context
            work_sections.append((1, "architect_plan", f"Architect's plan:\n{arch_resp[:500]}"))

            # 1.5: DEF-28 — skill-provided work-item context. The STIG
            # skill returns the XCCDF rule description (the authoritative
            # scanner contract — file paths, exact directive form,
            # required strings). Other skills return None and the
            # section is skipped. See journey/38.7 for the discovery.
            try:
                ctx = (
                    runtime.worker_context(work_item)
                    if hasattr(runtime, "worker_context")
                    else None
                )
            except Exception as exc:
                logger.warning("worker_context failed: %s", exc)
                ctx = None
            if ctx and ctx.get("description"):
                desc_text = ctx["description"]
                ctx_lines = [
                    f"AUTHORITATIVE RULE SPECIFICATION ({ctx.get('check_artifact', 'XCCDF datastream')}):",
                    "This is the exact text the scanner evaluates against — match it precisely.",
                    "",
                    desc_text,
                ]
                # DEF-28-deeper: OVAL criteria — the machine-checkable form
                # of what the scanner actually verifies. Often more specific
                # than the description (file paths, AND/OR logic, value bounds).
                # See journey/38.9 for the scanner-gap edge cases this addresses.
                oval = ctx.get("oval_criteria") or ""
                if oval:
                    ctx_lines.extend(
                        [
                            "",
                            "SCANNER CHECK CRITERIA (from OVAL — the exact conditions the scanner verifies):",
                            "Match every leaf condition; an AND requires all branches, an OR requires any branch.",
                            "",
                            oval,
                        ]
                    )
                work_sections.append((1, "work_item_context", "\n".join(ctx_lines)))

            # 2: Current attempt marker — tells the Worker where it is in the loop
            work_sections.append(
                (
                    2,
                    "attempt_marker",
                    f"This is attempt {attempt} for this rule (time used: {int(rule_elapsed)}s of {max_wall_time_per_rule_s}s).",
                )
            )

            # 3: Distilled episodic memory (last 5 attempts, summarized via `lesson`)
            if episodic.attempts:
                work_sections.append((3, "episodic_memory", episodic.summary(max_attempts=5)))

            # 3.5: Cross-run item history — what happened to THIS rule in prior runs
            if attempt == 1:  # only on first attempt to avoid prompt bloat
                prior_attempts = mem_store.query_prior_attempts(selected["rule_id"], limit=5)
                if prior_attempts:
                    pa_lines = [
                        f"CROSS-RUN HISTORY for this rule ({len(prior_attempts)} prior attempts):"
                    ]
                    for pa in prior_attempts:
                        status = "PASSED" if pa.eval_passed else "FAILED"
                        pa_lines.append(f"  [{status}] {pa.approach[:120]}")
                        if pa.lesson:
                            pa_lines.append(f"    Lesson: {pa.lesson[:150]}")
                        if pa.failure_mode:
                            pa_lines.append(f"    Failure: {pa.failure_mode[:100]}")
                    work_sections.append((3, "cross_run_item_history", "\n".join(pa_lines)))

            # 4: Semantic memory (bans, preferred approaches, lessons) — already capped
            sem = state.semantic.summary()
            if sem:
                work_sections.append((4, "semantic_memory", sem))

            # 4.5: Category-specific lessons from prior runs (V1 retrieval)
            cat_lessons = mem_store.load_lessons(rule_category, min_weight=0.2, limit=5)
            if cat_lessons:
                cl_lines = [f"LESSONS FROM PRIOR RUNS for [{rule_category}] rules:"]
                for cl in cat_lessons:
                    cl_lines.append(f"  • {cl.lesson[:150]}")
                work_sections.append((5, "category_lessons", "\n".join(cl_lines)))

            # 5.5: V2 similarity-based tip retrieval (Phase G). Replaces
            # category+confidence ranking with lexical-prefix + category +
            # per-(tip, rule) hit-rate scoring. Runs alongside V1
            # category_lessons during the Run 5 comparison run so both
            # signals coexist in the Worker's prompt; V1 goes away after
            # Run 5 validates V2's aggregate gain.
            retrieved_tips = assemble_tips_for_rule(
                selected["rule_id"],
                rule_category,
                skill=skill_schema,
                k=5,
                exclude_run_id=mem_run_id,  # damp (not exclude) same-run tips
            )
            retrieval_ids: list[int] = []
            if retrieved_tips:
                rt_lines = [
                    f"SIMILAR-RULE TIPS (V2 structured retrieval, {len(retrieved_tips)} tips):"
                ]
                for rt in retrieved_tips:
                    src_short = (rt.source_rule_id or "").split("content_rule_")[-1]
                    rt_lines.append(
                        f"  [{rt.tip_type}] (sim={rt.similarity_score:.2f}, "
                        f"from {src_short[:48]}) {rt.text[:150]}"
                    )
                work_sections.append((6, "similar_rule_tips", "\n".join(rt_lines)))
                # Log each retrieval to stig.tip_retrievals — outcomes get
                # filled in after runtime.evaluator.evaluate below.
                try:
                    retrieval_ids = log_retrievals(
                        retrieved_tips,
                        run_id=mem_run_id,
                        rule_id=selected["rule_id"],
                        skill=skill_schema,
                    )
                    # Remember which retrievals this attempt used, so we
                    # can backfill attempt_id after save_attempt runs at
                    # rule-end. See DEF-27 / update_retrieval_attempt_ids.
                    if retrieval_ids:
                        retrievals_by_attempt[attempt] = retrieval_ids
                except Exception as exc:
                    logger.warning("log_retrievals failed: %s", exc)

            # 7: Final directive
            work_sections.append(
                (
                    7,
                    "directive",
                    "Call apply_fix EXACTLY ONCE now, then return a brief text summary.",
                )
            )

            # Snapshot the per-rule cat_lessons in rank order so post-hoc
            # analysis can answer "what was the Worker's prompt for this
            # rule on this attempt?" without state-at-time reconstruction.
            # (Phase E1; closes the auditability gap Diagnostic 1 hit.)
            cat_lessons_snapshot = [
                {
                    "id": cl.id,
                    "rank": i + 1,
                    "score": round(cl.composite_score, 4),
                    "weight": round(cl.weight, 3),
                    "confidence": round(cl.confidence, 3) if cl.confidence is not None else None,
                    "source_run_id": cl.source_run_id,
                    "source_item_id": cl.source_item_id,
                }
                for i, cl in enumerate(cat_lessons)
            ]

            # V2 retrieval snapshot — mirrors the V1 cat_lessons_snapshot shape
            # so post-hoc analysis can diff the two side-by-side per attempt.
            v2_tips_snapshot = [
                {
                    "tip_id": rt.tip_id,
                    "rank": rt.rank,
                    "similarity_score": rt.similarity_score,
                    "tip_type": rt.tip_type,
                    "source_rule_id": rt.source_rule_id,
                    "source_run_id": rt.source_run_id,
                }
                for rt in retrieved_tips
            ]

            work_context, work_meta = assemble_prompt(
                work_sections, budget_tokens=WORKER_USER_BUDGET
            )
            run_log.log(
                "prompt_assembled",
                "worker",
                {
                    "phase": "apply_fix",
                    "rule_id": selected["rule_id"],
                    "attempt": attempt,
                    "category_lessons_loaded": cat_lessons_snapshot,
                    "v2_tips_loaded": v2_tips_snapshot,
                    **work_meta,
                },
            )

            t0 = time.time()
            work_resp = await _run_agent_turn(worker, session_service, work_context, run_log)
            attempt_phase_timing["worker_llm_s"] = round(time.time() - t0, 2)

            # HARNESS: deterministic evaluation via skill's Evaluator interface
            logger.info("  EVALUATING (deterministic)...")
            t0 = time.time()
            try:
                eval_result_obj: EvalResult = await runtime.evaluator.evaluate(work_item)
            except Exception as exc:
                logger.exception("  EVAL tool error: %s", exc)
                run_log.log(
                    "tool_error",
                    "harness",
                    {
                        "rule_id": selected["rule_id"],
                        "phase": "evaluate",
                        "error": str(exc)[:400],
                        "attempt": attempt,
                    },
                )
                eval_result_obj = EvalResult(
                    passed=False,
                    failure_mode=FailureMode.HEALTH_FAILURE,
                    summary=f"eval tool error: {exc}",
                )
            attempt_phase_timing["eval_s"] = round(time.time() - t0, 2)

            # Convert EvalResult to dict for logging compatibility
            eval_result = {
                "passed": eval_result_obj.passed,
                "failure_mode": eval_result_obj.failure_mode.value,
                "summary": eval_result_obj.summary,
                **eval_result_obj.signals,
            }
            # Skill-agnostic graded outcome signal (Phase E of V2 plan,
            # extended for DEF-26 to pass attempt_number — see journey/38.5
            # for the cryptography case that motivated graded scoring).
            # value × confidence is the per-retrieval utility contribution
            # the memory system uses for hit-tracking and eviction.
            outcome_signal = runtime.evaluator.signal_for(eval_result_obj, attempt_number=attempt)
            eval_result["outcome_signal"] = {
                "value": round(outcome_signal.value, 4),
                "confidence": round(outcome_signal.confidence, 4),
                "utility_contribution": round(outcome_signal.utility_contribution, 4),
                "signal_type": runtime.evaluator.metadata.signal_type,
            }
            logger.info(
                "  EVAL: %s (mode=%s)", eval_result_obj.summary, eval_result_obj.failure_mode.value
            )
            run_log.log("evaluation", "harness", eval_result)

            # V2 Phase G3: close the loop on tip_retrievals. For each tip
            # that landed in THIS attempt's prompt, record the outcome
            # signal — feeds per-(tip, rule) hit-rate computation in
            # retrieval.py and eviction policy in Phase H.
            if retrieval_ids:
                try:
                    update_retrieval_outcomes(
                        retrieval_ids,
                        outcome_value=outcome_signal.value,
                        outcome_confidence=outcome_signal.confidence,
                        skill=skill_schema,
                    )
                except Exception as exc:
                    logger.warning("update_retrieval_outcomes failed: %s", exc)

            # --- Evaluation triage ---
            if eval_result_obj.failure_mode == FailureMode.EVALUATOR_GAP:
                triage.record_gap(work_resp[:80])
                if triage.is_scanner_gap(threshold=scanner_gap_threshold):
                    logger.warning(
                        "  >>> SCANNER-GAP DETECTED: %d distinct approaches failed evaluator with healthy target <<<",
                        len(triage.distinct_approaches_in_gap),
                    )
                    run_log.log(
                        "scanner_gap_detected",
                        "harness",
                        {
                            "rule_id": selected["rule_id"],
                            "gap_count": triage.evaluator_gap_count,
                            "distinct_approaches": len(triage.distinct_approaches_in_gap),
                            "threshold": scanner_gap_threshold,
                        },
                    )

            # Deferred verification — skill declared this failure mode as
            # deferrable. The fix was applied (don't revert), but can't be
            # verified until an external event (reboot, restart, etc.).
            # Mark as pending, remove from failing pool, move to next rule.
            # Post-loop phase resolves + re-evaluates. Skill-agnostic:
            # the harness doesn't know what "needs_reboot" means — just
            # that the skill said "defer this, I'll handle it later."
            _deferrable = runtime.evaluator.metadata.deferrable_failure_modes
            if not eval_result_obj.passed and eval_result_obj.failure_mode.value in _deferrable:
                logger.info(
                    "  >>> DEFERRED VERIFICATION: %s (reason=%s) <<<",
                    selected["rule_id"],
                    eval_result_obj.failure_mode.value,
                )
                state.pending_verification.append(
                    {
                        "rule_id": selected["rule_id"],
                        "title": selected["title"],
                        "category": rule_category,
                        "attempt": attempt,
                        "iteration": outer_iter,
                        "deferred_reason": eval_result_obj.failure_mode.value,
                        "eval_summary": eval_result_obj.summary[:300],
                        # Preserve the apply-phase wall time so the post-loop
                        # promotion (deferred → completed/escalated) doesn't
                        # overwrite work_items.wall_time_s with 0. See H-02/F-14.
                        "wall_time_s": round(time.time() - rule_start_wall, 1),
                        "_item": work_item,
                    }
                )
                state.failing_rules = [
                    r for r in state.failing_rules if r["rule_id"] != selected["rule_id"]
                ]
                rules_processed += 1
                graph.mark_completed(
                    selected["rule_id"], attempts=attempt, wall_time_s=time.time() - rule_start_wall
                )
                run_log.log(
                    "deferred_verification",
                    "harness",
                    {
                        "rule_id": selected["rule_id"],
                        "reason": eval_result_obj.failure_mode.value,
                        "attempt": attempt,
                        "wall_time_s": round(time.time() - rule_start_wall, 1),
                        "eval_summary": eval_result_obj.summary[:300],
                    },
                )
                # Save progress — the package IS upgraded on disk even
                # though verification is deferred. Don't revert it.
                with contextlib.suppress(Exception):
                    await runtime.checkpoint.save("progress")
                # Persist work_items row so the end-of-rule save_attempt
                # batch satisfies its FK constraint. Without this, deferred
                # items hit "attempts_run_id_item_id_fkey" violations
                # because the success and escalation branches normally do
                # this write themselves. See journey/38.10 for the Run 11
                # crash that surfaced this gap in DEF-29's flow.
                mem_store.save_item_outcome(
                    mem_run_id,
                    selected["rule_id"],
                    selected["title"],
                    rule_category,
                    "deferred",
                    attempt,
                    round(time.time() - rule_start_wall, 1),
                )
                # Flag this rule as deferred so the post-inner-loop
                # escalation block doesn't fire. Post-loop phase owns
                # its verdict via DeferredItemOutcome.
                rule_deferred = True
                break  # move to next rule — don't reflect, don't reengage

            if eval_result_obj.passed:
                # SUCCESS
                logger.info("  >>> RULE REMEDIATED: %s <<<", selected["rule_id"])
                approaches_tried.append(work_resp[:200])
                # Record the winning attempt in episodic memory so it is
                # persisted alongside the failures (H-03/F-04). Before this,
                # episodic.attempts held ONLY failure entries, so the winning
                # approach never reached the attempts table: a rule solved in
                # run N showed the Worker only its failure trail in run N+1,
                # and the "[PASSED]" cross-run-history branch never executed.
                # eval_passed=True flags it so the persistence loop writes it
                # as a passed row (and its retrievals get backfilled).
                # Appending before the V1 success-lesson block below also
                # means that block now saves the *success* lesson rather than
                # the last failure's (incidentally correct; see F-09).
                episodic.attempts.append(
                    {
                        "approach": work_resp[:200],
                        "result": eval_result["summary"],
                        "reflection": "",
                        "lesson": f"succeeded with: {work_resp[:120]}",
                        "eval_passed": True,
                    }
                )
                state.remediated.append(
                    {
                        "rule_id": selected["rule_id"],
                        "title": selected["title"],
                        "approach": work_resp[:100],
                        "attempt": attempt,
                        "iteration": outer_iter,
                        "category": rule_category,
                    }
                )
                state.failing_rules = [
                    r for r in state.failing_rules if r["rule_id"] != selected["rule_id"]
                ]
                rule_succeeded = True
                rules_processed += 1
                graph.mark_completed(
                    selected["rule_id"], attempts=attempt, wall_time_s=time.time() - rule_start_wall
                )

                # Advance the progress checkpoint so future failures revert to a state
                # that includes this fix. Non-fatal if it fails — we log and continue.
                t0 = time.time()
                try:
                    snap_ok, snap_detail = await runtime.checkpoint.save("progress")
                except Exception as exc:
                    snap_ok, snap_detail = False, f"checkpoint save exception: {exc}"
                snap_save_s = round(time.time() - t0, 2)
                if snap_ok:
                    logger.info("  Progress checkpoint advanced (%.1fs)", snap_save_s)
                else:
                    logger.warning("  Progress checkpoint save FAILED: %s", snap_detail[:200])
                    run_log.log(
                        "tool_error",
                        "harness",
                        {
                            "rule_id": selected["rule_id"],
                            "phase": "checkpoint_save",
                            "error": snap_detail[:400],
                            "attempt": attempt,
                        },
                    )

                run_log.log(
                    "remediated",
                    "harness",
                    {
                        "rule_id": selected["rule_id"],
                        "category": rule_category,
                        "attempt": attempt,
                        "wall_time_s": round(time.time() - rule_start_wall, 1),
                        "phase_timing": attempt_phase_timing,
                        "snapshot_saved": snap_ok,
                        "snapshot_save_s": snap_save_s,
                    },
                )

                # Persist to cross-run memory
                mem_store.save_item_outcome(
                    mem_run_id,
                    selected["rule_id"],
                    selected["title"],
                    rule_category,
                    "completed",
                    attempt,
                    round(time.time() - rule_start_wall, 1),
                )
                # Save the successful approach as a lesson
                if episodic.attempts:
                    last = episodic.attempts[-1]
                    lesson_text = last.get("lesson", "") or f"succeeded with: {work_resp[:100]}"
                    if lesson_text:
                        mem_store.save_lesson(
                            rule_category, lesson_text, mem_run_id, selected["rule_id"]
                        )

                # Reinforce cross-run lessons: boost lessons from this category
                # that the agent had available when it succeeded.
                for sl in mem_store.load_lessons(rule_category, min_weight=0.0, limit=50):
                    mem_store.update_lesson_weight(sl.id, success=True)

                # V2 Phase F-next: success-mode Reflector. V1 only captured
                # lessons on failure — 3 of 4 dac_modification wins in Run 3
                # saved zero lessons because the Reflector never ran. Fire
                # a short Reflector call on first-try successes to harvest
                # the "what worked" strategy tip that V1 threw away. See
                # docs/drafts/v2-architecture-plan.md §11 refinement 4.
                if attempt == 1:
                    succ_sections: list[tuple[int, str, str]] = []
                    succ_sections.append(
                        (
                            0,
                            "rule_identity",
                            f"Rule: {selected['rule_id']} ({selected['title']})\n"
                            f"Category: {rule_category}\n"
                            f"Outcome: PASSED on first attempt.",
                        )
                    )
                    succ_sections.append(
                        (
                            1,
                            "worker_approach",
                            f"Worker's approach (which worked):\n{work_resp[:800]}",
                        )
                    )
                    succ_sections.append(
                        (
                            2,
                            "instructions",
                            "This attempt succeeded cleanly on the first try. Your job is NOT to "
                            "re-analyze or critique — the approach worked. Your job is to extract "
                            "the actionable knowledge future runs should remember.\n\n"
                            "Do not emit BANNED/PREFERRED/LESSON/DISTILLED — those are failure-mode "
                            "fields. Emit only the TIPS_JSON block, with one or two STRATEGY tips "
                            "capturing what made this approach work. If the approach was obvious or "
                            "rule-specific enough that no reusable knowledge is available, emit "
                            'TIPS_JSON: {"tips_to_save": []} — an empty list is honest.\n\n'
                            + TIPS_JSON_INSTRUCTIONS,
                        )
                    )

                    succ_msg, succ_meta = assemble_prompt(succ_sections, budget_tokens=2000)
                    run_log.log(
                        "prompt_assembled",
                        "reflector",
                        {
                            "phase": "success_reflection",
                            "rule_id": selected["rule_id"],
                            "attempt": attempt,
                            **succ_meta,
                        },
                    )
                    logger.info(
                        "  REFLECTOR success-mode: harvesting strategy tip(s) from first-try success..."
                    )
                    t0 = time.time()
                    try:
                        succ_resp = await _run_agent_turn(
                            reflector, session_service, succ_msg, run_log
                        )
                    except Exception as exc:
                        logger.warning("  Success-mode Reflector failed: %s", exc)
                        succ_resp = ""
                    attempt_phase_timing["success_reflector_s"] = round(time.time() - t0, 2)

                    _persist_reflector_tips(
                        succ_resp,
                        rule_id=selected["rule_id"],
                        category=rule_category,
                        source_run_id=mem_run_id,
                        source_rule_id=selected["rule_id"],
                        outcome_value=outcome_signal.value,
                        outcome_confidence=outcome_signal.confidence,
                        phase="success_reflection",
                    )

                break

            # FAIL — diagnose, then checkpoint-restore.
            #
            # Capture forensics (for learning), then restore to the last-known-good
            # checkpoint. The checkpoint mechanism is authoritative — it cannot be
            # defeated by a target-level state change.
            logger.warning(
                "  >>> EVAL FAILED (mode=%s) — gathering diagnostics before revert <<<",
                eval_result_obj.failure_mode.value,
            )

            # Step 1: Gather environment forensics before we touch anything.
            t0 = time.time()
            try:
                diagnostics = await runtime.gather_diagnostics()
            except Exception as exc:
                logger.warning("  Diagnostic gather failed: %s", exc)
                diagnostics = {
                    "_error": str(exc)[:300],
                    "sudo_ok": False,
                    "services_ok": False,
                    "mission_healthy": False,
                }
            attempt_phase_timing["diagnostics_s"] = round(time.time() - t0, 2)
            logger.info(
                "  Diagnostics: sudo_ok=%s services_ok=%s mission_healthy=%s",
                diagnostics.get("sudo_ok"),
                diagnostics.get("services_ok"),
                diagnostics.get("mission_healthy"),
            )
            run_log.log(
                "post_mortem",
                "harness",
                {
                    "rule_id": selected["rule_id"],
                    "category": rule_category,
                    "attempt": attempt,
                    "failure_mode": eval_result_obj.failure_mode.value,
                    "eval_summary": eval_result.get("summary", ""),
                    "sudo_ok": diagnostics.get("sudo_ok", False),
                    "services_ok": diagnostics.get("services_ok", False),
                    "mission_healthy": diagnostics.get("mission_healthy", False),
                    "sudo_probe": diagnostics.get("sudo_probe", "")[:400],
                    "service_status": diagnostics.get("service_status", "")[:400],
                    "mission_healthcheck": diagnostics.get("mission_healthcheck", "")[:500],
                    "recent_auth_failures": diagnostics.get("recent_auth_failures", "")[:500],
                    "sudoers_state": diagnostics.get("sudoers_state", "")[:300],
                    "pam_state": diagnostics.get("pam_state", "")[:300],
                    "fs_state": diagnostics.get("fs_state", "")[:300],
                    "recent_journal_errors": diagnostics.get("recent_journal_errors", "")[:500],
                },
            )

            # Step 2: Checkpoint-restore to the last known-good state.
            t0 = time.time()
            try:
                ok, restore_detail = await runtime.checkpoint.restore("progress")
            except Exception as exc:
                logger.exception("  Checkpoint restore error: %s", exc)
                run_log.log(
                    "tool_error",
                    "harness",
                    {
                        "rule_id": selected["rule_id"],
                        "phase": "checkpoint_restore",
                        "error": str(exc)[:400],
                        "attempt": attempt,
                    },
                )
                ok, restore_detail = False, f"checkpoint exception: {exc}"
            attempt_phase_timing["checkpoint_restore_s"] = round(time.time() - t0, 2)
            if ok:
                logger.info("  Checkpoint restore OK (%s)", restore_detail[:120])
            else:
                logger.error("  Checkpoint restore FAILED: %s", restore_detail[:200])
                run_log.log(
                    "tool_error",
                    "harness",
                    {
                        "rule_id": selected["rule_id"],
                        "phase": "checkpoint_restore",
                        "error": restore_detail[:400],
                        "attempt": attempt,
                    },
                )

            # Step 3: Verify the target is actually reachable post-restore.
            post_restore_ok, post_sudo_detail = await runtime.check_sudo_healthy()
            if not post_restore_ok:
                logger.error("  Post-restore sudo probe FAILED: %s", post_sudo_detail)
                run_log.log(
                    "environment_unrecoverable",
                    "harness",
                    {
                        "rule_id": selected["rule_id"],
                        "attempt": attempt,
                        "detail": post_sudo_detail[:400],
                        "restore_detail": restore_detail[:400],
                    },
                )

            approaches_tried.append(work_resp[:200])
            run_log.log(
                "revert",
                "harness",
                {
                    "rule_id": selected["rule_id"],
                    "category": rule_category,
                    "reason": eval_result["summary"],
                    "failure_mode": eval_result_obj.failure_mode.value,
                    "method": "checkpoint_restore",
                    "restore_ok": ok,
                    "restore_detail": restore_detail[:200],
                    "post_restore_healthy": post_restore_ok,
                    "scanner_gap": triage.is_scanner_gap(threshold=scanner_gap_threshold),
                    "evaluator_gap_count": triage.evaluator_gap_count,
                    "attempt": attempt,
                    "phase_timing": attempt_phase_timing,
                },
                include_gpu=True,
            )

            # REFLECTOR analyzes — always, if there's still time for at least one more attempt
            time_left = max_wall_time_per_rule_s - (time.time() - rule_start_wall)
            if time_left > 60:  # need at least ~1 min for a next attempt to be worthwhile
                # Assemble the reflector prompt under a budget.
                REFLECTOR_USER_BUDGET = 4500

                ref_sections: list[tuple[int, str, str]] = []
                ref_sections.append(
                    (
                        0,
                        "rule_identity",
                        f"Rule: {selected['rule_id']} ({selected['title']})\n"
                        f"Attempt {attempt} FAILED. The loop will keep grinding until the time budget runs out ({int(time_left)}s remaining).",
                    )
                )
                ref_sections.append(
                    (1, "worker_approach", f"Worker's approach:\n{work_resp[:500]}")
                )
                ref_sections.append(
                    (
                        2,
                        "eval_result",
                        f"Evaluation result:\n{json.dumps(eval_result, indent=2)[:500]}",
                    )
                )
                # Only the reflector gets the full episodic summary (capped later by budget)
                if episodic.attempts:
                    ref_sections.append((3, "episodic_full", episodic.full_summary()))
                ref_sections.append(
                    (
                        4,
                        "instructions",
                        "Analyze: WHY did this approach fail? What should the Worker try FUNDAMENTALLY "
                        "DIFFERENTLY on the next attempt? After multiple failures, consider radically "
                        "different strategies — not just tweaks to the same approach.\n\n"
                        "Output structured guidance — include ALL four fields:\n"
                        "BANNED: <regex pattern to reject in future scripts>\n"
                        "PREFERRED: <alternative approach to try>\n"
                        "LESSON: <one-sentence strategic insight>\n"
                        "DISTILLED: <one-sentence summary of this attempt and what was learned, <200 chars, for compact memory>\n\n"
                        + TIPS_JSON_INSTRUCTIONS,
                    )
                )

                ref_msg, ref_meta = assemble_prompt(
                    ref_sections, budget_tokens=REFLECTOR_USER_BUDGET
                )
                run_log.log(
                    "prompt_assembled",
                    "reflector",
                    {
                        "phase": "reflection",
                        "rule_id": selected["rule_id"],
                        "attempt": attempt,
                        **ref_meta,
                    },
                )

                logger.info(
                    "  REFLECTOR analyzing attempt %d failure (%ds left)...",
                    attempt,
                    int(time_left),
                )
                t0 = time.time()
                ref_resp = await _run_agent_turn(reflector, session_service, ref_msg, run_log)
                attempt_phase_timing["reflector_llm_s"] = round(time.time() - t0, 2)

                # Parse structured reflection — look for BANNED / PREFERRED / LESSON / DISTILLED
                reflection_text = ref_resp[:500]
                distilled_lesson = ""
                new_bans_this_reflection: list = []
                for line in ref_resp.split("\n"):
                    line = line.strip()
                    if line.upper().startswith("BANNED:"):
                        ban = line[7:].strip()
                        if ban and len(ban) > 3:
                            state.semantic.banned_patterns.append(ban)
                            new_bans_this_reflection.append(ban)
                            logger.info("  + Banned: %s", ban)
                            run_log.log(
                                "ban_added",
                                "reflector",
                                {
                                    "rule_id": selected["rule_id"],
                                    "pattern": ban[:200],
                                    "attempt": attempt,
                                    "banned_patterns_total": len(state.semantic.banned_patterns),
                                    # Frontend treats bans as warning-type tips;
                                    # surface the evaluator's confidence in the
                                    # failure that triggered this ban so the UI
                                    # can scale visual weight.
                                    "outcome_at_source_confidence": outcome_signal.confidence,
                                },
                            )
                    elif line.upper().startswith("PREFERRED:"):
                        pref = line[10:].strip()
                        if pref:
                            state.semantic.preferred_approaches.append(pref)
                            logger.info("  + Preferred: %s", pref)
                    elif line.upper().startswith("LESSON:"):
                        lesson = line[7:].strip()
                        if lesson:
                            state.semantic.lessons.append(lesson)
                            logger.info("  + Lesson: %s", lesson)
                    elif line.upper().startswith("DISTILLED:"):
                        distilled_lesson = line[10:].strip()

                # Fallback: if the Reflector didn't produce a DISTILLED line, synthesize
                # a compact one from the reflection text so episodic memory stays small.
                if not distilled_lesson:
                    distilled_lesson = reflection_first_sentence(reflection_text)[:200]

                episodic.attempts.append(
                    {
                        "approach": work_resp[:200],
                        "result": eval_result["summary"],
                        "reflection": reflection_text,
                        "lesson": distilled_lesson,
                    }
                )

                # Plateau detection — is the reflector giving the same answer repeatedly?
                prior_reflections = [a.get("reflection", "") for a in episodic.attempts]
                plateau = detect_plateau(prior_reflections, window=3)

                run_log.log(
                    "reflection",
                    "reflector",
                    {
                        "rule_id": selected["rule_id"],
                        "text": reflection_text,
                        "attempt": attempt,
                        "banned_count": len(state.semantic.banned_patterns),
                        "new_bans_this_reflection": len(new_bans_this_reflection),
                        "plateaued": plateau,
                        "phase_timing": attempt_phase_timing,
                    },
                )

                # V2 Phase F-next: parse structured tips out of the Reflector
                # response and persist to stig.tips. Silent on malformed
                # output — the free-text path above already ran.
                _persist_reflector_tips(
                    ref_resp,
                    rule_id=selected["rule_id"],
                    category=rule_category,
                    source_run_id=mem_run_id,
                    source_rule_id=selected["rule_id"],
                    outcome_value=outcome_signal.value,
                    outcome_confidence=outcome_signal.confidence,
                    phase="failure_reflection",
                )

                # --- ARCHITECT RE-ENGAGEMENT ---
                # After N failed attempts, or when the Reflector plateaus, re-invoke the
                # architect to decide CONTINUE / PIVOT / ESCALATE. This is the fix for
                # the overnight-run issue where the Reflector said "stop trying" 20 times
                # and the loop kept grinding because no one had authority to act on it.
                # See docs/whitepaper/improvements/01-architect-reengagement.md
                attempts_since_touch = attempt - last_architect_touch
                scanner_gap_flag = triage.is_scanner_gap(threshold=scanner_gap_threshold)
                should_reengage = (
                    attempts_since_touch >= arch_reengage_every_n
                    or (arch_reengage_on_plateau and plateau)
                    or scanner_gap_flag
                ) and (max_wall_time_per_rule_s - (time.time() - rule_start_wall)) > 120

                if should_reengage:
                    reengagements_count += 1
                    if scanner_gap_flag:
                        trigger = "scanner_gap"
                    elif plateau and attempts_since_touch < arch_reengage_every_n:
                        trigger = "plateau"
                    else:
                        trigger = "attempt_threshold"
                    logger.info(
                        "  \u26a1 ARCHITECT RE-ENGAGEMENT #%d (trigger=%s, attempts since touch=%d, plateau=%s)",
                        reengagements_count,
                        trigger,
                        attempts_since_touch,
                        plateau,
                    )

                    # Build re-engagement prompt — architect sees the full rule journey
                    reeng_sections: list[tuple[int, str, str]] = []
                    scanner_gap_note = ""
                    if scanner_gap_flag:
                        scanner_gap_note = (
                            f"\n⚠ SCANNER GAP DETECTED: {triage.evaluator_gap_count} attempts passed "
                            f"health checks but failed the evaluator with {len(triage.distinct_approaches_in_gap)} "
                            f"distinct approaches. This suggests a knowledge gap — the model may not know what "
                            f"the evaluator expects. Consider ESCALATE."
                        )
                    reeng_sections.append(
                        (
                            0,
                            "header",
                            "=== ARCHITECT RE-ENGAGEMENT ===\n"
                            f"Rule: {selected['rule_id']} ({selected['title']})\n"
                            f"Category: {rule_category}\n"
                            f"Attempts so far: {attempt}\n"
                            f"Reflector plateau: {plateau}\n"
                            f"Re-engagement trigger: {trigger}\n"
                            f"Wall time used on this rule: {int(time.time() - rule_start_wall)}s of {max_wall_time_per_rule_s}s"
                            f"{scanner_gap_note}",
                        )
                    )
                    reeng_sections.append((1, "episodic_full", episodic.full_summary()))
                    # Show the reflector's latest guidance verbatim so the architect
                    # can't miss a clear "stop trying" signal.
                    reeng_sections.append(
                        (2, "latest_reflection", f"LATEST REFLECTION:\n{reflection_text}")
                    )
                    reeng_sections.append(
                        (
                            3,
                            "directive",
                            "Decide CONTINUE / PIVOT / ESCALATE for this rule. Output format:\n"
                            "VERDICT: <CONTINUE|PIVOT|ESCALATE>\n"
                            "REASONING: <one paragraph>\n"
                            "NEW_PLAN: <if CONTINUE or PIVOT, a clear plan for the Worker. If ESCALATE, omit.>",
                        )
                    )

                    reeng_msg, reeng_meta = assemble_prompt(reeng_sections, budget_tokens=5000)
                    run_log.log(
                        "prompt_assembled",
                        "architect",
                        {
                            "phase": "reengagement",
                            "rule_id": selected["rule_id"],
                            "attempt": attempt,
                            "trigger": trigger,
                            **reeng_meta,
                        },
                    )

                    t0 = time.time()
                    reeng_resp = await _run_agent_turn(
                        architect, session_service, reeng_msg, run_log
                    )
                    attempt_phase_timing["architect_reengage_llm_s"] = round(time.time() - t0, 2)
                    last_architect_touch = attempt

                    # Parse verdict via the extracted parser (testable in isolation)
                    parsed = parse_architect_verdict(reeng_resp)
                    verdict = parsed["verdict"]
                    new_plan = parsed["new_plan"]

                    run_log.log(
                        "architect_reengaged",
                        "architect",
                        {
                            "rule_id": selected["rule_id"],
                            "attempt": attempt,
                            "trigger": trigger,
                            "plateau": plateau,
                            "verdict": verdict,
                            "parsed_cleanly": parsed["parsed_cleanly"],
                            "reengagement_count": reengagements_count,
                            "full_response": reeng_resp[:1000],
                        },
                    )

                    logger.info("  \u26a1 ARCHITECT VERDICT: %s", verdict)

                    if verdict == "ESCALATE":
                        # Preemptive escalation — architect decided this rule is not solvable
                        escalation_reason = "architect_preemptive"
                        logger.warning(
                            "  >>> ARCHITECT ESCALATED %s preemptively (attempts=%d, wall_time=%ds) <<<",
                            selected["rule_id"],
                            attempt,
                            int(time.time() - rule_start_wall),
                        )
                        break  # exit inner retry loop
                    else:
                        # CONTINUE or PIVOT — update arch_resp with the architect's new plan
                        # so the Worker's next turn sees the refreshed direction. If the
                        # architect didn't include NEW_PLAN, use the full reeng response.
                        arch_resp = new_plan or reeng_resp
                        logger.info(
                            "  \u26a1 Architect updated plan for next attempt (verdict=%s)", verdict
                        )
            else:
                logger.info(
                    "  Time budget too low for another attempt (%ds left) — skipping reflection.",
                    int(time_left),
                )
                # Still record this failed attempt so it is persisted (H-03/
                # F-04). The episodic append lived only inside the reflection
                # block above, so the FINAL failed attempt of a time-budget-
                # escalated rule was silently dropped — losing the very
                # attempt that exhausted the budget. No reflection here (no
                # time), just the approach + result.
                episodic.attempts.append(
                    {
                        "approach": work_resp[:200],
                        "result": eval_result["summary"],
                        "reflection": "",
                        "lesson": "",
                        "eval_passed": False,
                    }
                )

        # --- Rule complete (success or escalation) ---
        rule_wall_time = time.time() - rule_start_wall

        if not rule_succeeded and not rule_deferred:
            # ESCALATED — time budget or retry ceiling exhausted
            reason = escalation_reason or "unknown"
            logger.warning(
                "  >>> ESCALATED: %s (reason=%s, attempts=%d, wall_time=%ds) <<<",
                selected["rule_id"],
                reason,
                attempt - 1,
                int(rule_wall_time),
            )
            state.escalated.append(
                {
                    "rule_id": selected["rule_id"],
                    "title": selected["title"],
                    "attempts": attempt - 1,
                    "iteration": outer_iter,
                    "category": rule_category,
                    "reason": reason,
                }
            )
            state.failing_rules = [
                r for r in state.failing_rules if r["rule_id"] != selected["rule_id"]
            ]
            rules_processed += 1
            graph.mark_escalated(
                selected["rule_id"], reason=reason, attempts=attempt - 1, wall_time_s=rule_wall_time
            )
            run_log.log(
                "escalated",
                "harness",
                {
                    "rule_id": selected["rule_id"],
                    "category": rule_category,
                    "attempts": attempt - 1,
                    "wall_time_s": round(rule_wall_time, 1),
                    "reason": reason,
                },
            )

            # Persist to cross-run memory
            mem_store.save_item_outcome(
                mem_run_id,
                selected["rule_id"],
                selected["title"],
                rule_category,
                "escalated",
                attempt - 1,
                round(rule_wall_time, 1),
            )

            # Reinforce cross-run lessons: decay lessons from this category
            # that were available but didn't prevent escalation.
            for sl in mem_store.load_lessons(rule_category, min_weight=0.0, limit=50):
                mem_store.update_lesson_weight(sl.id, success=False)

        # Persist attempt traces to cross-run memory (all attempts, success or failure)
        for i, att in enumerate(episodic.attempts):
            attempt_num = i + 1
            new_attempt_id = mem_store.save_attempt(
                mem_run_id,
                selected["rule_id"],
                attempt_num,
                att.get("approach", "")[:500],
                # Persist the real per-attempt outcome (H-03/F-04). Only the
                # success branch appends an entry with eval_passed=True; every
                # failure (and every deferred item's intermediate attempts,
                # which are genuinely pre-resolution) defaults to False.
                att.get("eval_passed", False),
                att.get("result", ""),
                att.get("reflection", "")[:500],
                att.get("lesson", "")[:200],
                "",  # banned patterns are in semantic memory, not per-attempt
                0.0,
            )
            # Backfill tip_retrievals.attempt_id now that the attempts
            # row exists. log_retrievals runs at prompt-assembly time
            # (before the row exists); this closes the FK loop so
            # downstream analytics (and the dream pass's tip-follow
            # scoring) can join cleanly. See DEF-27.
            rids = retrievals_by_attempt.get(attempt_num, [])
            if rids and new_attempt_id is not None:
                try:
                    update_retrieval_attempt_ids(
                        rids,
                        new_attempt_id,
                        skill=skill_schema,
                    )
                except Exception as exc:
                    logger.warning("update_retrieval_attempt_ids failed: %s", exc)
        # Save distilled lessons from failed approaches. Skip for deferred
        # items — their verdict isn't known until the post-loop phase,
        # so storing "lessons" from intermediate attempts is premature.
        for att in episodic.attempts:
            lesson = att.get("lesson", "").strip()
            if lesson and not rule_succeeded and not rule_deferred:
                mem_store.save_lesson(rule_category, lesson, mem_run_id, selected["rule_id"])

        # Emit graph state for dashboard DAG visualization
        run_log.log("graph_state", "system", graph.snapshot())

        # Emit rich rule_complete summary — the key event for per-rule timeline views
        reflections_for_rule = [a.get("reflection", "") for a in episodic.attempts]
        final_plateau = detect_plateau(reflections_for_rule, window=3)
        _outcome_for_log = (
            "remediated" if rule_succeeded else "deferred" if rule_deferred else "escalated"
        )
        run_log.log(
            "rule_complete",
            "harness",
            {
                "rule_id": selected["rule_id"],
                "title": selected["title"],
                "category": rule_category,
                "outcome": _outcome_for_log,
                "escalation_reason": None
                if (rule_succeeded or rule_deferred)
                else escalation_reason,
                "attempts": attempt if (rule_succeeded or rule_deferred) else (attempt - 1),
                "wall_time_s": round(rule_wall_time, 1),
                "approaches_tried": [a[:160] for a in approaches_tried],
                "reflections_count": len(episodic.attempts),
                "reflector_plateaued": final_plateau,
                "bans_at_completion": len(state.semantic.banned_patterns),
                "architect_reengagements": reengagements_count,
                "iteration": outer_iter,
            },
        )

    # -- Deferred-verification resolution phase ----------------------------
    # If any items were deferred (FailureMode in deferrable_failure_modes),
    # group by reason and ask the skill runtime to resolve each group.
    # The runtime returns per-item DeferredItemOutcome objects with the
    # verdict already baked in — the harness consumes them directly and
    # does NOT re-evaluate. This matters because the skill can do things
    # the harness's Evaluator can't (e.g., CVE's per-family batch tracks
    # which dnf transaction succeeded and which reboot timed out). See
    # journey/36 and interfaces.py::DeferredItemOutcome.
    if state.pending_verification:
        from collections import defaultdict as _ddict

        by_reason = _ddict(list)
        for pv in state.pending_verification:
            by_reason[pv["deferred_reason"]].append(pv)

        logger.info("\n" + "=" * 60)
        logger.info(
            "DEFERRED VERIFICATION PHASE — %d items across %d reason(s)",
            len(state.pending_verification),
            len(by_reason),
        )
        logger.info("=" * 60)

        for reason, items in by_reason.items():
            logger.info("Resolving '%s' for %d items...", reason, len(items))
            run_log.log(
                "deferred_resolve_start",
                "harness",
                {
                    "reason": reason,
                    "count": len(items),
                    "rule_ids": [i["rule_id"] for i in items],
                },
            )

            # Pass the underlying WorkItems (the skill reads their
            # metadata for family classification etc.); keep the pv
            # envelope indexed by rule_id for outcome routing below.
            work_items = [pv["_item"] for pv in items if pv.get("_item") is not None]
            pv_by_id = {pv["rule_id"]: pv for pv in items}
            # Strip the WorkItem object — pv envelopes flow into
            # state.remediated/escalated below, which is JSON-serialized
            # into the run summary persisted to Postgres. WorkItem isn't
            # JSON-serializable; the `_item` key is only needed for the
            # work_items extraction above. See journey/38.10 fallout.
            for pv in items:
                pv.pop("_item", None)

            # Progress-event callback — the skill streams phase
            # boundaries into the run log so the UI has events to
            # paint during long reboot/SSH waits instead of ~3min
            # of silence between resolve_start and resolve_complete.
            def _emit_skill_progress(event_type: str, data: dict, _reason: str = reason) -> None:
                run_log.log(event_type, "harness", {"deferred_reason": _reason, **data})

            try:
                ok, detail, outcomes = await runtime.resolve_deferred(
                    reason,
                    work_items,
                    emit=_emit_skill_progress,
                )
            except Exception as exc:
                logger.exception("resolve_deferred raised for reason=%s", reason)
                err_tag = type(exc).__name__.lower()
                run_log.log(
                    "deferred_resolve_complete",
                    "harness",
                    {
                        "reason": reason,
                        "success": False,
                        "detail": f"resolve_deferred raised: {exc}"[:500],
                    },
                )
                for pv in items:
                    # Promote work_items deferred → escalated (H-02/F-14) so a
                    # resolution that raised doesn't freeze the row at "deferred".
                    mem_store.save_item_outcome(
                        mem_run_id,
                        pv["rule_id"],
                        pv["title"],
                        pv["category"],
                        "escalated",
                        pv["attempt"],
                        pv.get("wall_time_s", 0.0),
                    )
                    state.escalated.append(
                        {
                            **pv,
                            "attempts": pv["attempt"],
                            "reason": f"deferred_exception_{err_tag}",
                        }
                    )
                continue

            run_log.log(
                "deferred_resolve_complete",
                "harness",
                {
                    "reason": reason,
                    "success": ok,
                    "detail": detail[:500],
                    "outcome_count": len(outcomes),
                    "passed_count": sum(1 for o in outcomes if o.passed),
                },
            )

            # Route each per-item outcome directly — no re-evaluation.
            seen_ids: set[str] = set()
            for outcome in outcomes:
                pv = pv_by_id.get(outcome.rule_id)
                if pv is None:
                    logger.warning(
                        "resolve_deferred returned outcome for unknown id %s — ignoring",
                        outcome.rule_id,
                    )
                    continue
                seen_ids.add(outcome.rule_id)

                run_log.log(
                    "post_deferred_evaluation",
                    "harness",
                    {
                        "rule_id": outcome.rule_id,
                        "passed": outcome.passed,
                        "outcome_reason": outcome.reason,
                        "deferred_reason": reason,
                        "metadata": outcome.metadata,
                    },
                )

                # Promote the work_items row from "deferred" to its resolved
                # outcome (H-02/F-14). The deferred branch wrote outcome=
                # "deferred"; without this update it stays "deferred" forever,
                # so get_category_stats and the dream pass (which count only
                # completed/escalated) never see the item — the deferrable
                # skill's primary outcome path produces zero cross-run
                # learning. The ON CONFLICT (run_id, item_id) upsert in
                # save_item_outcome updates the existing row in place.
                mem_store.save_item_outcome(
                    mem_run_id,
                    pv["rule_id"],
                    pv["title"],
                    pv["category"],
                    "completed" if outcome.passed else "escalated",
                    pv["attempt"],
                    pv.get("wall_time_s", 0.0),
                )

                if outcome.passed:
                    logger.info(
                        "  >>> DEFERRED-VERIFIED: %s (%s) <<<", outcome.rule_id, outcome.reason
                    )
                    state.remediated.append(
                        {
                            "rule_id": pv["rule_id"],
                            "title": pv["title"],
                            "category": pv["category"],
                            "attempt": pv["attempt"],
                            "iteration": pv["iteration"],
                            "deferred_reason": reason,
                            "deferred_verified": True,
                            "outcome_reason": outcome.reason,
                        }
                    )
                else:
                    logger.warning("  DEFERRED-FAILED: %s — %s", outcome.rule_id, outcome.reason)
                    state.escalated.append(
                        {
                            **pv,
                            "attempts": pv["attempt"],
                            "reason": outcome.reason,
                        }
                    )

            # Any item the skill didn't return an outcome for → escalate
            # as a contract violation. This protects against skill bugs
            # that silently drop items.
            for pv in items:
                if pv["rule_id"] not in seen_ids:
                    logger.warning(
                        "resolve_deferred returned no outcome for %s — escalating",
                        pv["rule_id"],
                    )
                    # Promote work_items deferred → escalated (H-02/F-14): a
                    # skill that silently dropped an item must not leave its
                    # row frozen at "deferred".
                    mem_store.save_item_outcome(
                        mem_run_id,
                        pv["rule_id"],
                        pv["title"],
                        pv["category"],
                        "escalated",
                        pv["attempt"],
                        pv.get("wall_time_s", 0.0),
                    )
                    state.escalated.append(
                        {
                            **pv,
                            "attempts": pv["attempt"],
                            "reason": f"deferred_no_outcome_{reason}",
                        }
                    )

        # Clear the pending list — all items have been resolved or escalated
        state.pending_verification.clear()

    # -- Summary --
    logger.info("\n" + "=" * 60)
    logger.info("RALPH LOOP — COMPLETE")
    logger.info("=" * 60)
    logger.info("Iterations: %d", state.current_iteration)
    logger.info("Remediated: %d", len(state.remediated))
    logger.info("Escalated:  %d", len(state.escalated))
    logger.info("Skipped:    %d", len(state.skipped))
    logger.info("Remaining:  %d", len(state.failing_rules))
    logger.info("Banned approaches: %d", len(state.semantic.banned_patterns))
    logger.info("Lessons learned: %d", len(state.semantic.lessons))

    for r in state.remediated:
        logger.info("  ✓ %s: %s (attempt %d)", r["rule_id"], r["title"], r.get("attempt", "?"))
    for r in state.escalated:
        logger.info("  ✗ %s: %s (failed %d attempts)", r["rule_id"], r["title"], r["attempts"])
    for r in state.skipped:
        logger.info("  ⊘ %s: %s", r["rule_id"], r.get("reason", "")[:60])

    summary_data = {
        "iterations": state.current_iteration,
        "remediated": len(state.remediated),
        "escalated": len(state.escalated),
        "skipped": len(state.skipped),
        "remaining": len(state.failing_rules),
        "banned_approaches": state.semantic.banned_patterns,
        "lessons": state.semantic.lessons,
        "elapsed_s": round(time.time() - run_log.start_time, 2),
        "remediated_rules": state.remediated,
        "escalated_rules": state.escalated,
    }

    # Persist run summary to Postgres stig.runs. This has to happen
    # before the dream pass fires so run_dream_pass can read
    # ended_at + find the completed run.
    mem_store.end_run(mem_run_id, summary_data)
    for ban in state.semantic.banned_patterns:
        mem_store.save_attempt(mem_run_id, "_global_ban", 0, "", False, "", "", "", ban, 0.0)
    logger.info("Memory store: %s", mem_store.summary())
    mem_store.close()

    # -- Auto-consolidation: dream pass + eviction sweep -------------------
    # Runs BEFORE log_summary so the consolidation_complete event lands
    # in the same JSONL as the rest of the run, before the file closes.
    # Both passes are idempotent (dream via dreamed_at guard, eviction
    # via retired_at filter), so a Ctrl-C here and a later manual retry
    # both work. Failures in either pass are logged but not raised —
    # the run itself succeeded; consolidation is post-hoc enrichment
    # that we can retry from the CLI. Entry 32 motivated this wiring.
    await _run_auto_consolidation(
        run_id=mem_run_id,
        skill_schema=skill_schema,
        run_log=run_log,
        repo_root=Path.cwd(),
        jsonl_path=Path(run_log.log_path) if hasattr(run_log, "log_path") else None,
    )

    # log_summary closes the run_log file, so every other event emission
    # (consolidation_complete above, bans above) must be in the book
    # by this point.
    run_log.log_summary(summary_data)

    logger.info("Run log: %s", run_log.log_path)


async def _run_auto_consolidation(
    run_id: str,
    skill_schema: str,
    run_log,
    repo_root: Path,
    jsonl_path: Path | None = None,
) -> None:
    """Dream pass + eviction sweep at run-end.

    Both passes are optional from the run's perspective — any failure
    here is logged and swallowed. Emits a ``consolidation_complete``
    event with stats so post-hoc analysis can tell what happened.

    Must be awaited from inside the ralph loop's event loop — calling
    ``asyncio.run`` here would fail with "cannot be called from a
    running event loop." The smoke run caught that on first try
    (entry 33 candidate — the bug that proved smoke runs earn their
    keep).
    """
    from gemma_forge.dream.pass_ import run_dream_pass
    from gemma_forge.memory.eviction import evict_low_utility_tips

    stats: dict = {
        "run_id": run_id,
        "dream": {"status": "skipped", "reason": "not-attempted"},
        "eviction": {"status": "skipped", "reason": "not-attempted"},
    }

    # Dream pass. The idempotency guard (migration 0005) means this
    # no-ops if the run was already dreamed — safe to call unconditionally.
    try:
        result = await run_dream_pass(
            run_id=run_id,
            repo_root=repo_root,
            skill=skill_schema,
            jsonl_path=jsonl_path,
        )
        if result is None:
            stats["dream"] = {"status": "already_dreamed"}
        else:
            stats["dream"] = {
                "status": "completed",
                "categories_analyzed": result.categories_analyzed,
                "lessons_updated": result.lessons_updated,
                "positive_credit": result.lessons_with_positive_credit,
                "negative_credit": result.lessons_with_negative_credit,
                "neutral_credit": result.lessons_with_neutral_credit,
                "environment_tag": result.environment_tag,
            }
    except Exception as exc:
        logger.warning("auto-consolidation: dream pass failed: %s", exc)
        stats["dream"] = {"status": "failed", "error": str(exc)[:300]}

    # Eviction sweep. Uses the skill's Evaluator.metadata for thresholds.
    # Always runs — eviction is idempotent (WHERE retired_at IS NULL).
    try:
        # Load the skill's EvaluatorMetadata for thresholds. Keep this
        # inline to avoid a tight coupling between ralph.py and the
        # eviction CLI's helper.
        import importlib.util

        from gemma_forge.skills.loader import find_skill_dir_by_schema

        # Resolve schema → skill directory via each skill's manifest.
        # No hardcoded mapping — each skill declares its schema in
        # skill.yaml under `runtime.schema`. Falls back to schema-as-dirname
        # for skills where the dir happens to match the schema.
        skill_dir = find_skill_dir_by_schema(
            skill_schema,
            skills_dir=str(repo_root / "skills"),
        )
        if skill_dir is None:
            skill_dir = repo_root / "skills" / skill_schema
        runtime_path = skill_dir / "runtime.py"
        spec = importlib.util.spec_from_file_location(
            f"{skill_schema}_runtime_for_eviction",
            runtime_path,
        )
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot load skill runtime module from {runtime_path}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        ev_meta = None
        for name in dir(mod):
            cls = getattr(mod, name)
            if isinstance(cls, type) and name.endswith("Evaluator") and hasattr(cls, "metadata"):
                ev_meta = cls.metadata
                break
        if ev_meta is None:
            raise RuntimeError("no Evaluator class with .metadata on skill runtime")

        report = evict_low_utility_tips(
            skill=skill_schema,
            min_retrievals=ev_meta.min_retrievals_before_eviction,
            threshold=ev_meta.eviction_threshold,
        )
        stats["eviction"] = {
            "status": "completed",
            "active_before": report.total_active_tips,
            "with_evidence": report.tips_with_sufficient_evidence,
            "retired": report.tips_retired_this_sweep,
            "active_after": report.remaining_active,
            "min_retrievals": ev_meta.min_retrievals_before_eviction,
            "threshold": ev_meta.eviction_threshold,
        }
    except Exception as exc:
        logger.warning("auto-consolidation: eviction failed: %s", exc)
        stats["eviction"] = {"status": "failed", "error": str(exc)[:300]}

    run_log.log("consolidation_complete", "system", stats)
    logger.info(
        "Auto-consolidation: dream=%s eviction=%s",
        stats["dream"]["status"],
        stats["eviction"]["status"],
    )


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="GemmaForge Ralph Loop")
    parser.add_argument("--config", default="config/harness.yaml")
    parser.add_argument("--skill", default="stig-rhel9")
    args = parser.parse_args()
    asyncio.run(run_ralph(args.config, skill_name=args.skill))
    return 0


if __name__ == "__main__":
    sys.exit(main())
