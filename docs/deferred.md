# Deferred work — debt and opportunities

A curated registry of things we know about but aren't addressing right now.
Keep small: aim for fewer than 20 active entries. Every entry has a
**pain signal** — the symptom that will tell us it's time to revisit —
so nothing here gets forgotten until it shows up as an error someone
has to explain in a pull request post-mortem.

Two categories:

- **Debt** — known-broken or known-incomplete. Something is wrong today.
- **Opportunities** — identified improvements we've sequenced later. Nothing
  is wrong, but we've explicitly decided not to do it yet.

Separate from both: **skill stubs**, which are scaffolded-but-inactive skill
directories. Not debt — they're placeholders waiting for their first real use.

Review cadence: glance at this file at the start of every run-planning
conversation. Add an entry at the end of any work session where we agreed
to defer something. If a pain signal fires, the relevant entry gets
promoted out of this file into active work.

---

## Debt — known-broken or known-incomplete

### DEF-01 — Clutch adaptive concurrency is dead code after init

- **What**: [`gemma_forge/harness/clutch.py`](https://github.com/kenrollins/gemma-forge/blob/main/gemma_forge/harness/clutch.py)
  implements `Clutch.recommend_workers()` and `Clutch.select_batch()`. Both are
  tested ([`tests/test_memory_and_clutch.py`](https://github.com/kenrollins/gemma-forge/blob/main/tests/test_memory_and_clutch.py))
  and smoke-tested ([`tools/smoke_memory_e2e.py`](https://github.com/kenrollins/gemma-forge/blob/main/tools/smoke_memory_e2e.py)).
  In [`ralph.py`](https://github.com/kenrollins/gemma-forge/blob/main/gemma_forge/harness/ralph.py) the clutch is initialized,
  snapshotted once, and never consulted again. Every run is fully serial
  despite a working adaptive-concurrency controller sitting there.
- **Why deferred**: The UI has no way to represent N concurrent in-flight
  rules. Shipping clutch without a UI story hides the architectural win and
  breaks the "watch the edge AI work" demo narrative that's core to the
  project's purpose.
- **Revisit when**: The UI can represent N concurrent in-flight rules.
  The preferred pattern (captured below) is an **active-queue band**: a
  single "now processing" region that expands from 1 card (serial) into a
  row of N cards (parallel) as clutch recommendations change, with a
  clutch meter above the band showing worker count + category + prior
  success rate. The UI widens and narrows with difficulty — adaptive
  concurrency becomes the visible subject rather than a hidden optimization.
- **Design notes needed before wiring**:
  - Architect turn semantics: does Architect pick N rules per turn, or pick
    one-at-a-time as workers free up?
  - Cross-worker reflection: do same-run tips land with a lag for in-flight
    workers, or do reflections from finishing workers re-inject?
  - Reengagement: per-rule trigger (today's shape) or composite view of
    all in-flight rules?
- **Pain signal**: Every run's JSONL has a `clutch_initialized` event with
  a `recommended_workers` value above 1 that never takes effect. If
  throughput plateaus and we can't explain why, DEF-01 is the answer.
- **Context**: [journey/22](journal/journey/22-context-graphs-and-the-memory-question.md)
  (the clutch is what motivated SQLite/Postgres), this conversation.

### DEF-02 — Architect ignores prompt-level ordering guidance

- **Status**: STIG instance **closed 2026-04-18** (commit `16e7b43`) —
  `audit_rules_immutable` now filtered out of the candidate pool by the
  skill-declared `ordering_constraints` mechanism. General pattern
  remains open for future skills.
- **What**: The Architect's STIG prompt contains the literal instruction
  `"IMPORTANT: Process audit_rules_immutable LAST within audit rules."`
  The Architect read it and ignored it in every run since it was added.
- **Why deferred**: The general *pattern* — "prompt guidance is not
  enforcement" — still persists wherever we rely on prompt text for
  behavioral constraints the Architect might skip. Next instance will
  need its own skill-manifest declaration or a richer predicate.
- **Revisit when**: Any future skill needs rule ordering, sequencing, or
  preconditions that aren't already covered by the `ordering_constraints`
  manifest schema. Candidates we'll see: CVE-response ("apply kernel
  patches last, they require reboot"), network-reconfig ("test in staging
  before production interface"), crypto-recovery ("rotate keys before
  updating configs that reference them").
- **Pain signal**: A skill ships with ordering requirements in its Architect
  prompt only, then runs surface cascading failures that mirror the
  audit-immutable pattern — a "capstone" rule gets picked early and
  invalidates later work.
- **Context**: [journey/25](journal/journey/25-run-3-learning-plateaus.md) (first
  flagging), this conversation (the mechanism that closes the first instance).

### DEF-03 — Dream pass uses category-level credit assignment

- **What**: [`gemma_forge/dream/pass_.py`](https://github.com/kenrollins/gemma-forge/blob/main/gemma_forge/dream/pass_.py)
  computes fix rate per category and applies `signal × 0.3` as a confidence
  nudge to *every* lesson in that category. A bad lesson in a high-success
  category gets boosted by its neighbors; a good lesson in a struggling
  category gets dinged unfairly.
- **Why deferred**: V2's `tip_retrievals` table already records per-tip
  outcome evidence. The right fix is to migrate dream-pass credit assignment
  to per-tip (same shape as eviction). That's a structural rewrite that
  pairs naturally with DEF-04 (merging dream pass + eviction into one
  consolidation step).
- **Revisit when**: DEF-04 happens, or when we see per-tip utility data
  that contradicts the confidence score on the same lesson (dreams saying
  "high confidence" while retrievals say "never helps").
- **Pain signal**: A lesson carries high `confidence` from the dream pass
  but its `tip_retrievals` rows show consistently zero `outcome_value`.
  Cross-check query: lessons where `confidence > 0.5 AND avg_utility < 0.1`.
- **Context**: [journey/28](journal/journey/28-run-4-and-the-coarseness-problem.md),
  this conversation.

---

## Opportunities — identified but sequenced later

### DEF-04 — Merge dream pass and eviction into one consolidation step

- **What**: Dream pass (V1) adds confidence to lessons. Eviction (V2)
  retires low-utility tips. Xu et al. (arxiv 2505.16067) treats them as a
  single post-run consolidation. They operate on different tables today
  (`stig.lessons_current` vs `stig.tips`) for historical reasons — lessons
  predate tips.
- **Why deferred**: The two systems work independently right now. Merging
  them requires also deciding whether lessons survive as a concept or
  collapse into tips. That's a V3 architecture call, not a patch.
- **Revisit when**: DEF-03 becomes painful enough that fixing it alone
  feels wasteful, or when we hit the "which table is source of truth?"
  confusion more than once in retrieval code.
- **Pain signal**: A change to confidence/utility policy requires touching
  both `dream/pass_.py` and `memory/eviction.py` with parallel edits — a
  DRY violation indicating the concepts want to be one thing.

### DEF-05 — Neo4j Tip/Rule node mirror (V2 plan G4)

- **What**: V2 plan proposed mirroring `stig.tips` into Neo4j as `Tip` nodes
  with `HELPED` edges to `Rule` nodes, enabling graph-shaped queries.
  Deferred at [`v2-architecture-plan.md:939`](https://github.com/kenrollins/gemma-forge/blob/main/docs/drafts/v2-architecture-plan.md#L939).
- **Why deferred**: Postgres `tip_retrievals` is sufficient for hit-rate
  computation and the eviction policy. Neo4j adds nothing until we want
  graph-shaped queries we can't express in SQL.
- **Revisit when**: We want "tips that help rules similar to X via shared
  failure patterns" or other multi-hop queries that are awkward in SQL.
- **Pain signal**: A retrieval or analytics query is expressed in SQL via
  three CTEs and a self-join, and would be a single Cypher MATCH.

### DEF-06 — A-MEM semantic tip linking

- **What**: Cross-link semantically similar tips so retrieval can expand
  outward from a seed tip rather than only querying by rule prefix. From
  V2 plan at [`v2-architecture-plan.md:462`](https://github.com/kenrollins/gemma-forge/blob/main/docs/drafts/v2-architecture-plan.md#L462).
- **Why deferred**: V2 retrieval uses lexical-prefix similarity + category
  + hit-rate. That's enough to test the thesis. Embedding-based links add
  complexity and a cold-start problem.
- **Revisit when**: We see rules that share a failure mechanism but not a
  name prefix being served unhelpful tips (V2 misses because prefix
  similarity is low even though mechanism similarity is high).
- **Pain signal**: A known-good tip for rule `foo_X` never gets retrieved
  for rule `bar_Y` despite them failing for the same reason — tip
  similarity score sits near zero because rule prefixes differ.

### DEF-07 — AgeMem-style RL memory policy

- **What**: Train a memory retention/retrieval policy via RL, as proposed
  in the AgeMem paper. Explicitly V3 in
  [`v2-architecture-plan.md:692`](https://github.com/kenrollins/gemma-forge/blob/main/docs/drafts/v2-architecture-plan.md#L692).
- **Why deferred**: V2's hand-designed composite score (base + category
  bonus + hit-rate × 0.5 + source prior) is still uncalibrated. Learning
  a policy on top of uncalibrated features is premature.
- **Revisit when**: The V2 composite's coefficients are empirically
  defensible across multiple runs and we have a labeled dataset of
  helpful-vs-unhelpful retrievals.
- **Pain signal**: We tune composite coefficients twice without a
  principled basis and keep finding that different runs want different
  weights.

### DEF-09 — Run Analyst chat interface in the dashboard

- **What**: A conversational UI on the dashboard where a user can ask
  questions about the current run (while it's in-flight) or about a
  past run being reviewed — "why did `audit_rules_immutable` fail
  again?", "which lessons fired on `dac_modification_*`?", "what did
  the Reflector say about the partition rule?" Postgres (via ADR-0016)
  is the intended substrate because the questions are inherently
  SQL-shaped.
- **Why deferred**: Flagged explicitly in the memory-architecture pivot
  as "pending," but the dashboard's higher-priority work (task graph,
  telemetry tiles, dream-report rendering) took precedence. The
  Postgres substrate it depends on is now live; the UI + LLM-to-SQL
  glue is the remaining work.
- **Revisit when**: A reviewer wants to interrogate a run and ends up
  grepping JSONL by hand, or when a live demo of the dashboard lacks
  the "ask it anything" moment that makes the telemetry legible to a
  non-author.
- **Pain signal**: We write one-off SQL against Postgres to answer
  ad-hoc "what happened in run X" questions that a demo viewer would
  plausibly ask. If the same query shape gets written twice by hand,
  DEF-09 should ship.
- **Context**: [journey/26](journal/journey/26-dreaming-and-real-databases.md#L138)
  ("the Run Analyst chat interface will want SQL"),
  [journey/26](journal/journey/26-dreaming-and-real-databases.md#L227)
  ("a Run Analyst chat interface pending. The constraints are
  different").

### DEF-10 — Render the dream-pass report in the dashboard Memory tab

- **What**: The dream pass writes a markdown report each run ("N
  lessons re-weighted, M superseded, K abstraction-loss repairs, L
  environment-tagged"). Today that report exists on disk; the
  dashboard's Memory tab doesn't render it. Anyone who wants to see
  what the dream pass did must open the file manually.
- **Why deferred**: V1 of the dream pass was scoped to produce the
  report; surfacing it in the UI was deferred to focus on the
  retrieval-path improvements that directly affect fix rate.
- **Revisit when**: We show the system to someone and the dream pass
  is invisible unless narrated. A dashboard that hides its best
  differentiator weakens the demo.
- **Pain signal**: The phrase "let me pull up the dream report" in a
  live walkthrough, followed by a terminal window. If we've ever done
  that in front of someone, the feature earned its slot.
- **Context**: [journey/27](journal/journey/27-building-the-dream-pass.md#L122)
  ("the dream report is currently markdown; rendering it in the
  dashboard is the next UI work").

### DEF-11 — Embedding-based plateau and lesson-similarity detection

- **What**: Two places use keyword-set overlap where embeddings would
  be tighter: the plateau detector in the Reflector
  ([architecture/01](journal/architecture/01-reflexive-agent-harness-failure-modes.md#L248))
  and the lesson-similarity check in the V3 fix pass
  ([journey/17](journal/journey/17-v3-fix-pass.md#L135)). A small local
  model (`sentence-transformers/all-MiniLM-L6-v2`, ~6 MB) would close
  the stem-collapse gap (`config` vs `configuration`) that keyword-sets
  miss.
- **Why deferred**: The keyword-set plateau detector performs at 76%
  accuracy — adequate for shipping. Embeddings add a dependency, a
  model download, and a cold-start path without a demonstrated failure
  in the simpler version.
- **Revisit when**: A plateau the detector misses because two
  semantically identical Reflector messages differ in surface form
  (`"config file"` vs `"configuration file"`), or a lesson-similarity
  check that fails for the same reason.
- **Pain signal**: A manual review says "this was obviously the same
  rule repeating" and the plateau detector disagreed because the
  keyword sets didn't overlap. Two instances is the threshold.
- **Note**: Distinct from DEF-06 (A-MEM semantic linking via
  tip-to-tip graph edges). DEF-11 is retrieval-time similarity on
  free text; DEF-06 is structural graph links between memory objects.
- **Context**: [architecture/01](journal/architecture/01-reflexive-agent-harness-failure-modes.md#L248),
  [journey/17](journal/journey/17-v3-fix-pass.md#L135).

### DEF-12 — `SKIP_UNTIL_DEPS` Architect re-engagement verdict

- **What**: The Architect's re-engagement vocabulary today is
  CONTINUE / PIVOT / ESCALATE. Several patterns want a fourth verdict:
  "this rule can be fixed, but *not yet* — other rules have to
  remediate first." `SKIP_UNTIL_DEPS` would let the Architect encode
  that without abusing ESCALATE (which implies "I'm stuck") or
  forcing premature attempts.
- **Why deferred**: The skill-declared ordering-constraint mechanism
  (Run 6 work, which closed DEF-02's first instance) handles the
  *known* cases. The fourth verdict is for *dynamically* discovered
  dependencies the skill manifest didn't anticipate. Until we see
  those patterns clearly in future skills, we can't name the verdict
  properly.
- **Revisit when**: CVE-response, network-reconfig, or crypto-recovery
  surface dynamic dependency patterns the static manifest can't
  capture — e.g., "this kernel patch needs a reboot, but a running
  job can't be interrupted; skip until the job finishes."
- **Pain signal**: Re-engagement logs show ESCALATE being used for
  "I'm not stuck, I'm just waiting on something" and the Reflector
  note makes the distinction explicit.
- **Context**: [journey/17](journal/journey/17-v3-fix-pass.md#L361)
  ("There's a case for adding a fourth verdict like `SKIP_UNTIL_DEPS`
  ... Deferred until the dependency patterns are clear enough to name
  properly").

### DEF-13 — V2 dream-pass features requiring LLM calls

- **What**: Three enhancements scoped for V2 of the dream pass, all
  requiring an LLM call to implement:
  1. **Supersession detection** — parse Reflector text to find "this
     prior approach is wrong; the replacement is X" and write a
     `SUPERSEDED_BY` edge with validity intervals (Graphiti's
     bi-temporal model supports this natively).
  2. **Abstraction-loss recovery** — when a lesson fires on an
     escalation and the Reflector says "unclear procedure" or
     "missing step," walk the `DERIVED_FROM` edge to the originating
     attempt and re-hydrate the lesson with the concrete step that
     was lost during summarization.
  3. **Semantic linking** — A-MEM-style cross-links between lessons
     in the same category so retrieval can expand outward from a
     seed lesson rather than only querying by rule prefix.
- **Why deferred**: All three need an LLM call per operation, which
  makes them expensive relative to V1's pure-SQL rewrite logic. V1
  shipped to test the loop; V2 adds semantic enrichment once per-rule
  credit (DEF-03 + DEF-08) is proven worth the spend.
- **Revisit when**: Per-rule credit assignment is working and we're
  looking for the next meaningful boost. Item 3 overlaps DEF-06 — if
  DEF-06 ships first, scope this entry down to items 1 and 2.
- **Pain signal**: The same lesson gets re-derived from scratch across
  runs because no `SUPERSEDED_BY` edge was written; OR a lesson that
  fires successfully on one rule never gets retrieved for a
  structurally identical rule with a different name.
- **Context**: [journey/27](journal/journey/27-building-the-dream-pass.md#L121)
  ("V2 dream pass: supersession detection ..., abstraction-loss
  recovery ..., A-MEM-style semantic linking. All deferred to V2
  because they require LLM calls.").

### DEF-15 — Dream-pass silent fallback picks wrong run on mismatched run_id

- **What**: When `run_dream_pass` is called with a `run_id` that has no
  `work_items` rows (e.g., passing the JSONL filename `20260417-154947`
  instead of the Postgres UUID `5444a199-cbc`), it silently falls back
  to "most recent run with outcomes" and dreams against that run's
  data. The caller sees the dream complete with a different run_id
  buried in the INFO log.
- **Why deferred**: The harness auto-consolidation path always passes
  the correct Postgres UUID (`mem_run_id`), so in production the
  fallback never fires. The footgun is limited to manual CLI use by
  someone who confuses the two id formats. Fixing it is a one-line
  change (raise instead of fall back) plus a clearer error message,
  but it's below the Run 6 cutline.
- **Revisit when**: Someone runs the CLI manually with the wrong id
  format again, or we add a second entry point that might route a
  JSONL id to the dream pass.
- **Pain signal**: `runs/dreams/dream-<run_id>.md` filename doesn't
  match the `run_id` the caller passed in.
- **Context**: Observed 2026-04-18 during Run-6 prep manual
  consolidation sweep. Fix: in `run_dream_pass`, if
  `compute_category_credits(run_id)` returns empty, raise
  `ValueError("run_id has no work_items; did you pass a JSONL id
  instead of a Postgres UUID?")` rather than scanning for a recent
  alternative.

### DEF-17 — Scanner-gap threshold is likely triggering too eagerly

- **What**: The `scanner_gap_detected` event fires when N distinct
  approaches hit `evaluator_gap` without the target being unhealthy.
  Current threshold is 3 distinct approaches. Run 6 logged **391
  scanner_gap events vs Run 5's 205** — a 91% increase while the
  run length only grew 33%. Given that scanner gaps trigger Architect
  reengagement (PIVOT jumped 120→327 in Run 6, a 173% increase), the
  threshold may be causing too-frequent pivots on rules that would
  have resolved in one or two more attempts.
- **Why deferred**: Tuning a harness-wide threshold against one
  skill's data is the same trap Track A runtime work was flagged
  for. Waiting on CVE run data to see whether the same pattern
  holds. If CVE also shows scanner-gap inflation, the threshold
  is genuinely too tight; if it shows differently, the tuning
  should be per-skill or per-category.
- **Revisit when**: First full CVE run provides a second data
  distribution, OR PIVOT reengagement rate continues to grow
  disproportionately to run length.
- **Pain signal**: Run N's `architect_reengaged` PIVOT count is
  more than 2× Run N-1's while wall time and rule count grew less
  than 1.5×. This indicates the loop is pivoting on rules that
  would have converged on their own.
- **Context**: Run 6 post-mortem (journey/34). Specific numbers:
  Run 5 (14.3h, 205 scanner_gaps, 120 PIVOTs) vs Run 6 (19.1h, 391
  scanner_gaps, 327 PIVOTs). The scanner_gap_threshold config key
  defaults to 3; candidates for tuning are 4 or 5.

### DEF-18 — Skill-dir aliases should live in SkillManifest, not hardcoded

- **What**: Three places in the codebase hardcode the mapping
  between skill schema names (short: `stig`, `cve`) and skill
  directory names (long: `stig-rhel9`, `cve-response`):
  `ralph.py`'s `_run_auto_consolidation` skill_dir_map, `eviction.py`'s
  `_skill_to_schema`, and `tools/evict_tips.py`'s
  `_skill_evaluator_metadata`. Each one grew its CVE entry
  independently today. A future skill (`cve-ubuntu`, `stig-rhel10`,
  etc.) would require three more edits.
- **Why deferred**: Cleanup refactor; not blocking any functionality.
  The `SkillManifest` pydantic model is the right place to declare
  both names — maybe a `schema_name` field that defaults to the
  first segment of the directory name. Registering the alias in one
  place and reading it from the three call sites is the target.
- **Revisit when**: A third skill lands (and requires three more
  hardcoded edits), or when any of the three mapping sites develops
  a real bug because they drifted apart.
- **Pain signal**: Someone adds a skill and the harness crashes
  with a confusing error message that points to the wrong directory.
  Or: grep finds four sites with the same mapping logic.
- **Context**: Noted in the commit message for the CVE eviction
  fix (commit `152842a`, 2026-04-19). Three hardcoded sites
  identified during the smoke-test-catches-bug debug today.

### DEF-19 — dac_modification fchown / fchownat regressed R5→R6

- **What**: Two rules in the `audit_rules_dac_modification_*` family
  regressed from first-try wins in Run 5 to escalations at attempt 5
  in Run 6. `audit_rules_dac_modification_fchown` and
  `audit_rules_dac_modification_fchownat`. The ordering constraint
  isn't at fault — `audit_rules_immutable` didn't run until t=19h
  in Run 6, so the kernel wasn't locked when these ran. Something
  about the prompt state or retrieved tips made these harder, not
  easier, between runs.
- **Why deferred**: Two rules out of 247, running against a
  functional ordering-constraint fix that helped 7 other
  dac_modification family members. The regression is small
  relative to the net gain, and diagnosing it requires comparing
  the V2 tip retrievals between R5 and R6 for those specific rules
  — non-trivial analysis that's worth doing but not Run-7 blocking.
- **Revisit when**: The same pair regresses in Run 7, or a
  similar pattern (R5-first-try → R6-escalate-mid-grind) emerges
  on another category.
- **Pain signal**: Cross-run first-try-loss analysis shows more
  than 5 rules per category moving backwards between consecutive
  runs. Single-rule regressions are noise; pattern-level regressions
  are signal.
- **Context**: Run 6 post-mortem (journey/34), cross-run analysis
  section. Retrievals logged in Run 6's JSONL; comparison against
  Run 5's prompt_assembled events would reveal what specific tips
  were surfaced to those two rules.

### DEF-16 — Cross-scale harness validation (larger-model follow-on project)

- **What**: This project is rooted in Gemma 4 31B. The harness interfaces
  are provider-agnostic — swapping to a 400B+ model via build.nvidia.com
  API or to larger local hardware (e.g., 2× A6000 on a separate host)
  is a config change, not a refactor. That makes a natural follow-on
  project: same harness + same memory architecture + same skills, run
  against progressively larger models. Measure which improvements are
  harness-contributed vs model-contributed. Explore whether memory's
  hit-rate signal still improves outcomes at frontier scale, or whether
  it was papering over 31B's context limits.
- **Why deferred**: This is a **separate project**, not a scope
  expansion. GemmaForge's distinctive positioning is "small edge model +
  harness at sovereign/airgap deployments." Mixing in larger-model
  experiments inside this project muddies that story. The follow-on
  project would start from this project's published baseline and
  explicitly ask different questions (cross-scale behavior, model
  scaling laws under fixed architecture, multi-tier routing patterns).
  Hardware for the follow-on exists (2× A6000 host + NVIDIA API
  access) but starting it now would derail the Gemma 4 thesis.
- **Revisit when**: GemmaForge publishes its whitepaper + the CVE
  skill is stable + the cross-run data corpus is large enough to be
  a defensible baseline. Then a new project charter: "Scale the
  harness — how does GemmaForge's architecture behave at 70B, 200B,
  400B+ model sizes?"
- **Pain signal**: Federal reviewers / practitioners asking "does
  this only work because 31B is the smallest viable model, or does
  the architecture generalize?" The cross-scale study is the answer
  that question needs, and it's better answered by a dedicated
  follow-on than by expanding GemmaForge's scope.
- **Context**: Discussed 2026-04-19 during the CVE pivot. Access to
  larger-model infrastructure surfaced; decision was to capture the
  opportunity as a future project rather than absorb into this one.

### DEF-20 — Different-model adversarial critic for Reflector output

- **What**: Run a second model (different family — Qwen, Llama, Mistral)
  as a one-pass adversarial critic of the Reflector's tip emissions.
  The critic reads the Reflector's proposed tip + mechanism and either
  confirms it or flags it as low-signal / wrong-direction /
  already-failed-before. One extra LLM call per reflection, not a
  full multi-round debate — the parse-time mechanism-field filter
  plus outcome-driven eviction already do most of the adversarial
  work; the critic catches the ~10% where a plausible mechanism is
  actually wrong.
- **Why deferred**: Requires different-model infrastructure we don't
  have on the XR7620. Gemma-vs-Gemma debate mode-collapses — both
  agents share priors, training data, and blind spots; literature
  (Du et al. ICML 2024) shows same-model debate provides a fraction
  of the lift different-model debate does. We'd spend 2× Reflector
  inference for marginal gain. When DEF-16's cross-scale hardware
  (2× A6000 host or build.nvidia.com API access) lands, routing
  Reflector output through a genuinely different model is the
  experiment worth running.
- **Revisit when**: DEF-16 hardware is active, AND we've exhausted
  the cheaper adversarial mechanisms (mechanism-field filter,
  outcome-driven eviction, ATLANTIS two-level enforcement) and
  still see Reflector tips with plausible-but-wrong mechanisms
  surviving into the prompt.
- **Pain signal**: Post-run tip audit finds tips with reasonable-
  looking mechanisms that never help (repeated zero-utility retrievals
  despite the mechanism field passing the parser). When the parser-
  level filter isn't enough because the mechanism is plausible-but-
  false, only a different model can catch it.
- **Context**: Discussed 2026-04-19. Same-Gemma debate would slow
  runs 2-3× with marginal quality gain; different-model debate has
  real literature-backed lift. Relevant prior work: Du et al.,
  "Improving Factuality and Reasoning in Language Models through
  Multiagent Debate" (arXiv 2305.14325, ICML 2024); Liang et al.,
  "Encouraging Divergent Thinking in LLMs through Multi-Agent
  Debate" (arXiv 2305.19118).

### DEF-21 — Bisection within a failed reboot-verify family

- **What**: The per-package-family reboot-verify pass (journey/36)
  groups pending advisories by family (kernel, glibc, openssl,
  etc.), applies + reboots + verifies each family as a unit. On
  family failure, every advisory in the family is marked failed
  with the family-level reason (`family_reboot_failed`,
  `family_health_failed`). No attempt is made to isolate which
  specific advisory within the failed family caused the problem.
  Bisection would: split the failed family into halves, reboot
  each half separately, binary-search to the specific bad
  advisory. `log₂(N)` extra reboots in the worst case.
- **Why deferred**: In practice, kernel/glibc/systemd batches
  mostly fail for cross-cutting reasons (hardware regression,
  cross-package interaction) rather than one individually bad
  advisory. Family-level attribution is usually the right
  granularity for operator triage. Bisection doubles the
  engineering complexity of the reboot-verify pass and pays off
  only when single-advisory isolation matters more than the
  extra reboot cost. We need to see families fail often enough
  that bisection's value is obvious before we build it.
- **Revisit when**: Family-failure logs show ≥3 runs where a
  single family failed and operator review concluded only one
  advisory in the bundle was the cause. That's the signal that
  bisection would have isolated the bad apple and saved the
  rest. Until then, "whole family escalated" is fine.
- **Pain signal**: Operator reviews a family failure, manually
  tests each advisory in isolation, finds only one was the
  culprit, and re-runs with the bad advisory removed. If this
  happens more than a couple times across skills with reboot-
  required advisories, bisection-on-failure earns its keep.
- **Context**: [journey/36](journal/journey/36-per-family-reboot-batching.md)
  (the design decision that deferred this). Implementation layer
  would be inside `CveSkillRuntime.resolve_deferred` — the
  snapshot infrastructure is already there for per-family
  rollback, bisection is a retry loop with halved batches on top
  of the existing snapshot/apply/reboot/verify primitives.

### DEF-23 — Per-call MTP delta dropped before reaching the run JSONL

- **What**: `gemma_forge/models/vllm_llm.py` attaches per-call MTP
  metrics to `LlmResponse.custom_metadata["mtp"]` (drafts, drafted,
  accepted, acceptance, tokens_per_step). The OTel span carries it
  fine — Jaeger spans for every Architect / Worker / Reflector call
  during the 2026-05-20 STIG run have the `gen_ai.vllm.mtp.*`
  attributes. But ralph.py's JSONL writer projects only a fixed set
  of keys from the agent_response payload (`text`, `tokens`,
  `timing`, `model`, `tool_calls`, `capped`) and silently drops
  `mtp`. The headline tok/s in `data.timing.tok_per_sec` already
  reflects MTP's effect, but per-role acceptance / draft / accepted
  counts aren't recoverable from JSONL alone.
- **Why deferred**: Discovered mid-run on 2026-05-20 (~3h into the
  post-MTP STIG run). Restarting again to fix it would have cost
  another full warmup cycle and disrupted the comparability with
  Run 6. Jaeger spans still hold the data — analysis is just
  slightly less convenient.
- **Revisit when**: Next run start, OR earlier if any post-mortem
  analysis needs per-role acceptance and Jaeger query is more friction
  than is worth.
- **Pain signal**: Writing a JSONL-only analysis script for a run and
  finding the MTP per-role breakdown requires a Jaeger query
  alongside.
- **Fix**: Add `"mtp": (event.custom_metadata or {}).get("mtp")` to
  the dict built in ralph.py's `_log_agent_response` (or wherever the
  agent_response `data` payload is assembled — the projection lives
  next to the `tokens` / `timing` / `model` extraction). One line.
- **Context**: 2026-05-20 mid-flight MTP instrumentation work; the
  `mtp` field is being created correctly at the LLM layer
  ([`vllm_llm.py:336`](https://github.com/kenrollins/gemma-forge/blob/main/gemma_forge/models/vllm_llm.py#L336))
  but not surfaced in ralph.py's JSONL projection.

### DEF-24 — KV-cache + running-request gauges always sampled at idle

- **What**: `gemma_forge/harness/run_logger.py:_capture_vllm_metrics`
  reads `vllm:kv_cache_usage_perc` and `vllm:num_requests_running`
  off the vLLM `/metrics` endpoint and writes them into every JSONL
  event's `vllm_state` field. Both gauges are **instantaneous** —
  they reflect what vLLM is doing at scrape time. Ralph is
  effectively single-stream, so by the time an event is logged
  (post-LLM-call), the request is already complete and the gauges
  read 0. Observed empirically over 981 captures in the 2026-05-20
  run: every single sample reads `kv_cache_pct=0.0` and `running=0`.
  The UI dashboard's "KV CACHE 0.0%" tile is rendering real
  telemetry — it just always shows idle, which makes it look like a
  dead widget.
- **Why deferred**: Doesn't affect run correctness or post-run
  analysis (we have peak / max KV from vLLM's own logs at boot;
  prefix-hit rate at ~52% is the more interesting steady-state
  signal). The fix is real engineering — either a background sampler
  thread that snapshots every N seconds independent of harness
  events, or switching to a rate-based / max-windowed metric vLLM
  exposes. Worth doing before the next demo, not worth interrupting
  this run for.
- **Revisit when**: Before the next live demo, OR when someone asks
  "what's the KV cache really doing during generation?" and the
  answer needs to be visible on the dashboard rather than buried in
  Prometheus.
- **Pain signal**: A demo audience asks why all four GPUs are loaded
  but the KV cache tile says 0% — and we have to explain sampling
  timing instead of pointing at the number.
- **Fix sketch**: Run a background asyncio task in run_logger that
  scrapes `/metrics` every 2-5s into a rolling max for the last
  window. Emit that max as `kv_cache_pct_max_5s` rather than the
  instantaneous gauge. Same shape for `running`. Prefix-hit rate
  stays as-is — cumulative is right for that one.
- **Context**: 2026-05-20 STIG run mid-flight observation. UI tile in
  `web/ui/src/components/ArchitecturePanel.tsx:134`; metric capture
  in `run_logger.py:174-181`.

### DEF-30 — A fourth verdict for "fix the inputs, not the reasoning"

- **What**: Today the architect-reengagement verdict space is
  CONTINUE / PIVOT / ESCALATE — three actions, all "try again with
  the same inputs." When the Reflector identifies that the failure
  isn't about the Worker's reasoning but about the Worker not having
  the right *information* (the OpenSCAP scanner-gap pattern that
  journey/38.7 and 38.8 name in detail), the harness has no verdict
  to act on that. The diagnosis becomes log noise. DEF-28 ships the
  manual version for STIG (pre-fetch XCCDF descriptions for every
  rule at startup). The architectural version is a harness-level
  pattern: detect "scanner_gap_detected for rule X" and dynamically
  enrich X's apply_fix prompt with whatever the skill can provide,
  *as a fourth verdict the architect can issue*.
- **Why deferred**: Speculative until Run 10 data is in. If DEF-28's
  unconditional XCCDF enrichment closes the gap, the dynamic version
  is unnecessary — pre-fetching is cheaper and simpler than detection-
  triggered enrichment. If DEF-28 closes *some* of the gap but
  leaves a residual category of failures the Worker keeps hitting,
  the dynamic verdict becomes the natural next architectural change.
- **Revisit when**: Run 10 data shows a residual scanner-gap pattern
  that XCCDF descriptions alone don't close — e.g., rules where the
  description is too vague to operationalize and the Worker needs
  the actual OVAL XPath instead. Then a "MISSING_INPUT" verdict
  with a `skill.enrich_for_rule(rule_id, deficit_kind)` hook would
  let the architecture progressively unblock individual rules
  instead of pre-fetching for every rule.
- **Pain signal**: After DEF-28 lands, `scanner_gap_detected`
  events that survive into ESCALATEs — rules where the Worker
  had the XCCDF description and *still* couldn't satisfy the
  scanner. That residual set is what DEF-30 would address.
- **Fix sketch**:
  1. New `FailureMode.MISSING_INPUT` enum value.
  2. Reflector prompt gains structured output schema where it
     can emit "the issue is that the Worker doesn't have X; the
     skill probably has Y available."
  3. Architect re-engagement verdict adds `ENRICH_AND_RETRY`
     option that calls a new `runtime.enrich_for_rule(rule_id,
     deficit) -> dict | None` skill hook.
  4. Worker's next apply_fix prompt includes whatever
     enrichment came back.
- **Context**: [journey/38.8](journal/journey/38.8-how-we-missed-the-descriptions.md)
  named this pattern as the structural lesson — "a reflexive
  system that can act on what its reflector says about itself
  is qualitatively different from one that can only retry."

### DEF-29 — STIG adopts the existing per-family reboot pattern from CVE

- **What**: A small subset of STIG rules (FIPS / kernel-crypto-state
  policy rules — `configure_crypto_policy`, `sysctl_crypto_fips_enabled`,
  `fips_custom_stig_sub_policy`, the `*_crypto_policy` family of sshd
  hardening rules) require a kernel reboot for the change to take
  effect. The current STIG skill doesn't reboot, so these rules
  attempt repeatedly, often break the system, then escalate. The CVE
  skill already solved this for advisories with per-family reboot
  batching (journey/36 design, journey/37 landing): group items by
  family, snapshot before each family, apply + reboot + verify, roll
  back the family snapshot on failure. The harness Protocol already
  supports it via `EvaluatorMetadata.deferrable_failure_modes` +
  `SkillRuntime.resolve_deferred()`.
- **Why deferred**: Sequenced after DEF-28. DEF-28's projected lift
  (~25-40 rules from the audit/banner/sshd scanner-gap chronic
  failures) is much larger than DEF-29's projected lift (~5-10 rules
  in the cryptography/FIPS subfamily). Doing both at once would
  confound attribution. Sequence: DEF-28 first, then assess which
  rules still escalate, then DEF-29 for the residual reboot-required
  set.
- **Revisit when**: DEF-28 lands and Run 11+ data is in. If a
  cluster of rules consistently escalates with reasoning like
  "requires reboot to take effect" or "FIPS not active in kernel,"
  DEF-29 ships.
- **Pain signal**: Reflector text repeatedly cites "reboot required"
  / "kernel must be in FIPS mode" / "change doesn't take effect
  until reboot" on the same handful of rules across multiple runs.
- **Fix sketch (skill-side, harness already supports it)**:
  1. `skills/stig-rhel9/runtime.py:StigEvaluator.metadata` adds
     `NEEDS_REBOOT` to `deferrable_failure_modes`.
  2. New evaluator step that detects the reboot-pending state:
     OpenSCAP rule check FAIL + the rule's category is
     "cryptography" or "kernel" + the Worker's script ran a
     known reboot-triggering command (`update-crypto-policies`,
     `fips-mode-setup`, `grubby --update-kernel`,
     `sysctl --system` for certain keys).
  3. `StigSkillRuntime.resolve_deferred` implementation that
     mirrors CVE's: group deferred items by reboot-family,
     `virsh snapshot-create` the VM, apply all family items in
     one batch, `virsh shutdown` + wait for boot + ssh probe,
     OpenSCAP re-evaluate each item, `virsh snapshot-revert` on
     family failure.
  4. Family ordering matches CVE's safest-first: SSH-policy
     before kernel-FIPS, etc.
- **Risk**: A bad reboot can wedge the VM. Mitigated by per-family
  snapshot rollback (the exact pattern CVE proved out). Worst case
  for STIG is the same as for CVE: family-level escalation, run
  continues, no orphaned state.
- **Demo narrative impact**: 12-hour Ralph that pauses to do 1-2
  strategic reboots is fine ("watch the agent batch reboot-required
  changes and resume"). 12-hour Ralph that hangs after a bad reboot
  is a demo killer. The per-family snapshot pattern is what makes
  the reboot acceptable as a story beat.
- **Context**: User question 2026-05-22 morning, journey/38.7
  finding that ~5-10 chronic failures are reboot-required (rest are
  scanner-gap → DEF-28). CVE's per-family architecture in
  journey/36, journey/37.

### DEF-28 — Worker doesn't have access to the OVAL/XCCDF rule check definition (the biggest available lift)

- **What**: STIG's evaluator runs `oscap xccdf eval` against the
  datastream at `/usr/share/xml/scap/ssg/content/ssg-rl9-ds.xml` —
  27 MB of XML that contains, for every rule, the authoritative
  description of what makes that rule pass: the exact file path,
  the exact syntax (`typeset -xr` vs `export`), the exact string
  the scanner expects in `/etc/issue`, the exact OVAL XPath. The
  Worker's apply_fix prompt currently includes the rule's *title*
  (e.g., "Set Account Expiration Following Inactivity") and the
  Architect's plan. It does **not** include the XCCDF rule
  description — the on-disk text that gives the answer.
- **Why deferred**: Surfaced 2026-05-22 as the largest finding of
  the four-run R6→R9 arc. Across 78 rules that failed in every
  single run (R6, R7, R8, R9), the Reflector consistently
  identified the "Scanner Gap" pattern — Worker satisfies the
  system (kernel loads the audit rule, `auditctl -l` confirms it,
  sshd is configured, banner file has text) but OpenSCAP's static
  file analysis is looking for an exact form the Worker is
  guessing at. The descriptions on disk literally contain the
  answer. The Worker has never read them.
- **Revisit when**: This should be Run 10's work, after DEF-03
  (per-tip credit) lands. The combination would deliver:
  DEF-03 fixes the credit-assignment consumer; DEF-28 gives
  Workers the input they've been guessing at. Together these
  are the structural changes the chronic-failure long tail
  has been waiting for.
- **Pain signal** (already firing): The "Scanner Gap" event in
  ralph.py logs 70+ events per run, and `architect_reengaged`
  with reason citing "evaluator continues to fail despite
  health checks passing" appears in nearly every escalated
  audit/banner/sshd rule's final reflection. The pattern is
  named in the data; the harness can't act on it because the
  Worker doesn't have the scanner's contract.
- **Fix sketch**:
  1. New tool in `gemma_forge/harness/tools/openscap.py`:
     `get_rule_description(rule_id: str) -> dict` returning
     `{title, description, oval_check_id, ocil_check_id,
     remediation_hint}` extracted via xmllint XPath against the
     datastream. Cache on first call per run.
  2. Skill-level extension: `stig-rhel9/runtime.py` exposes the
     tool to the Worker via the ADK FunctionTool wrapper, OR
     prompts/architect.md plans get enriched at the harness
     level with the description text for each rule the
     Architect selects.
  3. Prompt assembly change in `ralph.py`: add a new section
     `xccdf_rule_definition` to apply_fix prompts. It's a
     ~300-token-per-rule addition; tuning the context budget
     accordingly is part of the change.
  4. The OVAL definition itself is a separate, larger file
     (`ssg-rhel9-oval.xml`) — for a deeper version of this
     work, the Worker could get the actual OVAL XPath the
     scanner uses. Start with the description; add OVAL as
     follow-up if description alone doesn't close the gap.
- **Expected outcome**: Empirically, 7 of 8 sampled chronic
  failures in journey/38.7 have answers visible in the XCCDF
  description text. The fix isn't a smarter loop — it's the
  right input. Conservative projection: 30-50% of the 78
  chronic failures convert to remediated in Run 11+. Even at
  the low end that's +25 rules, ~10pp fix rate.
- **Context**: [`journey/38.7`](journal/journey/38.7-runs-8-and-9-what-the-data-said.md)
  is the source — the analysis that named the pattern after
  finding the Reflector had been quietly diagnosing it for
  months. The 27 MB datastream is already on the VM (it's what
  `oscap xccdf eval` reads); harness just needs to read from it
  too. No new infrastructure, no new dependencies.

### DEF-27 — Per-retrieval causal attribution (context-graph signal on tip_retrievals)

- **What**: The `stig.tip_retrievals` row records what was retrieved
  and what outcome followed, but not whether the retrieved tip's
  advice was actually used by the Worker. Without that causal
  attribution signal, credit-assignment in the dream pass and the
  retrieval ranker conflates two structurally different cases: tips
  that helped vs. tips that were merely present during success. The
  cryptography regression in Run 7 (journey/38.5) is the empirical
  witness: five tips advising approach X were retrieved during R6's
  successful attempt; R6's Worker used approach Y; outcomes marked
  all five as `outcome_value=1`. R7's Worker followed the (wrong)
  literal advice; the rule failed. The corpus had no signal to
  distinguish.
- **Why deferred**: Originally surfaced 2026-05-21 as the right
  engineering answer to the cryptography regression. Landing as
  part of the Run 8 pre-flight bundle alongside DEF-23, 24, 25,
  26. This entry exists to *name* the work as a coherent
  architectural change rather than letting it be hidden inside the
  DEF-26 graded-outcome work.
- **Revisit when**: This ships as part of Run 8 pre-flight. After
  Run 8 + Run 9 data, refine: tune the LLM-judge / embedding
  combination, decide whether per-skill judge prompts need to be
  more bespoke than the STIG default.
- **Pain signal**: Categories with long retrieval history regress
  on success rate while fresh-history categories hold (the exact
  Run 7 cryptography / logging / filesystem pattern). This is the
  "plausible-but-misleading tips have accumulated" signature.
- **Fix sketch**:
  1. Migration: add `tip_followed_llm BOOLEAN`,
     `tip_followed_emb DOUBLE PRECISION`,
     `tip_followed_computed_at TIMESTAMPTZ` to
     `stig.tip_retrievals` (and `cve.tip_retrievals` for parity).
  2. Dream pass extension: at end-of-run, iterate over the run's
     retrievals, fetch the corresponding attempt's `fix_script`
     from the JSONL, score against the tip text via both
     embedding cosine (`sentence-transformers/all-MiniLM-L6-v2`,
     already on deps) and LLM judge (batched 8-way concurrent
     against vLLM, low-temperature, fixed prompt). Write both
     scores back. Estimated 12-15 min added to dream pass for a
     full STIG run.
  3. Per-skill artifact: `skills/stig-rhel9/prompts/tip_follow_judge.md`
     — system prompt + few-shot examples. CVE gets its own when next
     CVE run lands.
  4. Retrieval ranker: include `tip_followed_*` in the weighted
     score so tips with low follow rate get downweighted.
  5. Dream-pass per-tip credit (closes DEF-03 cleanly): compute
     `helpful_when_followed_rate` per tip and use it for
     confidence adjustment.
- **Context**: Architectural reasoning in
  [`architecture/02`](journal/architecture/02-context-graphs-decision-provenance.md);
  empirical witness in
  [`journey/38.5`](journal/journey/38.5-the-cryptography-regression-postmortem.md);
  the broader theoretical frame in
  [`journey/38.6`](journal/journey/38.6-context-graphs-and-the-tip-causal-signal.md)
  and the original (now-vindicated) spark in
  [`journey/22`](journal/journey/22-context-graphs-and-the-memory-question.md).
  This is what the V2 memory architecture was always going to need
  once the corpus matured enough for lucky-neighbor outcomes to
  dominate the credit signal.

### DEF-26 — STIG tip outcome_value is binary; we throw away graded signal we already have

- **What**: `gemma_forge/harness/interfaces.py:OutcomeSignal` is
  designed graded (`value: float ∈ [0,1]`, `confidence: float ∈
  [0,1]`) — that's a deliberate V2 architecture decision so the
  same memory system can handle binary-deterministic (STIG, CVE),
  graded (test coverage), and judgment (LLM-rated) skills. For
  STIG, `outcome_signal_from_eval_result()` hardcodes
  `value = 1.0 if result.passed else 0.0`. That's correct in the
  narrow sense — OpenSCAP IS binary — but we collapse at least six
  distinct retrieval shapes onto two integer values:
  1. Tip retrieved on attempt 1 that won (gold) → 1.0
  2. Tip retrieved on attempt 5 that finally won (helped slowly) → 1.0
  3. Tip retrieved on failed attempt before later success → 0.0
  4. Tip retrieved on attempt that escalated (misled) → 0.0
  5. Tip retrieved and the Worker's response ignored its advice → 0.0
  6. Tip retrieved on a rule that never got resolved → 0.0
  Shapes 1+2 collapse to "helpful"; 3-6 collapse to "neutral."
  Result: when querying `tip_retrievals`, the "harmful" column
  always shows zero — we literally cannot represent "this tip
  misled" because nothing in the recorded signal carries that
  information.
- **Why deferred**: This pairs with DEF-03 (dream-pass uses
  category-level credit). DEF-03 is partly there *because*
  per-tip signals are too coarse to drive per-tip credit
  assignment. They're the same root issue: outcome signal is
  undersized. Fixing both at once is more coherent than fixing
  either alone.
- **Revisit when**: DEF-03 work begins. The "no harmful" column
  surfaces in a memory audit and the retrieval ranker can't
  answer "this tip misled before, downrank it" — that's the
  signal to ship this.
- **Pain signal**: A post-run audit shows a tip with
  `outcome_at_source_value > 0.5` whose retrieval-time
  `avg(outcome_value)` across many retrievals is 0 — i.e., the
  tip looked good when learned but never actually helps.
  Currently invisible to the retrieval scorer because the
  retrieval rows all read 0, indistinguishable from "tip helped
  another rule but wasn't relevant here."
- **Fix sketch**: Override `signal_for()` on the STIG Evaluator
  to read `attempt_number` and `failure_mode` from the eval
  context. Deterministic scoring function (NOT an LLM judge per
  "Non-determinism has a cost" — we want defensible math):
  ```
  if passed and attempt_number == 1:    value=1.0   # gold
  elif passed and attempt_number <= 3:  value=0.8   # solid
  elif passed:                          value=0.5   # helped slowly
  elif failure_mode == ESCALATED:       value=-0.3  # actively misled
  elif failure_mode == CLEAN_FAILURE:   value=0.0   # neutral
  elif failure_mode == HEALTH_FAILURE:  value=-0.2  # tip suggested unsafe action
  ```
  The exact numbers are open for tuning. The schema already
  stores `double precision` so no DDL change required.
- **Context**: 2026-05-21 mid-run memory audit. Smoking-gun
  query: `SELECT count(*) FROM stig.tip_retrievals WHERE
  outcome_value < 0` returns 0 across the entire 8,810-row
  history. Architecture intent docs:
  [`v2-architecture-plan.md`](drafts/v2-architecture-plan.md)
  §2.2 (Phase E outcome signal). Related: DEF-03 (category-level
  credit assignment that this richer signal would enable
  per-tip).

### DEF-25 — Surface MTP in the dashboard hardware card (next-run package)

- **What**: The 2026-05-20 run added Gemma 4 MTP speculative decoding
  (2.74× synthetic / ~1.8× real-workload throughput) and **nothing in
  the dashboard at `:3333` shows it**. Acceptance and effective
  tok/step are live on the vLLM `/metrics` endpoint and on the
  Grafana panel at `:3002`, but the ArchitecturePanel hardware card
  has no MTP tile. The "Gemma 4 going fast on edge hardware *because
  of MTP*" narrative therefore has no visceral demo surface — a
  reviewer watching the dashboard sees Gemma 4 generating tokens but
  no indication MTP exists.
- **Why deferred**: Discovered mid-flight during the 2026-05-20 STIG
  run. Wiring it up in three places (`run_logger.py`, `ralph.py`,
  and the UI) while the run is in progress isn't worth the risk; the
  Python harness has `run_logger` already imported so a mid-run edit
  wouldn't take effect anyway, and any other workaround (sidecar
  loggers, post-hoc JSONL backfill) compromises replay fidelity.
- **Revisit when**: At the start of the next run. This is a coherent
  package with DEF-23 (per-call `mtp` projection in JSONL) and
  DEF-24 (KV-cache sampling fix); land all three together so the
  next run's JSONL has full MTP fidelity for both live dashboards
  and replays.
- **Pain signal**: We give a live demo of the dashboard during a run
  and have to verbally explain "the speedup you're seeing is from
  MTP, which isn't shown on this panel."
- **Concrete changes** (post-run, sequence them in this order):
  1. **`gemma_forge/harness/run_logger.py`**: extend `_VLLM_CUM_NAMES`
     with the three `spec_decode_num_*` counters; in the `snap` dict
     construction, compute `mtp_acceptance = accepted/drafted`,
     `mtp_tokens_per_step = 1 + accepted/drafts`, and keep raw
     totals (`mtp_drafts_total`, `mtp_accepted_total`) for
     analysis. Same cumulative-counter pattern as the existing
     prefix-hit block. Cumulative is fine — at a 3+ hour horizon
     it's the same "asymptotically stable headline number" shape as
     prefix hit, and that's the right semantics here.
  2. **`gemma_forge/harness/ralph.py`**: DEF-23 one-liner —
     `"mtp": (event.custom_metadata or {}).get("mtp")` into the
     agent_response `data` projection so per-call MTP also reaches
     JSONL (independent path from the snapshot in vllm_state).
  3. **`web/ui/src/components/types.ts`**: extend `VllmState` with
     `mtp_acceptance?: number; mtp_tokens_per_step?: number;
     mtp_drafts_total?: number; mtp_accepted_total?: number`.
  4. **`web/ui/src/components/ArchitecturePanel.tsx`**: add a fourth
     column to the existing KV Cache / Queue / Prefix Hit row.
     Label: `MTP`. Value: `{Math.round(acc*100)}% · {tps.toFixed(2)}×/step`.
     Color `#EC4899` (distinct from the existing purple/green).
     Bar gauge driven by `acc * 100` like the others. Same graceful
     fallback as `prefix_hit_rate` (`!== undefined` guard) so the
     tile hides cleanly on replays of pre-fix runs (including this
     2026-05-20 run).
  5. **DEF-24 in the same batch**: background asyncio task in
     run_logger that snapshots `/metrics` every 2-5s into a rolling
     5s-max for `kv_cache_pct` and `running`. Emit those as the
     gauge values instead of the post-call-instantaneous snapshot
     so the dashboard's KV tile stops always showing 0%.
- **Context**: 2026-05-20 STIG run mid-flight observation. UI fields
  defined in [`web/ui/src/components/types.ts:33-35`](https://github.com/kenrollins/gemma-forge/blob/main/web/ui/src/components/types.ts#L33-L35);
  hardware card layout in
  [`web/ui/src/components/ArchitecturePanel.tsx:130-152`](https://github.com/kenrollins/gemma-forge/blob/main/web/ui/src/components/ArchitecturePanel.tsx#L130-L152).
  Note that `web/ui/AGENTS.md` warns that this Next.js has breaking
  changes vs training data — read `node_modules/next/dist/docs/`
  before touching component code.

### DEF-22 — Two harness entry points with diverging observability — RESOLVED 2026-07-07

- **RESOLUTION (2026-07-07, Fable review)**: `loop.py` deleted and
  `AUDITOR_INSTRUCTION` removed from `agents.py`. Confirmed dead by
  `git grep` (no importer of `harness.loop`; `AUDITOR_INSTRUCTION`
  referenced only inside `loop.py`) with tests untouched. `ralph.py` is
  now the sole harness path, dissolving the "which one is the harness?"
  ambiguity. Warrants a one-paragraph ADR ("ralph.py is the single
  harness; the legacy Auditor-based loop is retired") — see
  `docs/fable-review/02-architecture-assessment.md`. Original entry
  retained below for provenance.

- **What**: `gemma_forge/harness/ralph.py` is the active entry point
  (`forge run` invokes it; routes every LLM call through
  `models/vllm_llm.py:VllmLlm.generate_content_async`). A second runnable
  entry, `gemma_forge/harness/loop.py`, still exists with its own
  `_chat` helper that calls `openai.AsyncOpenAI.chat.completions.create`
  directly. Nothing imports `loop.py` and no tests touch it, but
  `python -m gemma_forge.harness.loop` is documented in its module
  docstring as a runnable harness. After the 2026-05-20 MTP
  instrumentation, the two paths now have meaningfully different
  observability: ralph.py captures per-call `mtp.acceptance` /
  `mtp.tokens_per_step` on each span and in the run JSONL, loop.py does
  not.
- **Why deferred**: Picking between "consolidate to one harness path"
  and "keep both as documented siblings" is an ADR-level architectural
  call, not a 15-minute decision while kicking off a run. Adding MTP
  capture to `loop.py:_chat` would mask the divergence without
  resolving it. Documentation of the gap is the right action today.
- **Revisit when**: Anyone tries to reproduce a ralph.py run using
  `python -m gemma_forge.harness.loop` and is confused by the missing
  MTP fields in the run JSONL. Or: a refactor touches harness logic in
  one place and the other silently drifts.
- **Pain signal**: A bug report or analysis that conflates the two
  paths ("the run JSONL doesn't have MTP data" turns out to be "you ran
  loop.py, not ralph.py"). Two paths still answering the question
  "which one is the harness?" with "both" is the signal that an ADR
  needs to pick.
- **Context**: Discovered 2026-05-20 while wiring per-call MTP
  instrumentation into `vllm_llm.py` for the post-MTP STIG run. Comment
  at both LLM call sites already points at
  [`gotchas/mtp-streaming-usage.md`](journal/gotchas/mtp-streaming-usage.md).

### DEF-14 — Harness as training-data factory (fine-tuning pipeline)

- **What**: Every run produces structured (context, action, outcome)
  tuples with deterministic outcome labels — this is, by construction,
  a fine-tuning corpus. A full design sits in
  [`futures/harness-as-training-data-factory.md`](journal/futures/harness-as-training-data-factory.md),
  covering both skill-specific fine-tuning (teach a model STIG) and
  architecture-pattern fine-tuning (teach a model to act in the
  Architect / Worker / Auditor shape).
- **Why deferred**: V2 schema (per-tip outcomes, per-rule credit,
  prompt-time lesson IDs) isn't stable yet. Fine-tuning on a moving
  schema produces a model that fights the next schema revision.
  Corpus size is also marginal — a handful of runs isn't enough data
  to move a 4B/30B model meaningfully.
- **Revisit when**: V2 schema holds steady across three consecutive
  runs, AND we have at least ~20 runs' worth of (context, action,
  outcome) data in Postgres.
- **Pain signal**: We keep hand-crafting prompts to compensate for the
  base model's blind spots in a specific skill domain, and the prompt
  library grows faster than the skill manifest. At that point, the
  fine-tune is cheaper than continuing to patch prompts.
- **Context**: [futures/harness-as-training-data-factory.md](journal/futures/harness-as-training-data-factory.md)
  (full design with phases F1–F4).

---

## Skill stubs — scaffolded, awaiting first real use

These are placeholder skill directories with `skill.yaml` pointing at
STIG's tool names (`run_stig_scan`, `apply_fix`, `check_health`) with
`TODO: replace` comments. They're not broken — the harness ignores them
because they're not selected. They're here so that when we activate one,
we know it needs tool implementations, not just a schema swap.

- [`skills/log-triage/`](../skills/log-triage/) — needs `pull_logs`, `search_logs`, `run_query`, `validate_finding`
- [`skills/network-reconfig/`](../skills/network-reconfig/) — needs `diagnose_network` + siblings
- [`skills/crypto-recovery/`](../skills/crypto-recovery/) — needs `diagnose_crypto` + siblings
- [`skills/cve-response/`](../skills/cve-response/) — needs `scan_cves` + siblings
- [`skills/service-recovery/`](../skills/service-recovery/) — needs `diagnose_services` + siblings
- [`skills/rotate-ssh-keys/`](../skills/rotate-ssh-keys/) — scaffolded, full tool list TBD

Activating any of them is a phase of work in its own right; pick the
one that advances the "skill-agnostic harness" narrative most (CVE
response is the current favorite because reboot-required cascades test
DEF-02 in a fresh context).
