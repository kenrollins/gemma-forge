# 04 — Handoff queue (Fable review, 2026-07-07)

An ordered, dependency-aware action queue for a coding model with **zero context from the Fable
session**. Work top-to-bottom; respect `Depends on`. Every entry traces to a finding in
`01-code-findings.md` (F-NN) or an architecture section in `02-architecture-assessment.md`.

**Environment note for whoever runs the tests:** activate `.venv/` first (`source
.venv/bin/activate`). Live-DB tests read `PG_HOST` from `.env`, which at review time held a **stale
container IP** (172.21.0.4; the supabase-db container was actually 172.21.0.12 on `supabase_default`).
If DB tests hang ~30s each, fix `.env`'s `PG_HOST` or run `PG_HOST=<current-ip> pytest ...`. Baseline
at handoff: **218 passed / 28 deselected (slow), mypy 45 files clean, ruff clean.**

---

## DONE (applied on branch `fable/review-2026-07-07` — shown so you see current state)

- **H-00a — Skill-agnostic Worker prompt + dead-code cleanup** `[P1][S]` — commit `a77f6a3`.
  Worker message uses `skill.manifest.ui.work_item` not literal "STIG rule"; removed the eager dead
  `categorize_rule(...)` default and a discarded `time.time()`. Source: F-01, F-06(1), F-11.
- **H-00b — Boundary-aware Architect→rule routing** `[P0][S]` — commit `51bee07`.
  `match_rule_in_response` helper (longest-id-first, `(?![\w-])` boundary, title fallback) + 9 tests;
  wired into selection and SKIP. Source: F-03.
- **H-00c — Delete dead `loop.py` + `AUDITOR_INSTRUCTION`** `[P2][S]` — commit `74fa8ff`.
  DEF-22 marked resolved. Source: F-18.
- **H-02 — Promote deferred items' `work_items` outcome after resolution** `[P1][S]` — commit
  `1448fda`. All three deferred-phase paths (resolved / resolve-raised / no-outcome) now call
  `save_item_outcome` to upsert the "deferred" row to completed/escalated in place; apply-phase
  wall_time preserved on the envelope. New DB test proves in-place promotion. **Static + fast-suite
  verified; live CVE-run acceptance still pending** (VM+Vuls+Postgres). Source: F-14.
- **H-03 — Persist winning attempts; unbreak the dead `[PASSED]` branch** `[P1][M]` — commit
  `4ebddf4`. Success branch appends a winning `eval_passed=True` episodic entry; persistence loop
  writes the real per-attempt outcome (not hardcoded False); the `time_left<=60` path now records the
  final failed attempt instead of dropping it. Incidentally fixes F-09 (success-lesson block now
  saves the success lesson). New DB test proves a passed attempt round-trips. **Static + fast-suite
  verified (220 passed); live-run acceptance (a `[PASSED]` line in the next run's prompt) pending.**
  Source: F-04 (+F-09 incidental).
- **H-08 — Relocate STIG policy (`categorize_rule`, `ALWAYS_BANNED`) out of the harness** `[P1][M]` —
  commits `32b775d` (categorize_rule deleted from harness; tests → `tests/test_stig_categorize.py`)
  + `cc799cc` (`ALWAYS_BANNED` → skill-declared `safety_bans`: new SkillManifest field, SemanticMemory
  instance field seeded from the manifest, declared in stig-rhel9 + cve-response). Harness grep-clean
  of SCAP categorization and ban regexes. **Discovery:** `SemanticMemory.validate_script` has **no
  caller** — a pre-existing latent safety gate; parameterized but not wired (see new **H-16**).
  Fully verified (226 passed, mypy/ruff clean). Source: F-06.
- **H-01 — Route the dream pass through the pooled per-skill role (P0)** `[P0][M]` — commit `124d331`.
  All DB access in `dream/pass_.py` now goes through `get_pool(f"forge_{schema}")` (search_path pinned
  by the role); every `SET search_path TO stig`, `forge_admin`, `psycopg.connect`, and the duplicate
  `_pg_conninfo`/`_load_env` are gone; `compute_category_credits`/`rebuild_lessons_projection`/
  `_resolve_jsonl_path` take a `skill` param; the hardcoded skill-dir map → `find_skill_dir_by_schema`.
  Privilege-safe (verified against migration GRANTs; same pattern eviction.py uses). **Static-only:
  236 passed, mypy/ruff clean, new no-DB wiring test; behavioral acceptance (a CVE run updates
  `cve.*`, not `stig.*`) still requires a live CVE run — VM+Vuls+Postgres+Neo4j.** Source: F-12, F-13.
  **✅ BEHAVIORALLY VERIFIED 2026-07-09** (CVE run `cdf0888b-3ab`): the CVE run's dream pass logged
  `skill=cve … 115 Postgres lessons_current rows updated` — it wrote to `cve.lessons_current`, NOT
  `stig`. Independently, the per-skill role enforces it: a query of `stig.*` via the `forge_cve` role
  returns `permission denied for schema stig`, so the bug class is now privilege-blocked, not merely
  avoided. (That CVE run's *remediation* data was invalid — VM baseline clock was 46 days stale, so
  every `dnf` upgrade hit `Curl error 60`; the run was cleaned from `cve.*`. See H-17.)

### Opus follow-on session (2026-07-07) — contained fixes

- **H-04 — Deterministic tip-candidate ordering** `[P2][S]` — commit `d3683e2`. `ORDER BY id DESC`
  before `LIMIT` in `assemble_tips_for_rule` so which tips survive the cap is deterministic. Source: F-10.
- **H-06 — Exact-attempt tip-follow attribution** `[P2][S]` — commit `ade3a03`.
  `_fetch_unscored_retrievals` selects `tr.attempt_id` + joins `attempts.attempt_num` (via the pooled
  role); `_attach_fix_scripts` uses the exact attempt, `idx//K` only as the NULL-`attempt_id` fallback.
  +2 unit tests. Source: F-16.
- **H-10 — Delete the dead parallel-scheduling surface** `[P1][S]` — commit `0934aa8`.
  `Clutch.select_batch`/`recommend_workers`, `TaskGraph.get_ready_items`/`get_active_resources`, the
  unused `_resource_map` + their tests deleted (confirmed no loop callers). Kept `Clutch.initialize`/
  `snapshot` (documented as a difficulty model) and the TaskGraph lifecycle surface; dependency tests
  rewritten to assert on `node.state`. Still warrants the ADR. Source: F-20.
- **H-11 — Harden `_tools_to_functions`** `[P2][M]` — commit `ee402f1`. `list[...]`→array,
  `Optional/Union` unwrap, `Args:`-block-only description parsing. Verified ADK `_get_declaration` and
  pydantic `TypeAdapter` both regress the real tools; kept a controlled hand-parser (`apply_fix`
  schema byte-identical). +8 pure tests. Source: F-17.
- **H-14 — Cut the `rotate-ssh-keys` stub** `[P3][S]` — commit `e01dda9`. Source: skill §4.
- **H-15 — Schema docstring hygiene (partial)** `[P3][S]` — commit `1f46968`. Fixed the
  self-contradicting `memory_store` header (`per skill, in stig.*` → `<skill>.*`). **Not done:** the
  broader docstring sweep + making `skill` a required arg (drop `="stig"` defaults) — left for the
  focused effort (best after H-05). Source: F-15/F-21.
- **Env:** stale `.env` `PG_HOST` (`172.21.0.4` → `172.21.0.12`, current supabase-db IP) fixed so live
  tests/runs connect; backup at `.env.bak-prefable`.

**Reclassified:** **H-16** (wire `validate_script`) is **not** a contained fix — the Worker's
`fix_script` executes inside the skill's module-level `apply_fix` tool (the harness never sees it
pre-execution) and the skill `safety_bans` aren't threaded there. Wiring a real blocking gate is a
tool-execution-boundary design change (effort M) + a live behavior change; **moved to the focused
effort** below, alongside the god-function work.

**Still open after this session** (the focused-effort bucket — do NOT rush before a run):
H-05 (reconcile Reflector paths; ADR + comparison run), **H-07 + H-09** (fold into H-12 per §1 so they
land with tests), H-10's ADR, H-11 is done, **H-12** (the `run_ralph` decomposition), H-13 (finish
detection-tuning), H-15 remainder, **H-16** (validate_script gate).

---

## TODO (ordered by value/effort, dependencies respected)

### H-01 — Route the dream pass through the pooled per-skill role (fixes hardcoded `stig`)  [P0][effort M]  — ✅ DONE (commit `124d331`; see DONE block. Static-only; live CVE-run acceptance pending.)
- **Do:** In `gemma_forge/dream/pass_.py`, replace every `psycopg.connect(_pg_conninfo("forge_admin"))`
  + manual `SET search_path TO stig` with `get_pool(f"forge_{schema}")` from
  `gemma_forge.harness.db` (the pooled role has `search_path` pinned at bootstrap, so no `SET` is
  needed). Add a `skill`/`schema` parameter to `compute_category_credits` and
  `rebuild_lessons_projection`; thread `schema = _skill_to_schema(skill)` (helper exists in
  `memory/eviction.py`) from `run_dream_pass`. Replace the hardcoded `skill_dir_map =
  {"stig":..., "cve":...}` (pass_.py:387) with `find_skill_dir_by_schema` (already used by ralph's
  eviction path). Delete the now-unused `_pg_conninfo`/`_load_env` in pass_.py (duplicates `db.py`).
- **Where:** `gemma_forge/dream/pass_.py` lines ~105-125 (_load_env/_pg_conninfo), ~139-140, ~259-260,
  ~464-465, ~785-786, ~813-814, ~888-889 (SET search_path sites), ~387 (skill_dir_map).
- **Depends on:** none.
- **Acceptance:** a CVE run's `_run_auto_consolidation` updates `cve.lessons_current`/`cve.runs`
  (`dreamed_at`), NOT `stig.*`; `grep -n "search_path TO stig" gemma_forge/dream/pass_.py` returns
  nothing; `grep -n "forge_admin" gemma_forge/dream/pass_.py` returns nothing; mypy/ruff clean;
  existing tests green. Verify with a live CVE smoke run (needs VM + Vuls + Postgres).
- **Source:** F-12, F-13; arch §3.4.
- **Journal-worthy:** yes — "the shared consolidation engine had a skill's name baked into it; every
  non-STIG run had been credit-assigning against the wrong schema."

### H-02 — Promote deferred items' `work_items` outcome after resolution  [P1][effort S]  — ✅ DONE (commit `1448fda`; see DONE block. Live CVE-run acceptance still pending.)
- **Do:** In the deferred-resolution routing loop, after deciding `outcome.passed`, call
  `mem_store.save_item_outcome(mem_run_id, pv["rule_id"], pv["title"], pv["category"], "completed" if
  outcome.passed else "escalated", pv["attempt"], wall_time_s)`. The `ON CONFLICT (run_id, item_id)`
  upsert already exists, so it updates the `"deferred"` row in place.
- **Where:** `gemma_forge/harness/ralph.py`, deferred-resolution phase (the `for outcome in outcomes`
  loop, ~lines 2678-2724 at review HEAD — the block that appends to `state.remediated`/`escalated`).
- **Depends on:** none (do independently; folds naturally into arch §1 Step 8 if decomposing).
- **Acceptance:** after a CVE run with reboot-deferred items, `SELECT outcome, count(*) FROM
  cve.work_items GROUP BY outcome` shows the resolved items as `completed`/`escalated`, none stuck at
  `deferred`; `get_category_stats` and the dream pass then include them.
- **Source:** F-14; arch §3.5.
- **Journal-worthy:** yes — "the deferrable skill (CVE) couldn't learn from the very code path built
  for it, because its outcomes were frozen at 'deferred'."

### H-03 — Persist winning attempts; stop recording only failures  [P1][effort M]  — ✅ DONE (commit `4ebddf4`; see DONE block. Live-run acceptance pending.)
- **Do:** (1) In the success branch, append a success entry to `episodic.attempts` (approach =
  `work_resp`, result = eval summary, lesson = the success-Reflector distillate when available). (2)
  In the end-of-rule persistence loop, pass the real per-attempt `eval_passed` (True for the winning
  attempt) instead of the hardcoded `False`; keep the "pre-resolution" semantics only for genuinely
  deferred items. (3) Also persist the final failed attempt when the loop breaks with `time_left <=
  60` (currently the episodic append is skipped, losing it).
- **Where:** `gemma_forge/harness/ralph.py` success branch (~1881-2040), persistence loop (~2512-2525,
  the `save_attempt(..., False, ...)` call), reflection guard (`if time_left > 60:` ~2164).
- **Depends on:** none. **Pairs well with** H-05 (both touch the memory write path).
- **Acceptance:** after a run that solves a rule, `SELECT eval_passed, count(*) FROM
  <skill>.attempts WHERE item_id = '<solved rule>'` includes at least one `TRUE` row; the Worker's
  "CROSS-RUN HISTORY" section renders a `[PASSED]` line on the next run (the render branch at
  ralph.py:1607 is currently dead).
- **Source:** F-04; arch §3.2.
- **Journal-worthy:** **strongly** — "our cross-run memory remembered every way we failed and none of
  the ways we won. The `[PASSED]` branch that renders successes to the next run had never once
  executed."

### H-04 — Deterministic candidate ordering in tip retrieval  [P2][effort S]
- **Do:** Add a deterministic `ORDER BY` to the candidate SQL in `assemble_tips_for_rule` (e.g.
  `ORDER BY id DESC` before `LIMIT`), and fix the docstring which claims a token-overlap SQL filter
  that doesn't exist (filtering is in Python via `composite <= 0`).
- **Where:** `gemma_forge/memory/retrieval.py:255-272`.
- **Depends on:** none.
- **Acceptance:** the `LIMIT` no longer sits on an unordered scan; two identical calls return the same
  candidate set. (Latent today at <2000 active tips; prevents nondeterministic retrieval once the tip
  table grows.)
- **Source:** F-10.

### H-05 — Reconcile the two Reflector→memory paths to one (V1→V2)  [P1][effort M]
- **Do:** Make V2 tips the single cross-run source. Drop the `BANNED:/PREFERRED:/LESSON:/DISTILLED:`
  request from the Reflector prompt and the line-scrape parse; give `BANNED` a typed home
  (`tip_type="ban"` with the regex in a structured field, or a structured write to the `bans` table)
  and hydrate `SemanticMemory.banned_patterns` from that store. Keep `DISTILLED` as the in-run
  episodic compact lesson only. Retire the V1 `load_lessons`/`category_lessons` prompt section after a
  comparison run confirms V2 tips cover it. This also **removes** the F-07 (50-vs-5 credit) and F-09
  (success saves failure lesson) code paths — the V1 `update_lesson_weight`/`save_lesson` calls go
  away, and credit assignment becomes the dream pass's sole job.
- **Where:** `gemma_forge/harness/ralph.py` failure branch line-scrape (~2234-2268), success V1 lesson
  save (~1951-1963), escalation decay (~2506-2509); Reflector prompt (~2194-2204); `memory_store.py`
  `save_lesson`/`load_lessons`/`update_lesson_weight`.
- **Depends on:** H-03 (both touch memory writes; do H-03 first so success knowledge exists before you
  reroute where it lands). Coordinate with H-01 (if V1 `lessons_current` is retired, decide whether the
  dream pass still projects into it).
- **Acceptance:** one Reflector output produces exactly one persisted representation; the Worker prompt
  no longer carries three overlapping memory sections; `update_lesson_weight` is no longer called with
  `limit=50` against lessons never shown. Needs a comparison run (V1 vs V2 sections) to sign off.
- **Source:** F-05, F-07, F-09; arch §3.1.
- **Note:** warrants **ADR** "V2 tips are the single cross-run memory source; lessons_current retired."

### H-06 — Consume `tip_retrievals.attempt_id` in tip-follow scoring  [P2][effort S]
- **Do:** In `_fetch_unscored_retrievals`, also SELECT `tr.attempt_id`; in `_attach_fix_scripts`, when
  `attempt_id` is non-NULL, join `attempts.attempt_num` to get the exact attempt and drop the
  `idx // K` positional inference. Keep the K=5 bucketing only as the pre-DEF-27 (NULL `attempt_id`)
  fallback.
- **Where:** `gemma_forge/dream/pass_.py:540-566` (`_fetch_unscored_retrievals`), `:569-595`
  (`_attach_fix_scripts`).
- **Depends on:** none (DEF-27 backfill already populates `attempt_id`).
- **Acceptance:** tip-follow scoring attributes a fix_script to the exact attempt even when a Worker
  prompt carried ≠5 tips; the positional path runs only for rows with NULL `attempt_id`.
- **Source:** F-16; arch §3.3.

### H-07 — Fix architect-preemptive escalation attempt undercount (off-by-one)  [P2][effort S]
- **Do:** Track `attempts_completed` explicitly (set `= attempt` at the end of a fully-run attempt
  body; the pre-attempt time-budget/retry-ceiling breaks leave the prior value). Record
  `attempts_completed` everywhere the code currently writes `attempt - 1` (the ESCALATE-verdict break
  runs *after* the attempt completed, so `attempt - 1` undercounts by one there).
- **Where:** `gemma_forge/harness/ralph.py` — the escalate/ESCALATE paths and `save_item_outcome`/
  `graph.mark_escalated`/`rule_complete` at ~2456-2504, 2569.
- **Depends on:** none (folds into arch §1 Step 9 if decomposing).
- **Acceptance:** for a rule the Architect preemptively escalates after N completed attempts,
  `work_items.attempts = N` (not N-1); category difficulty `avg_attempts` no longer undercounts on
  those rules.
- **Source:** F-08.

### H-08 — Relocate STIG-specific policy out of the harness  [P1][effort M]  — ✅ DONE (commits `32b775d` + `cc799cc`; see DONE block)
- **Do:** (1) Move `categorize_rule` from `ralph.py` into the STIG skill (it already has
  `_categorize_rule` in `skills/stig-rhel9/runtime.py:792` — dedupe to one); update
  `tests/test_harness_helpers.py` which imports it from `ralph`. (2) Make
  `SemanticMemory.ALWAYS_BANNED` skill-declared: add e.g. `safety_bans: [...]` to `skill.yaml`
  (schema in `skills/base.py:SkillManifest`), have the harness merge the skill's list into
  `SemanticMemory` at startup, and move the current sshd/firewalld/reboot list into stig-rhel9 +
  cve-response manifests.
- **Where:** `gemma_forge/harness/ralph.py:242-248` (ALWAYS_BANNED) and `:279-324` (categorize_rule);
  `gemma_forge/skills/base.py` (manifest schema); `skills/*/skill.yaml`; `tests/test_harness_helpers.py`.
- **Depends on:** none (H-00a already removed the harness *call* to categorize_rule; this removes the
  *definition* + the ban list).
- **Acceptance:** `grep -rn "stig\|scap\|selinux\|firewalld" gemma_forge/harness/ralph.py` returns
  nothing skill-specific; a skill can declare its own safety bans; STIG behavior unchanged (its bans
  now come from its manifest). mypy/ruff clean; tests updated + green.
- **Source:** F-06(2)(3); thesis (memory `feedback_general_purpose_harness`).

### H-09 — Tighten the two failure-hiding `except` sites  [P2][effort S]
- **Do:** (1) Replace the silent `contextlib.suppress(Exception)` around the deferred-branch
  `checkpoint.save("progress")` with the same logged try/except the success branch uses (emit a
  `tool_error` event on failure). (2) Stop coercing evaluator *exceptions* to
  `FailureMode.HEALTH_FAILURE` — a skill Evaluator crash should be its own internal failure mode (or
  at least not burn retry budget reverting good work as if the target were broken). Leave all the
  other `except Exception` sites alone — they are deliberate best-effort (audited; see F-22).
- **Where:** `gemma_forge/harness/ralph.py:1858` (suppress) and `:1733-1751` (eval try/except).
- **Depends on:** none.
- **Acceptance:** a failed progress checkpoint on a deferred item now emits a `tool_error` event; an
  Evaluator that raises is not logged as a target health failure.
- **Source:** F-22.

### H-10 — Delete the dead clutch/task_graph parallel-scheduling surface  [P1][effort S to delete]
- **Do:** Delete `Clutch.select_batch`, `Clutch.recommend_workers`, `TaskGraph.get_ready_items` and
  the resource-conflict helpers + their tests; keep `Clutch.initialize`/`snapshot` + the
  `CategoryStats` read (rename the residue to something honest like `DifficultyModel`). Keep
  `WorkItem.resources`/`depends_on` on the interface but document them as "reserved for future
  parallel execution, not yet consumed." Correct any whitepaper/demo copy that claims live adaptive
  parallelism.
- **Where:** `gemma_forge/harness/clutch.py`, `gemma_forge/harness/task_graph.py`,
  `tests/test_task_graph.py`, `tests/test_memory_and_clutch.py` (the `select_batch` tests).
- **Depends on:** none. **Do NOT** do this if there's an imminent plan to ship real parallelism —
  in that case see arch §2.3 step 2 (design it properly, ADR-gated).
- **Acceptance:** `grep -rn "select_batch\|get_ready_items" gemma_forge/` returns only the (now
  deleted) — i.e. nothing; the harness still emits `clutch_initialized` telemetry; tests green.
- **Source:** F-20; arch §2.
- **Note:** warrants **ADR** "the harness is serial by design (v5); the clutch is a difficulty model."

### H-11 — Harden `_tools_to_functions` schema generation  [P2][effort M]
- **Do:** Prefer ADK's own tool declaration if the installed version exposes one
  (`FunctionTool` → `FunctionDeclaration` / `_get_declaration()`), else pydantic
  `TypeAdapter(func).json_schema()`; fall back to the hand parser only if neither exists. At minimum
  extend `TYPE_MAP`/annotation handling for `list[...]`/`Optional[...]` and parse only the `Args:`
  docstring block (not every `x: y` line).
- **Where:** `gemma_forge/models/vllm_llm.py:189-274`.
- **Depends on:** none. Priority rises the moment a skill ships a tool with a non-`str` parameter.
- **Acceptance:** a tool with a `list[str]` param advertises `type: array` to the model, not
  `string`; prose colons in docstrings don't leak into param descriptions.
- **Source:** F-17.

### H-12 — `run_ralph` decomposition (the big one)  [P1][effort L]
- **Do:** Execute the 9-step leaf-first decomposition in `02-architecture-assessment.md` §1. Start
  with `LoopContext` (Step 1), then extract hydration → worker_prompt → triage → reflection →
  reengagement → persistence → deferred → rule_runner, one landable commit + unit test each. Fold
  H-02 (into Step 8), H-07 (into Step 9), and H-09 (into Steps 4/9) in as you pass their code so they
  land with tests rather than as blind edits.
- **Where:** `gemma_forge/harness/ralph.py` → new modules listed in arch §1.3.
- **Depends on:** ideally after H-01..H-09 land the small correctness fixes (so you're extracting
  correct code), but Step 1 (`LoopContext`) can start any time. **Do not** attempt as one commit.
- **Acceptance:** `run_ralph` ≲ 300 LOC; each new module has a unit test; the JSONL event-type set is
  unchanged before/after each step (diff it against a stub-runtime run); full suite green at every
  step. See arch §1.5 table for per-step signatures and tests.
- **Source:** F-02; arch §1.

### H-13 — Finish the `detection-tuning` skill  [P2][effort M]
- **Do:** Write `skills/detection-tuning/runtime.py` (`build_runtime` bundling the 5 Protocols over
  the existing `sigma_eval.py`/`corpus_loader.py`); make `WorkQueue.scan()` enumerate N Sigma rules
  from the corpus (the `hardcoded_work_item` becomes a smoke fallback); author
  `prompts/{architect,worker,auditor}.md` (+ optional reflector). The graded eval math already exists.
- **Where:** `skills/detection-tuning/` (add runtime.py + prompts/).
- **Depends on:** none. Highest strategic value among skill work — it's the only end-to-end exercise
  of the graded-signal memory path.
- **Acceptance:** `python -m gemma_forge.harness.ralph --skill detection-tuning` runs the loop over
  multiple rules with no VM, producing graded outcomes; eviction uses the graded thresholds.
- **Source:** skill §4.

### H-14 — Cut the `rotate-ssh-keys` stub  [P3][effort S]
- **Do:** Delete `skills/rotate-ssh-keys/`. If SSH-host-key rotation is wanted as a demo, fold it in
  as a defect category of a future `cert-hygiene` skill (skill §3 Skill C), which actually decomposes.
- **Where:** `skills/rotate-ssh-keys/`.
- **Depends on:** none.
- **Acceptance:** the stub skill is gone; no loader/test references it; `discover_skills()` still
  returns the real skills.
- **Source:** skill §4.

### H-15 — Docstring/schema hygiene in the memory modules  [P3][effort S]
- **Do:** Fix the stale `stig.*`/"SQLite" docstrings (memory_store.py:9 says "Schema (per skill, in
  `stig.*`)" — it's `<skill>.*`); across `memory/retrieval.py`, `memory/eviction.py`,
  `memory/tip_writer.py`, `dream/pass_.py`. Consider making `skill` a **required** arg (drop the
  `= "stig"` defaults) in the memory modules so the schema is always explicit — this removes the
  "default to stig" trap that enabled F-12's class of bug.
- **Where:** memory module docstrings + the `skill: str = "stig"` defaults
  (`memory_store.py:161`, `retrieval.py:216/331/366/398`, `eviction.py:202`, `dream/pass_.py:206/750`).
- **Depends on:** best after H-01/H-05 so the defaults' removal doesn't fight in-flight changes.
- **Acceptance:** no docstring claims a fixed `stig` schema for skill-parameterized code; calling a
  memory function without a skill is a type error, not a silent STIG operation.
- **Source:** F-21.

### H-16 — Wire `SemanticMemory.validate_script` into the Worker apply path  [P2][effort M]
- **Do:** `SemanticMemory.validate_script` (now parameterized by skill-declared `safety_bans`, H-08)
  is a **latent safety gate with no caller** — a Worker-generated `fix_script` is never checked
  against the bans before execution. Wire it: before `runtime.executor.apply(...)` runs the fix,
  call `state.semantic.validate_script(fix_script)` and, on a hit, reject the attempt (treat as a
  failed apply → reflect + retry) rather than executing a script that stops sshd/reboots the box.
  Note the fix_script is inside the Worker's `apply_fix` tool call, so the check belongs either in
  the skill Executor.apply or at the harness boundary that invokes the tool — decide and document.
- **Where:** `gemma_forge/harness/ralph.py` (the Worker turn / apply path, ~line 1789 area where
  `work_resp`/the tool call is processed) and/or the skill `Executor.apply` implementations.
- **Depends on:** H-08 (done — bans are now skill-declared and seeded).
- **Acceptance:** a Worker fix_script containing `systemctl stop sshd` (or a skill's declared ban) is
  rejected before execution and the attempt is reflected/retried; a clean script runs. Add a test.
- **Source:** discovered during H-08 (F-06); the ban list was enforcement-shaped but never enforced.
- **Note:** this is the "give BANNED a real home" thread that also touches H-05 (structured bans).

### H-17 — CVE Evaluator false-positives a failed apply as "remediated"  [P1][effort M]  — NEW (found 2026-07-09)
- **Do:** In the CVE skill's `Evaluator.evaluate` (`skills/cve-response/runtime.py`), an advisory is
  marked **remediated** whenever the narrow Vuls re-scan reports it absent — *even when the preceding
  `apply_cve_fix` failed* (dnf exit≠0, "Packages upgraded: 0"). Observed live: run `cdf0888b-3ab`
  reported `fixed:55` while every `dnf upgrade` failed with `Curl error 60` (SSL cert not-yet-valid);
  the Reflector itself flagged the contradiction ("attempt actually failed … but outcome was PASSED").
  A "cleared" re-scan must be corroborated by a successful apply (or an explicit "already-satisfied"
  signal) before counting as remediated — otherwise a transient dnf/network failure, or a re-scan that
  errors/returns empty, reads as success. Distinguish `apply_failed` from `genuinely_absent`.
- **Where:** `skills/cve-response/runtime.py` — `apply()` return contract (surface dnf exit code +
  "packages upgraded" count) and `evaluate()` (require a successful apply, or a scan that positively
  confirms the package version, not just advisory-absence).
- **Depends on:** none. Independent of the environment bug that surfaced it.
- **Acceptance:** an advisory whose `dnf` apply returns non-zero / 0 packages is NOT counted
  remediated; a genuinely-already-patched advisory still is. Add a test with a failed-apply fixture.
- **Source:** discovered during the 2026-07-09 CVE verification run. **Environmental trigger — NOW
  FIXED:** the VM baseline snapshot's stale clock (frozen ~2026-05-24; chronyd can't step a 46-day
  skew on the libvirt NAT net) made Rocky mirror TLS certs read "not yet valid". Fixed in
  `infra/vm/scripts/vm-snapshot.sh`: the `restore` path now syncs the guest clock to host UTC when
  restoring `baseline` (verified: `make vm-reset` → dnf/TLS OK). Write-up: gotcha
  `baseline-clock-skew`. So H-17 itself (the Evaluator false-positive) is now reproducible on a
  *working* VM and can be fixed + tested for real. A genuine behavioral CVE remediation run is
  unblocked.

---

## Also: write these ADRs (named in arch §4; the harness team owns them)
1. **ralph.py is the sole harness** (records H-00c / F-18). Cheap, clearly right — write it.
2. **The harness is serial by design; the clutch is a difficulty model** (records H-10 / F-20).
3. **V2 tips are the single cross-run memory source; lessons_current retired** (records H-05).
4. **Skill DB access goes through the pooled per-skill role; no module SETs search_path or uses
   forge_admin for skill data** (records H-01; standing rule so the next skill can't reintroduce it).

## Journal material (Ken values the dev journal most — flagged for a future entry)
- **H-03 / F-04** — "the memory that only remembered failures" (the dead `[PASSED]` branch).
- **H-01 / F-12** — "a skill's name (`stig`) was baked into the shared consolidation engine."
- **H-02 / F-14** — "the deferrable skill couldn't learn from the path built for it."
- **H-00b / F-03** — "substring routing: how a prefix rule id could hijack the Architect's choice."
