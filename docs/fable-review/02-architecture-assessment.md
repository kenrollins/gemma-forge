# 02 — Architecture assessment (Fable review, 2026-07-07)

Reports and plans, not edits. The centerpiece is the `run_ralph` decomposition plan (§1); it is
written so a coding model with no session context can execute it blind, one landable step at a time.
Then: the clutch/task_graph verdict (§2), memory-subsystem coherence (§3), and the ADRs this review
implies (§4).

Anchors reference `gemma_forge/harness/ralph.py` at review HEAD (after commits a77f6a3, 51bee07,
74fa8ff). Line numbers drift as steps land; each step re-anchors by symbol, not line.

---

## 1. `run_ralph` decomposition plan (F-02)

### 1.1 The problem, precisely

`run_ralph` is a single ~1,930-line `async def`. It is not merely long — it interleaves **eight
distinct responsibilities** in one lexical scope sharing ~30 mutable locals (`state`, `graph`,
`mem_store`, `tip_writer`, `run_log`, `clutch`, `skill_schema`, `mem_run_id`, the loop-config ints,
`session_service`, the three agents, `work_noun`, …). Nothing inside the loop is unit-testable: the
15 test files exercise the *module-level* helpers (`assemble_prompt`, `detect_plateau`,
`parse_architect_verdict`, `match_rule_in_response`, `RunState`) and the *skill runtimes*, never the
loop body. Every feature since v3 (deferred verification, DEF-27 attempt-id backfill, success-mode
Reflector, tip-retirement catch-up) landed as another inline block, because there was no seam to
extend. That is the structural risk: the only way to change loop behavior is to edit the god
function, and the only way to test a change is a full live run against a VM + vLLM + Postgres.

### 1.2 Design principle for the split

**Do not** try to make the loop "clean" in one pass. Extract **leaf-first**: pull out units that
(a) have a nameable single responsibility, (b) take explicit inputs and return explicit outputs, and
(c) can get a unit test the moment they're extracted. Each extraction is a pure cut-and-move plus a
call — reviewable in a minute, revertible in isolation, and green under the existing suite before the
next one starts. The god function shrinks monotonically; at no point is there a "big bang" rewrite.

The unifying device is a **`LoopContext`** dataclass that bundles the run-scoped collaborators, so
extracted functions take `ctx` + a few locals instead of 30 positional args. This is the single
enabling refactor (Step 1); everything else hangs off it.

### 1.3 Target module layout

```
gemma_forge/harness/
  ralph.py            # run_ralph() shrinks to an orchestrator: build ctx, run phases. ~250 LOC.
  loop_context.py     # LoopContext dataclass (run-scoped collaborators + config) + factory.
  hydration.py        # cross-run memory hydration + tip-retirement catch-up (read-only startup).
  worker_prompt.py    # assemble the Worker's user message (the 8 prioritized sections).
  triage.py           # evaluation-triage decision: given EvalResult → an action enum + payload.
  reflection.py       # failure-reflection + success-reflection Reflector calls + memory writes.
  reengagement.py     # architect re-engagement decision (already ~half-extracted via parse_*).
  persistence.py      # per-rule end-of-loop persistence (attempts, lessons, retrieval backfill).
  deferred.py         # post-loop deferred-verification resolution phase.
  rule_runner.py      # the inner while-loop for ONE rule → a RuleOutcome. Orchestrates the above.
```

`_persist_reflector_tips` (currently a closure) moves to `reflection.py` as a function taking
`ctx`. `_run_auto_consolidation` already lives at module level — leave it.

### 1.4 The `LoopContext` (Step 1 — enabling)

```python
# loop_context.py
@dataclass
class LoopContext:
    # Skill + runtime
    skill: Skill
    runtime: SkillRuntime
    skill_schema: str
    work_noun: str
    ordering_constraints: list[OrderingConstraint]
    # Agents + session
    architect: Agent
    worker: Agent
    reflector: Agent
    session_service: InMemorySessionService
    # Persistence + telemetry
    mem_store: PostgresMemoryStore
    tip_writer: TipWriter
    mem_run_id: str
    run_log: RunLogger
    # Loop config (unpacked from harness_cfg["loop"])
    cfg: LoopConfig            # a small frozen dataclass: max_outer, max_retries,
                              # max_rules, max_wall_time_per_rule_s, arch_reengage_every_n,
                              # arch_reengage_on_plateau, scanner_gap_threshold
    run_start_wall: float
```

Factory `build_loop_context(harness_cfg, models_cfg, skill_name) -> LoopContext` owns today's lines
~880-997 (config load, skill/runtime build, agent construction, mem-store/tip-writer init). It is
directly unit-testable with a fake skill + in-memory mem_store (the test suite already builds these
in `test_memory_and_clutch.py`).

**Landing test:** after Step 1, `run_ralph` calls `ctx = build_loop_context(...)` then continues
inline using `ctx.*`. Behavior identical; suite green. This is the only "big" mechanical edit and it
is pure plumbing.

### 1.5 Extraction steps (each independently landable, in order)

Each step: (i) move code into the new module as a function taking `ctx` + named locals; (ii) replace
the inline block with a call; (iii) add a focused unit test; (iv) run `pytest -m "not slow"`, mypy,
ruff — all green — and commit. Ordered so earlier steps de-risk later ones.

| Step | Module.fn | Owns (current anchor) | Signature | Test |
|---|---|---|---|---|
| 1 | `loop_context.build_loop_context` | ~880-997 config/skill/agents/store | `(harness_cfg, models_cfg, skill_name) -> LoopContext` | builds ctx from a fake skill; asserts fields |
| 2 | `hydration.hydrate_cross_run` | ~1165-1308 (bans, lessons, cat-stats, tip-retirement catch-up) | `(ctx, state) -> HydrationReport` | fake mem_store returns bans/lessons → asserts state.semantic populated + events emitted |
| 3 | `worker_prompt.assemble_worker_message` | ~1516-1724 (8 sections + retrieval logging) | `(ctx, state, selected, work_item, attempt, arch_resp, rule_elapsed) -> (str, dict, RetrievalHandles)` | table-driven: assert section inclusion/ordering under budget; assert `Fix this {work_noun}` |
| 4 | `triage.classify_evaluation` | ~1793-1879 (evaluator_gap, deferred, pass/fail routing) | `(ctx, eval_result, triage_state, item) -> TriageDecision` | enum cases: PASS, DEFER, SCANNER_GAP, CLEAN_FAIL |
| 5 | `reflection.run_failure_reflection` + `run_success_reflection` + `persist_reflector_tips` | ~1965-2038 (success) + ~2163-2314 (failure) + closure 1000-1070 | `(ctx, state, selected, ...) -> ReflectionResult` | fake Reflector output → asserts BANNED/tips parsed, memory writes called |
| 6 | `reengagement.decide_reengagement` | ~2316-2446 | `(ctx, state, triage_state, episodic, attempt, ...) -> ReengageDecision` | reuses `parse_architect_verdict`; asserts CONTINUE/PIVOT/ESCALATE routing |
| 7 | `persistence.persist_rule_outcome` | ~2453-2578 (escalation record, attempt save + retrieval backfill, lessons, rule_complete) | `(ctx, state, selected, outcome, episodic, retrievals_by_attempt) -> None` | fake mem_store; assert save_attempt called per episodic entry, backfill wired |
| 8 | `deferred.resolve_deferred_phase` | ~2580-2744 | `(ctx, state) -> None` | fake runtime.resolve_deferred returns outcomes → asserts remediated/escalated routing + F-14 fix |
| 9 | `rule_runner.run_one_rule` | the inner `while True` (~1474-2451) | `(ctx, state, selected, graph, outer_iter) -> RuleOutcome` | integration-lite: fakes worker/eval, asserts escalation reasons + attempts_completed (F-08) |

After Step 9, `run_ralph` is an orchestrator:

```python
async def run_ralph(config_path=..., skill_name=None):
    ctx = build_loop_context(load_cfg(config_path), load_models_cfg(), skill_name)
    state = RunState()
    emit_skill_manifest(ctx, state)
    await preflight_checkpoints(ctx)                     # ~1113-1129
    await scan_and_seed(ctx, state, graph)               # ~1131-1163
    hydrate_cross_run(ctx, state)                         # Step 2
    clutch = init_clutch(ctx)                             # ~1310-1319 (or deleted — see §2)
    for outer_iter in range(1, ctx.cfg.max_outer + 1):
        if done(state, ctx): break
        selected = select_rule(ctx, state, graph, outer_iter)   # arch turn + match_rule_in_response
        if selected is None: continue                    # SKIP handled inside
        outcome = await run_one_rule(ctx, state, selected, graph, outer_iter)   # Step 9
        persist_rule_outcome(ctx, state, selected, outcome, ...)                # Step 7
    await resolve_deferred_phase(ctx, state)             # Step 8
    finalize_and_consolidate(ctx, state)                 # ~2746-2806 + _run_auto_consolidation
```

Target: `ralph.py` ≲ 300 LOC; the largest new module (`rule_runner.py` or `worker_prompt.py`) ≲ 300.

### 1.6 Why this order is safe

- Steps 1-2 touch **startup** code that runs once, before the loop — a bug surfaces immediately on the
  next smoke run, not deep in a rule.
- Steps 3-6 are **leaves** the loop calls; each returns a value the loop already computes inline, so
  the diff is "assign from a call instead of computing inline." No control-flow change.
- Step 7-8 are **post-processing** phases with clear inputs (`state`) and no return.
- Step 9 (the inner loop) comes **last**, after all its callees are already extracted and tested —
  so the biggest cut is also the best-scaffolded.
- Fold the queued small correctness fixes into the step that owns their code: **F-08** (attempt
  undercount) into Step 9; **F-14** (deferred work_items update) into Step 8; **F-22** (silent
  suppress at 1858 / eval-crash→HEALTH_FAILURE) into Step 4/9. Doing them during extraction means
  they land with a test instead of as blind edits to the god function.

### 1.7 Risks & mitigations

- **Risk:** an extracted function silently drops a `run_log.log(...)` event the frontend depends on.
  **Mitigation:** the JSONL event schema is the contract; diff the emitted event types before/after
  each step by running one skill against a stub runtime and comparing `event_type` sets.
- **Risk:** closure `_persist_reflector_tips` captures `tips_added_count` (nonlocal). **Mitigation:**
  move the counter onto `ctx` (or return a delta); Step 5's test pins the count.
- **Risk:** mutable `state.failing_rules` reassignment (`state.failing_rules = [r for r ...]`) inside
  extracted functions. **Mitigation:** functions take `state` and mutate it in place exactly as today
  — no ownership change — verified by the state-transition tests.

---

## 2. Aspirational parallelism verdict: clutch + task_graph (F-20)

**Verdict: DELETE the parallel-scheduling surface; KEEP the difficulty telemetry. Then wire real
parallelism later as a first-class, tested feature — not by reviving dead code.**

### 2.1 What is actually dead

`Clutch.select_batch`, `Clutch.recommend_workers`, and `TaskGraph.get_ready_items` (plus the
resource-conflict machinery: `WorkItem.resources`/`depends_on` propagation, `get_active_resources`)
are called **only from tests**. `run_ralph` calls `clutch.initialize()` + `clutch.snapshot()` for
the `clutch_initialized` telemetry event and then runs strictly serial. ~475 LOC of polished infra
that no run exercises. It encodes unvalidated assumptions (e.g. `select_batch` sorts ready items by
`success_rate` and caps by category difficulty) that will bit-rot.

### 2.2 Why delete rather than wire-in-place

Wiring `select_batch` into the current loop is **not** a small change and the existing code is the
wrong shape for it:
- The entire inner loop assumes **one** `selected` rule, one `rule_start_wall`, one `episodic`, one
  checkpoint `progress` snapshot. Parallel workers mutating one VM through one checkpoint namespace
  is unsafe: two concurrent `apply_fix` → one `evaluate` → one `restore("progress")` will corrupt
  each other's state. The checkpoint model (single `baseline`/`progress` pair) is inherently serial.
- True parallelism needs per-worker checkpoint isolation (separate VM clones or per-item snapshots),
  conflict-aware batching (the `resources` field), and a rewritten triage that attributes an
  evaluation to the right worker. That is a **design project**, not a wiring task.

So reviving `select_batch` today would produce either (a) fake parallelism (batch of 1) that adds
complexity for nothing, or (b) real parallelism on an unsafe checkpoint model.

### 2.3 Concrete recommendation

1. **Now (S):** delete `Clutch.select_batch`, `Clutch.recommend_workers`, `TaskGraph.get_ready_items`
   + resource-conflict helpers, and their tests. Keep `Clutch.initialize`/`snapshot` and the
   `CategoryStats` read — the difficulty model is a genuine, cheap telemetry signal the dashboard
   uses. Rename the residue to something honest (e.g. `DifficultyModel`) so no reader thinks the
   harness parallelizes. Keep `WorkItem.resources`/`depends_on` on the interface (they're declared
   data, cheap, and the *future* design needs them) but document them as "reserved for parallel
   execution, not yet consumed."
2. **Later (L, ADR-gated):** if parallelism is a demo goal, design it properly: per-item checkpoint
   isolation, `asyncio.gather` over a conflict-free batch from a *rebuilt* readiness query, and
   evaluation attribution. That earns an ADR and its own test suite.

**Risk of deleting:** if the whitepaper narrative currently claims adaptive parallelism, deleting
makes the code honest but the narrative must be corrected too (a feature, not a lie). **Risk of
keeping:** every future reader re-discovers it's dead (this review is the second time it's been
flagged). Delete wins.

Warrants **ADR-00NN: "The harness is serial by design (v5); the clutch is a difficulty model, not a
scheduler."**

---

## 3. Memory subsystem coherence

The memory system is the most conceptually tangled area — three write paths, two read paths, a V1/V2
overlap that was supposed to end "after Run 5," and a consolidation engine hardcoded to STIG. The
findings (F-04, F-05, F-07, F-09, F-12, F-13, F-14, F-16, F-19, F-21) are symptoms of one root
cause: **the V1→V2 migration was never finished, so both systems run in parallel and neither owns the
truth.**

### 3.1 The two Reflector→memory paths (F-05) — reconcile to one

Today one Reflector response is parsed **twice**:
- **V1 line-scrape** (`ralph.py` failure branch): `BANNED:`/`PREFERRED:`/`LESSON:`/`DISTILLED:` →
  mutate `state.semantic` + `save_lesson` → `lessons_current` → read back by `load_lessons`
  (`category_lessons` prompt section).
- **V2 structured**: `parse_tips_json` → `TipWriter` → `tips` table → read back by
  `assemble_tips_for_rule` (`similar_rule_tips` prompt section).

The Worker prompt therefore carries *three* overlapping memory sections (`semantic_memory`,
`category_lessons`, `similar_rule_tips`) sourced from the same Reflector text. The "V1 goes away
after Run 5" comment (retrieval.py:1629-ish) is stale — the project is at Run 11+.

**Recommendation (root-cause, not line-fix):**
- Make **V2 tips the single source of truth** for cross-run knowledge. The Reflector prompt keeps
  emitting `TIPS_JSON` only; drop the `BANNED:/PREFERRED:/LESSON:/DISTILLED:` request.
- `BANNED` patterns are the one thing V2 tips don't model (they're *enforcement*, not *advice*):
  give them a typed home — a `tip_type="ban"` with the regex in a structured field, or a dedicated
  `bans` table write from the structured parse. `SemanticMemory.banned_patterns` stays as the in-run
  enforcement cache, hydrated from that typed store, not from line-scraping.
- `DISTILLED` becomes the episodic compact lesson (in-run only, not cross-run) — it already is.
- Retire the V1 `load_lessons`/`save_lesson`/`lessons_current` **read** path from prompt assembly
  once a comparison run confirms V2 tips cover it. Keep `lessons_current` as the dream pass's
  projection target only if the dream pass is rebased onto tips (below); otherwise drop it.
- This dissolves F-07 (50-vs-5 credit) and F-09 (success saves failure lesson) because the V1
  weight-update path they live in goes away — credit assignment becomes the dream pass's job alone.

### 3.2 Winning attempts never persisted (F-04) — the highest-value memory bug

`episodic.attempts` is appended only on failure; the persistence loop hardcodes `eval_passed=False`.
So the `attempts` table — and the Worker's "CROSS-RUN HISTORY" prompt — contains only failures. **A
rule solved in run N shows the Worker only its failure trail in run N+1.** The `[PASSED]` render
branch is dead. Fix: append a success entry in the success branch and persist real per-attempt
outcomes. This is also the best **journal** story in the review ("the memory system remembered every
way we failed and none of the ways we won").

### 3.3 The truncation→K=5 hack (F-16) — root cause is not the truncation

The seed framed this as "500-char `approach` truncation forces the K=5 positional hack." Reading the
code: the fix_scripts for tip-follow scoring come from **JSONL**, not `attempts.approach`, precisely
*because* `approach` is truncated — that part is intentional and fine. The actual root cause of the
K=5 positional bucketing (`inferred_attempt = idx // 5`) is that `_attach_fix_scripts` **ignores
`tip_retrievals.attempt_id`**, which DEF-27 now populates. Fix: consume `attempt_id` (join
`attempts.attempt_num`) and keep the K-bucket only as the pre-DEF-27 NULL fallback. Independent of
truncation.

### 3.4 The dream pass is hardcoded to STIG (F-12/F-13) — architecture issue, not a line fix

`dream/pass_.py` takes a `skill` param but `compute_category_credits` /
`rebuild_lessons_projection` / the idempotency guard all `SET search_path TO stig` unconditionally
and open their own `psycopg.connect(forge_admin)` instead of the `db.py` pool. For any non-STIG
skill the dream pass reads and writes the **wrong schema**. The architecture fix is one move that
dissolves both findings: **route the dream pass through `get_pool(f"forge_{schema}")`.** The pooled
per-skill role has its `search_path` pinned at bootstrap, so the manual `SET search_path` (and its
hardcoded `stig`) simply disappears, and the admin-role over-privilege goes with it. Replace the
`skill_dir_map = {"stig":..., "cve":...}` hardcode with `find_skill_dir_by_schema` (already used by
ralph's eviction path). This is the single clearest instance of "skill-specific logic leaked into
the general engine" in the codebase.

### 3.5 Deferred items are invisible to learning (F-14)

Deferred-then-resolved items keep their `work_items.outcome = "deferred"` forever — the resolution
phase never calls `save_item_outcome` to promote them to `completed`/`escalated`. Since
`get_category_stats` and the dream pass count only `completed`/`escalated`, **CVE's primary outcome
path produces zero cross-run learning.** One `save_item_outcome` call in the resolution loop (the
upsert already exists) fixes it.

### 3.6 Sequenced memory remediation (for the handoff)

1. F-12/F-13 dream-pass pooling+schema (P0 — corrupts data today for non-STIG).
2. F-14 deferred `work_items` promotion (P1 — CVE can't learn).
3. F-04 persist winning attempts (P1 — the memory only remembers failures).
4. F-05/F-07/F-09 V1→V2 reconciliation (P1 — one source of truth; retire V1 read path).
5. F-16 consume `attempt_id` (P2 — attribution accuracy).
6. F-19 dream fallback re-targeting (P3 — fixed largely by F-14).
7. F-21 docstrings + make `skill` a required arg (P3 — removes the "default to stig" trap that
   enabled F-12's class of bug).

Warrants **ADR-00NN: "V2 tips are the single cross-run memory source; V1 lessons_current is retired
(or demoted to the dream projection only)."**

---

## 4. ADRs this review implies (named, not written — per mission + memory `feedback_document_decisions`)

- **ADR: ralph.py is the sole harness.** Records the loop.py deletion (F-18); resolves deferred.md
  DEF-22. Cheap and clearly right — a good candidate to actually write.
- **ADR: the harness is serial by design (v5); the clutch is a difficulty model, not a scheduler.**
  Records the F-20 delete decision and the conditions under which real parallelism would be designed.
- **ADR: V2 tips are the single cross-run memory source; V1 lessons_current is retired.** Records the
  F-05/F-07/F-09 reconciliation and the dream-pass rebasing.
- **ADR: skill-scoped DB access goes through the pooled per-skill role; no module SETs search_path or
  uses forge_admin for skill data.** Records the F-12/F-13 fix as a standing rule so the next skill
  doesn't reintroduce a hardcoded schema.

---

## 5. Note on the "good core" (do not disturb)

`interfaces.py` (5 Protocols + OutcomeSignal/EvalResult/DeferredItemOutcome) is the well-designed
seam and the decomposition plan above builds **on** it, not around it. The LLM-vs-deterministic split
is crisp there: models decide *which/what/why*, the harness owns retry/validation/revert/triage/
termination, and the Evaluator is deterministic. The decomposition must preserve that split — every
extracted unit stays on the same side of the line it's on today. The one place the line is muddy is
the two Reflector string-scrape paths (§3.1), and the recommendation moves it toward the structured
contract, never toward more LLM parsing.
