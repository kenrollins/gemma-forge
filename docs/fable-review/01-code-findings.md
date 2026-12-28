# 01 — Code findings (Fable review, 2026-07-07)

Baseline at review start: pytest (not-slow) 210 passed / mypy clean / ruff clean.
Findings numbered monotonically in discovery order. `CONFIRMED` = I read the current code and the
claim holds. `SUSPECTED` = plausible, not fully verified.

---

### F-01 — Worker user-prompt hardcodes "Fix this STIG rule" for every skill
- **Severity:** P1 architecture (skill-agnostic thesis violation, correctness-adjacent for non-STIG skills)
- **Status:** CONFIRMED
- **Location:** `gemma_forge/harness/ralph.py:1536-1541`
- **Evidence:** The Worker's user message is assembled unconditionally as
  `f"Fix this STIG rule:\n  Rule: {selected['rule_id']}\n  Title: {selected['title']}"`. There is no
  skill conditional. The skill manifest already carries the right vocabulary
  (`skill.manifest.ui.work_item` — "rule", "CVE", "finding"…), used 400 lines earlier in the
  `skill_manifest` event (ralph.py:1094-1111).
- **Why it matters:** A cve-response or network-pentest run tells the Worker "Fix this STIG rule:
  RLSA-2026:1234". The Worker's *system* prompt is skill-correct, so the model usually copes, but
  the harness is actively injecting wrong-domain framing into every non-STIG work item — the exact
  class of leak the project thesis says must not exist in the harness.
- **Fix:** use the manifest's UI vocabulary:
  `work_noun = skill.manifest.ui.work_item if skill else "work item"` then
  `f"Fix this {work_noun}: ..."`. One-line concern, tests unaffected.
- **Disposition:** APPLIED (commit `a77f6a3`)
- **Effort:** S

### F-02 — `run_ralph` is a ~1,930-line god function (seed lead 1)
- **Severity:** P1 architecture
- **Status:** CONFIRMED
- **Location:** `gemma_forge/harness/ralph.py:873-2808` (function body; file is 2,940 LOC)
- **Evidence:** One `async def run_ralph` owns: config load, skill runtime build, LLM/agent
  construction, memory-store init, `_persist_reflector_tips` (a 70-line closure at 1000-1070),
  tip-retirement catch-up SQL inline (1270-1308), clutch init, outer loop (rule selection +
  substring routing), inner loop (prompt assembly with 8 prioritized sections, eval, triage,
  deferred-verification branch, success branch incl. success-mode Reflector, failure branch incl.
  diagnostics/restore/reflection/re-engagement), per-rule persistence, deferred-resolution phase,
  summary, auto-consolidation. Extractable helpers already exist at module level
  (`assemble_prompt`:103, `parse_architect_verdict`:458, `detect_plateau`:511,
  `EpisodicMemory`/`SemanticMemory`/`RunState`:169-624, `_run_auto_consolidation`:2811).
- **Why it matters:** Single biggest structural risk; nothing inside the loop is unit-testable in
  isolation (the test files exercise module-level helpers, not the loop). Every new feature
  (deferred verification, DEF-27 backfill, success Reflector) landed as another inline block.
- **Fix:** REPORTED — full decomposition plan in `02-architecture-assessment.md` (do not attempt as
  an unreviewed edit; per mission).
- **Disposition:** REPORTED
- **Effort:** L

### F-03 — Architect→rule routing by substring containment (seed lead 6)
- **Severity:** P0 correctness
- **Status:** CONFIRMED
- **Location:** `gemma_forge/harness/ralph.py:1431-1436` (selection), `ralph.py:1409-1424` (SKIP path)
- **Evidence:** `if rule["rule_id"] in arch_resp or rule["title"].lower() in arch_resp.lower():
  selected = rule; break` — first match in list order wins. The SKIP branch does the same scan over
  `state.failing_rules` (not the visibility-filtered `candidate_pool`).
- **Why it matters:** STIG rule ids have prefix relationships
  (e.g. `...audit_rules_privileged_commands` vs `...audit_rules_privileged_commands_sudo`-style
  families). If the Architect names the longer rule and a rule whose id is a substring of it appears
  earlier in `candidate_pool`, the harness silently works on the wrong rule — the wrong item gets
  fixed/escalated and the named one stays in the pool. Title matching is worse: a short title
  contained in prose mis-selects. Also: if the Architect says `SKIP:` with an unmatchable rule name,
  the iteration is consumed with no state change (silent no-op burn), and the SKIP scan can skip a
  *deferred* (ordering-constrained) rule the Architect wasn't even shown.
- **Fix:** extract a `match_rule_in_response(candidates, response)` helper: word-boundary match on
  rule_id, longest-id-first; title match only as exact-ish fallback. SKIP scans `candidate_pool`.
  Land with unit tests.
- **Disposition:** APPLIED (commit `51bee07`) — helper + 9 unit tests; SKIP now scans candidate pool
- **Effort:** S

### F-04 — Winning attempts are never persisted; cross-run history shows only failures
- **Severity:** P1 correctness (memory system integrity)
- **Status:** CONFIRMED
- **Location:** `gemma_forge/harness/ralph.py:2275-2282` (episodic append only in failure branch),
  `ralph.py:2512-2525` (persistence loop hardcodes `eval_passed=False`),
  `ralph.py:1600-1613` (cross-run history rendering `[PASSED]/[FAILED]`),
  `gemma_forge/harness/memory_store.py:260-310` (`save_attempt`)
- **Evidence:** `episodic.attempts` is appended ONLY in the failure-reflection branch (and only when
  `time_left > 60`). The success branch never appends. The end-of-rule persistence loop saves
  `episodic.attempts` with literal `False` for `eval_passed`
  ("individual attempts within a rule are always pre-resolution"). Net effect: the `attempts` table
  contains only failed attempts, all flagged failed.
- **Why it matters:** `query_prior_attempts` feeds the Worker's "CROSS-RUN HISTORY" prompt section
  (ralph.py:1601-1613), which renders `[PASSED]`/`[FAILED]` per attempt. Since no row is ever
  `eval_passed=True` and winning approaches are never rows at all, a rule solved in run N shows the
  Worker *only its failure trail* in run N+1 — the single most valuable memory (what worked) is
  systematically absent from item history. The `[PASSED]` rendering branch is dead code today.
  Compounding: the failure branch skips the episodic append when `time_left <= 60`, so the final
  failed attempt of a time-budget-escalated rule is also lost.
- **Fix:** append a success entry to `episodic.attempts` in the success branch (approach =
  `work_resp`, result = eval summary, lesson = success-Reflector distillate when available) and pass
  the real per-attempt outcome to `save_attempt`. Requires care with the deferred-verification
  semantics — design sketch in `02-architecture-assessment.md` §memory.
- **Disposition:** REPORTED (touches memory semantics; not a safe blind edit)
- **Effort:** M

### F-05 — Two parallel Reflector→memory write paths (seed lead 7)
- **Severity:** P1 architecture
- **Status:** CONFIRMED
- **Location:** `gemma_forge/harness/ralph.py:2230-2268` (line-scrape of `BANNED:`/`PREFERRED:`/
  `LESSON:`/`DISTILLED:`), `ralph.py:2302-2314` + `1000-1070` (structured `TIPS_JSON` path);
  prompt requests both formats at `ralph.py:2194-2204`
- **Evidence:** One Reflector response is parsed twice: (a) `line.upper().startswith("BANNED:")`
  et al. mutate `state.semantic` in-memory and emit `ban_added`; (b) `parse_tips_json` →
  `TipWriter.write` persists structured tips to Postgres. The Reflector prompt explicitly requests
  all four legacy fields *plus* TIPS_JSON. The V1 path additionally flows into
  `save_lesson`/`load_lessons`; the "V1 goes away after Run 5 validates V2" comment at
  ralph.py:1629-1633 — Run 5 is long past (runs ~11+ referenced); both paths still live.
- **Why it matters:** Same knowledge lands in two stores with different lifecycles (in-run semantic
  memory + lessons_current vs tips + tip_retrievals), tripling overlapping prompt sections
  (semantic_memory, category_lessons, similar_rule_tips) and making credit assignment ambiguous.
  String-scraping of LLM output survives where a structured contract already exists.
- **Fix:** REPORTED — reconciliation plan in `02-architecture-assessment.md` §memory.
- **Disposition:** REPORTED
- **Effort:** M

### F-06 — STIG-specific `categorize_rule` + `ALWAYS_BANNED` live in the harness (seed lead 2a)
- **Severity:** P1 architecture (thesis violation)
- **Status:** CONFIRMED
- **Location:** `gemma_forge/harness/ralph.py:279-324` (`categorize_rule`), `ralph.py:242-248`
  (`SemanticMemory.ALWAYS_BANNED`), call site `ralph.py:1439`
- **Evidence:** `categorize_rule` classifies SCAP rule-id shapes (`content_rule_`, "aide", "selinux",
  "grub"…) and is marked DEPRECATED, yet is still referenced at 1439:
  `selected.get("category", categorize_rule(selected["rule_id"]))`. Python evaluates the
  default argument **eagerly**, and every `selected` dict is built with a `category` key
  (ralph.py:1147-1157; `WorkItem.category` defaults to `"uncategorized"`), so the call *always runs
  and its result is always discarded* — live-looking dead code. `ALWAYS_BANNED` bans
  sshd/firewalld stop/disable + reboot/shutdown — a Linux-VM/STIG safety policy hardcoded for every
  skill (a hypothetical network-reconfig skill legitimately restarts services; a Windows skill gets
  no protection at all from these patterns).
- **Why it matters:** Two skill-specific policy blobs inside the "skill-agnostic" core, one of which
  executes on every rule selection while contributing nothing.
- **Fix:** (1) replace the call site with `selected["category"]` — behavior-identical, removes the
  eager dead call; (2) move `categorize_rule` into the STIG skill (check test imports first);
  (3) make the safety-ban list skill-declared (e.g. `safety_bans:` in skill.yaml, harness merges it
  into SemanticMemory at startup) with the current list moving into stig-rhel9/cve-response.
- **Disposition:** APPLIED for (1) (commit `a77f6a3`); (2)+(3) REPORTED
- **Effort:** S (call site) / M (relocation)

### F-07 — Lesson credit assigned to 50 lessons when only 5 were shown
- **Severity:** P1 correctness (memory credit assignment)
- **Status:** CONFIRMED
- **Location:** `gemma_forge/harness/ralph.py:1960-1963` (success boost), `ralph.py:2506-2509`
  (escalation decay); prompt loads only 5: `ralph.py:1621` (`load_lessons(rule_category,
  min_weight=0.2, limit=5)`)
- **Evidence:** On success: `for sl in mem_store.load_lessons(rule_category, min_weight=0.0,
  limit=50): mem_store.update_lesson_weight(sl.id, success=True)` — symmetric decay on escalation.
  The Worker's prompt contained at most 5 lessons (min_weight 0.2); up to 50 get credited/blamed,
  including lessons never shown to the model (weights 0.0–0.2 are *never* shown yet still updated).
- **Why it matters:** The V1 weight signal is polluted: lessons accrue success_count for outcomes
  they could not have influenced. This is the credit-assignment problem the dream pass solves
  properly — and V1's crude version writes into the same `lessons_current` rows the dream pass
  scores.
- **Fix:** minimal: credit exactly the lessons that were in the prompt (`cat_lessons` is in scope;
  iterate it instead of re-querying with limit=50/min_weight=0.0). Better: delete V1 boost/decay and
  let the dream pass own credit (V1→V2 retirement, `02-architecture-assessment.md` §memory).
- **Disposition:** REPORTED (interacts with the V1-retirement decision)
- **Effort:** S (minimal) / M (retirement)

### F-08 — Escalation records `attempt - 1` for architect-preemptive escalations (off-by-one)
- **Severity:** P2 quality (wrong analytics/memory counts)
- **Status:** CONFIRMED
- **Location:** `gemma_forge/harness/ralph.py:2429-2438` (break after a completed attempt),
  `ralph.py:2463`, `2470`, `2481`, `2489`, `2502` and `2569` (all record `attempt - 1`)
- **Evidence:** The inner loop increments `attempt` at the top; the time-budget/retry-ceiling breaks
  fire *before* attempt N runs, so `attempt - 1` is correct there. The `ESCALATE` verdict break
  (2438) fires *after* attempt N fully ran (worker + eval + reflection) — attempts done = `attempt`,
  recorded = `attempt - 1`. Flows into `state.escalated`, `graph.mark_escalated`,
  `save_item_outcome` (category difficulty stats → clutch model), and `escalated`/`rule_complete`
  events.
- **Why it matters:** Difficulty stats and run analytics undercount by one exactly on the rules the
  Architect judged hopeless — the rules where attempt counts matter most.
- **Fix:** track `attempts_completed` explicitly (set to `attempt` at the end of each completed
  attempt body; pre-attempt breaks leave the previous value) and record that everywhere.
- **Disposition:** REPORTED (5 sites inside the god function; do as one focused commit or fold into
  decomposition)
- **Effort:** S

### F-09 — Success "lesson" saved for a won-after-failures rule is the last *failure's* lesson
- **Severity:** P2 quality (memory semantics)
- **Status:** CONFIRMED
- **Location:** `gemma_forge/harness/ralph.py:1951-1958`
- **Evidence:** Success branch: `if episodic.attempts: last = episodic.attempts[-1];
  lesson_text = last.get("lesson", "") or f"succeeded with: {work_resp[:100]}"` →
  `save_lesson(...)`. `episodic.attempts` holds only failure entries (F-04), so `last["lesson"]` is
  the Reflector's distillate of the most recent *failed* attempt. The `succeeded with:` fallback is
  unreachable when there was ≥1 failure, and when there were 0 failures the whole block is skipped
  (`if episodic.attempts:` is false) — so the V1 path *never* saves a true success lesson.
- **Why it matters:** `lessons_current` accrues success-weighted entries whose text describes what
  didn't work; ranking treats them as success knowledge.
- **Fix:** on success save the success-Reflector distillate (or `succeeded with: {work_resp}`), or
  drop the V1 save per the V2 retirement.
- **Disposition:** REPORTED (bundle with F-05/F-07 memory reconciliation)
- **Effort:** S

### F-10 — Tip candidate query: `OR source_rule_id IS NOT NULL` + unordered LIMIT
- **Severity:** P2 correctness-latent
- **Status:** CONFIRMED
- **Location:** `gemma_forge/memory/retrieval.py:255-272`
- **Evidence:** Candidate SQL: `WHERE retired_at IS NULL AND (%s = ANY(application_context) OR
  source_rule_id IS NOT NULL) LIMIT 2000` (`_DEFAULT_CANDIDATE_POOL * 10`). Nearly every tip has a
  non-NULL `source_rule_id`, so the predicate matches essentially the whole active tips table. The
  docstring claims candidates "share any tokens with rule_id", but no such SQL filter exists —
  filtering happens in Python (`composite <= 0` drop). `LIMIT` without `ORDER BY` returns an
  arbitrary subset.
- **Why it matters:** Today (<2000 active tips) it's effectively a full scan and correct. The day
  tips exceed 2000, retrieval silently ranks an *arbitrary Postgres-chosen* subset —
  nondeterministic memory, and the kind of bug that's brutal to notice. Latent, hence P2.
- **Fix:** add a deterministic `ORDER BY` (e.g. `ORDER BY id DESC` for recency bias) and fix the
  docstring; longer-term, push prefix-token candidate filtering into SQL.
- **Disposition:** REPORTED (one-liner, but the ordering choice is a curation-policy decision)
- **Effort:** S

### F-11 — Dead statement `time.time()` in attempt loop
- **Severity:** P3 nit
- **Status:** CONFIRMED
- **Location:** `gemma_forge/harness/ralph.py:1517`
- **Evidence:** `attempt_phase_timing: dict = {}` followed by a bare `time.time()` expression whose
  result is discarded — leftover from a removed `t0 =` assignment.
- **Why it matters:** Cosmetic; misleads readers into hunting for the paired use.
- **Fix:** delete the line.
- **Disposition:** APPLIED (commit `a77f6a3`)
- **Effort:** S

### F-12 — Dream pass hardcodes `SET search_path TO stig` — cross-run memory is wrong for every non-STIG skill
- **Severity:** P0 correctness + skill-agnostic thesis violation
- **Status:** CONFIRMED
- **Location:** `gemma_forge/dream/pass_.py:140` (`compute_category_credits`), `:260`
  (`rebuild_lessons_projection`), `:465` (`_resolve_jsonl_path`), `:786` + `:889` (`run_dream_pass`
  idempotency guard + dreamed_at write). Also the skill→dir map at `:387`.
- **Evidence:** `run_ralph` calls `_run_auto_consolidation(skill_schema=skill_schema, ...)` which calls
  `run_dream_pass(skill=skill_schema, ...)`. Inside, `compute_category_credits(run_id)` takes **no
  skill argument** and unconditionally runs `conn.execute("SET search_path TO stig")` before reading
  `work_items`; `rebuild_lessons_projection` and the `dreamed_at` guard/update do the same. So a
  cve-response or network-pentest run's dream pass reads the STIG schema's `work_items` /
  `lessons_current` and writes STIG's `lessons_current.confidence` — never the running skill's. The
  `skill` param *is* threaded to `score_tip_follow_for_run` (which uses `SET search_path TO {skill}`)
  and to `update_neo4j_confidence` (Neo4j `group_id`), so the file is internally inconsistent:
  Postgres credit-assignment ignores the skill, Neo4j and tip-follow honor it.
- **Why it matters:** For any skill other than STIG, category credit assignment is computed against
  the wrong schema and written to the wrong schema. CVE's dream pass silently corrupts STIG's lesson
  confidences and does nothing for CVE. This is simultaneously the single clearest skill-agnostic
  leak (a hardcoded schema name in the shared consolidation engine) and a data-integrity bug. The
  idempotency guard also marks the *STIG* run dreamed, not the CVE run — so the CVE run could be
  re-dreamed indefinitely.
- **Fix:** thread `schema = _skill_to_schema(skill)` (the eviction module already has this helper)
  through every `SET search_path`; give `compute_category_credits` and `rebuild_lessons_projection`
  a `skill`/`schema` parameter; replace the hardcoded `skill_dir_map` at :387 with
  `find_skill_dir_by_schema` (already used by ralph's eviction path). All `SET search_path TO
  {schema}` should be parameterized identically.
- **Disposition:** REPORTED (P0 — top of handoff queue; too broad for a blind edit but conceptually
  simple; wants a live CVE run to verify)
- **Effort:** M

### F-13 — Dream pass bypasses the `db.py` pool and uses `forge_admin` for every query (seed lead 2b)
- **Severity:** P1 architecture (connection management + least-privilege)
- **Status:** CONFIRMED
- **Location:** `gemma_forge/dream/pass_.py` — `psycopg.connect(_pg_conninfo("forge_admin"))` at
  `:139, :259, :464, :548, :609, :785, :813, :888`; private `_pg_conninfo`/`_load_env` at `:105-125`
  duplicating `harness/db.py:38-73`
- **Evidence:** Every DB touch opens a fresh short-lived `psycopg.connect` with the **admin** role
  instead of `get_pool(f"forge_{schema}")`. It reimplements dotenv loading and conninfo building that
  `db.py` already provides. Because it uses `forge_admin` (whose search_path isn't pinned to a skill
  schema) it is *forced* to `SET search_path` manually — which is the root enabler of F-12's
  hardcoded `stig`.
- **Why it matters:** No pooling (connection churn per category), broadest-privilege role for a
  read-mostly credit pass, and duplicated connection logic that already drifted (`_pg_conninfo`
  defaults `PG_HOST` to `127.0.0.1`; `db.py` *requires* `PG_HOST` and raises if missing — divergent
  behavior). Using the per-skill pooled role would also make search_path implicit and dissolve F-12.
- **Fix:** route all dream-pass queries through `get_pool(f"forge_{schema}")` from `db.py`; delete
  `_pg_conninfo`/`_load_env`. Where admin privileges are genuinely needed (they don't appear to be —
  all statements are SELECT/UPDATE within one schema), justify explicitly.
- **Disposition:** REPORTED (bundle with F-12; the fix for both is "use the skill pool")
- **Effort:** M

### F-14 — Deferred-then-resolved items never update their `work_items` outcome row
- **Severity:** P1 correctness (memory integrity for the deferrable skill, i.e. CVE)
- **Status:** CONFIRMED
- **Location:** `gemma_forge/harness/ralph.py:1866-1874` (deferred branch writes outcome
  `"deferred"`), deferred-resolution phase `ralph.py:2676-2741` (routes to state.remediated/
  escalated but calls no `save_item_outcome`)
- **Evidence:** When an item is deferred, `save_item_outcome(..., "deferred", ...)` writes a
  `work_items` row. After the loop, `resolve_deferred` returns per-item verdicts and the harness
  appends to `state.remediated`/`state.escalated` and logs `post_deferred_evaluation` — but there is
  **no** `mem_store.save_item_outcome` call to update the row from `"deferred"` to
  `"completed"`/`"escalated"`. The row stays `"deferred"` forever.
- **Why it matters:** `get_category_stats` and the dream pass count only `outcome IN
  ('completed','escalated')` (memory_store.py:522, pass_.py:145-147). Every CVE item that goes
  through the reboot-gated deferred path — which for CVE is the common case — is invisible to
  cross-run difficulty stats, the clutch model, and dream credit assignment. The skill whose whole
  reason for the deferred mechanism exists gets *no* cross-run learning from its primary outcome path.
- **Why it's subtle:** the run-summary JSON (`end_run`) *does* reflect the final tallies, so
  dashboards look right; only the normalized `work_items` table — the one feeding learning — is stale.
- **Fix:** in the deferred-resolution routing loop, call `save_item_outcome(mem_run_id, rule_id,
  title, category, "completed" if outcome.passed else "escalated", attempts, wall_time_s)` for each
  resolved item (the ON CONFLICT upsert already exists, so it updates the deferred row in place).
- **Disposition:** REPORTED (P1; small localized fix but needs a CVE run to verify — flag as journal
  material: "the deferrable skill couldn't learn from the path built for it")
- **Effort:** S

### F-15 — Triplicated follow-modifier `CASE` SQL (seed lead 5) — CONFIRMED identical
- **Severity:** P2 quality (duplication)
- **Status:** CONFIRMED
- **Location:** `gemma_forge/memory/retrieval.py:138-146`, `gemma_forge/memory/eviction.py:110-118`,
  `gemma_forge/dream/pass_.py:171-178`
- **Evidence:** All three embed the same 5-branch `CASE` translating (`tip_followed_llm`,
  `tip_followed_emb`) into a follow modifier `{TRUE→1.0, FALSE→0.3, emb≥0.6→1.0, emb<0.6→0.3,
  else→0.5}`, multiplied by `outcome_value * outcome_confidence`. The only textual difference is the
  table alias (`tr.` in eviction/dream, bare in retrieval). The coefficients are documented as
  "tuned 2026-05-22" in *two* places (retrieval.py:117-129 and eviction.py:96-99) — a change to the
  tuning must be made in three SQL strings or they silently diverge.
- **Why it matters:** The follow-modifier is the load-bearing memory-utility formula; three copies is
  exactly the kind of drift-prone duplication that produces "eviction and retrieval disagree about a
  tip's value" bugs that are near-impossible to spot.
- **Fix:** one helper returning the SQL fragment, e.g.
  `def follow_modifier_sql(alias: str = "") -> str` in a shared module (a new
  `gemma_forge/memory/sql.py` or on `retrieval.py`), interpolated into each query. Pure string, no
  behavior change, easily testable by asserting the three call sites produce identical fragments.
- **Disposition:** REPORTED (clean dedup; safe but spans 3 modules — good focused commit for the
  next model, or Fable if budget allows)
- **Effort:** S

### F-16 — `_attach_fix_scripts` still uses the K=5 positional hack though `attempt_id` is now populated (seed lead 9)
- **Severity:** P2 correctness-latent (memory attribution)
- **Status:** CONFIRMED
- **Location:** `gemma_forge/dream/pass_.py:569-595` (`_attach_fix_scripts`), enabled by
  `tip_retrievals.attempt_id` backfill at `ralph.py:2526-2540` / `retrieval.py:362-390`
- **Evidence:** `_attach_fix_scripts` reconstructs which attempt a retrieval belonged to by
  sorting a rule's retrievals by `retrieved_at` and bucketing `inferred_attempt = (idx // K) + 1`
  with `K = 5`. Its own docstring says "New runs (with attempt_id populated) can swap this out for a
  clean DB lookup — see TODO marker." DEF-27 *did* wire `update_retrieval_attempt_ids`, so
  `tip_retrievals.attempt_id` is now populated on current runs — yet the code path never reads it and
  always uses positional inference. The bucketing breaks whenever a Worker prompt carried ≠5 tips
  (retrieval returns `k=5` max but fewer when the candidate pool is thin; F-10's assembly can also
  yield <5), silently mis-attributing fix_scripts to the wrong attempt.
- **Why it matters:** tip-follow scoring (the LLM-judge + embedding signal that drives eviction and
  dream credit) can be computed against the wrong attempt's script, corrupting the very signal DEF-27
  was built to produce. Latent because most attempts do carry 5 tips.
- **Fix:** `_fetch_unscored_retrievals` should also SELECT `tr.attempt_id`; when non-NULL, join
  `attempts.attempt_num` for the exact attempt and drop the positional inference; keep the K-bucket
  only as the pre-DEF-27 fallback for NULL `attempt_id`. Root-cause note: the 500-char `approach`
  truncation (memory_store.py:299) is *not* the cause here (fix_scripts already come from JSONL) —
  the cause is not consuming `attempt_id`.
- **Disposition:** REPORTED
- **Effort:** S

### F-17 — `_tools_to_functions` hand-parses signatures + docstrings into JSON schema (seed lead 11)
- **Severity:** P2 quality (fragility, no current bug)
- **Status:** CONFIRMED
- **Location:** `gemma_forge/models/vllm_llm.py:189-274`
- **Evidence:** Builds OpenAI function schemas by `inspect.signature` + ad-hoc docstring line parsing
  (`"name: desc"` heuristics) and a `TYPE_MAP` of only the 6 builtin scalar/container types.
  Parameterized generics (`list[str]`, `dict[str, Any]`, `Optional[int]`, enums) are **not** in
  `TYPE_MAP` → default to `"string"`. So a tool with a `list[str]` param is advertised to the model
  as a string. The docstring parser also treats any `"x: y"` line as a param doc, so prose colons
  leak into param descriptions.
- **Why it matters:** Works today only because every skill tool (`apply_fix`, `run_stig_scan`, …)
  takes `str` params. The first tool with a typed-collection or optional param gets a wrong schema
  and the model will be told the wrong types — a silent tool-calling degradation, not a crash. This
  is the LLM/deterministic boundary being hand-rolled where ADK/pydantic already produce schemas.
- **Fix:** prefer ADK's own declaration if available (`tool._get_declaration()` /
  `FunctionTool` exposes a `FunctionDeclaration` in current ADK), else pydantic
  `TypeAdapter(func).json_schema()`; fall back to the hand parser only if neither is present. At
  minimum, extend `TYPE_MAP`/annotation handling for `list[...]`/`Optional[...]` and stop treating
  arbitrary docstring colons as param docs (parse only the `Args:` block).
- **Disposition:** REPORTED (no current failure; do before the second non-str tool lands)
- **Effort:** M

### F-18 — `harness/loop.py` (506 LOC) + `AUDITOR_INSTRUCTION` are confirmed-dead legacy (seed lead 4)
- **Severity:** P2 quality (dead code, misleads readers + whitepaper)
- **Status:** CONFIRMED
- **Location:** `gemma_forge/harness/loop.py` (whole file), `gemma_forge/harness/agents.py:50-64`
  (`AUDITOR_INSTRUCTION`)
- **Evidence:** `git grep` finds **no** importer of `harness.loop` (the only hit,
  `tools/pentest/verify.py:363`, is the words "the harness loop" in a comment). `AUDITOR_INSTRUCTION`
  is referenced only inside `loop.py` (`:179, :330`) — never by `ralph.py`, `agents.py`'s other
  consumers, or any skill. `loop.py` is an older STIG-only Ralph using raw `AsyncOpenAI` + an Auditor
  role + `virsh`/SSH tools, superseded wholesale by `ralph.py`. The `gemma-forge` entrypoint
  (`pyproject.toml:99` → `cli:main`) is a Phase-0 stub; nothing runs `python -m
  gemma_forge.harness.loop` except its own docstring's usage line. `docs/deferred.md` DEF-22 records
  this exact two-entry-point divergence and defers the delete-vs-keep decision to an ADR.
- **Why it matters:** 506 lines of polished-but-dead harness with a *different* mechanism (Auditor,
  raw OpenAI, no MTP instrumentation) actively confuses "which one is the harness?" and the
  whitepaper narrative — precisely DEF-22's "pain signal."
- **Fix:** delete `loop.py` and `AUDITOR_INSTRUCTION` (and the now-orphaned auditor tool wiring it
  used, if any is loop-only). The MISSION explicitly greenlights this deletion; DEF-22 wanted an ADR
  first — resolve by writing a one-paragraph ADR ("ralph.py is the sole harness; loop.py removed")
  and removing DEF-22 from deferred.md. **Applied in this review** (see commit below) with an ADR
  note flagged in `02-architecture-assessment.md`.
- **Disposition:** APPLIED (commit `74fa8ff`) — deletion is high-confidence, self-contained, tests
  untouched (no test imports loop.py or AUDITOR_INSTRUCTION)
- **Effort:** S

### F-19 — Dream pass silently re-targets a *different* run when the current run has no outcomes
- **Severity:** P3 quality (edge-case mis-attribution)
- **Status:** CONFIRMED
- **Location:** `gemma_forge/dream/pass_.py:808-826` (fallback), then `:888-894` marks that run dreamed
- **Evidence:** If `compute_category_credits(run_id)` returns empty (no `completed`/`escalated`
  `work_items` for the run — e.g. an all-deferred CVE run per F-14, or an all-skipped run), the pass
  "falls back to the most recent run with outcomes", **reassigns `run_id`**, recomputes, and at the
  end sets `dreamed_at = now()` on that *older* run. The idempotency guard checked the original
  run_id; the write lands on a different one.
- **Why it matters:** An older, already-analyzed run can be re-dreamed (its confidences drift by
  another `signal × 0.3`), and the current run is never marked dreamed (so it's eligible to re-run
  the fallback again next time). Compounds with F-14 (all-deferred runs hit exactly this path).
- **Fix:** drop the fallback (a run with no scored outcomes should no-op cleanly), or at least keep
  the idempotency write keyed to the *original* run_id. Fixing F-14 removes the most common trigger.
- **Disposition:** REPORTED
- **Effort:** S

### F-20 — `min_workers`/`select_batch` clutch API is dead; harness never parallelizes (seed lead 3)
- **Severity:** P1 architecture (aspirational infra — wire or delete)
- **Status:** CONFIRMED
- **Location:** `gemma_forge/harness/clutch.py` (`select_batch`:150, `recommend_workers`:134),
  `gemma_forge/harness/task_graph.py:138` (`get_ready_items`), `ralph.py:1311-1319` (only
  `initialize()`+`snapshot()` called)
- **Evidence:** `run_ralph` constructs the `Clutch`, calls `initialize()` and `snapshot()` for the
  `clutch_initialized` event, and never calls `select_batch`/`recommend_workers` again. The outer
  loop is strictly serial (one `selected` rule per iteration). `TaskGraph.get_ready_items` (the
  resource-conflict-aware readiness query `select_batch` depends on) is called **only** from
  `clutch.select_batch`, which is called **only** from tests. So the entire parallel-scheduling
  stack (clutch batch selection + graph readiness + resource-conflict detection + `WorkItem.
  resources`/`depends_on` propagation) is exercised only by unit tests, never in production. ~475 LOC
  of well-written, fully-dead-in-prod concurrency infrastructure.
- **Why it matters:** The whitepaper/demo narrative implies adaptive parallelism ("the clutch");
  the harness delivers none. Readers and the narrative are misled, and the dead API rots (it already
  encodes assumptions — e.g. `select_batch` sorts by success_rate — that no run validates).
- **Fix:** DECISION REQUIRED — wire it (drive the outer loop off `select_batch` with a bounded
  `asyncio.gather` over ready items, respecting `active_resources`) or delete it and keep only the
  `CategoryStats` difficulty read for the `clutch_initialized` telemetry. Full verdict + concrete
  first step in `02-architecture-assessment.md` §parallelism. Warrants an ADR either way.
- **Disposition:** REPORTED (architecture decision; not an edit)
- **Effort:** L (wire) / S (delete)

### F-21 — Stale "SQLite"/"stig.*" docs-in-code (seed lead 10)
- **Severity:** P3 nit (accurate-docs hygiene, explicitly low-value per mission but cheap)
- **Status:** CONFIRMED
- **Location:** `gemma_forge/harness/memory_store.py:9` ("Schema (per skill, in `stig.*`)"),
  numerous `stig.tips`/`stig.lessons_current` literals in docstrings across `memory/retrieval.py`,
  `memory/eviction.py:10`, `memory/tip_writer.py:1,44`, `dream/pass_.py`. The `PostgresMemoryStore`
  default arg `skill: str = "stig"` (memory_store.py:161) and similar defaults across the memory
  modules also quietly assume STIG.
- **Evidence:** memory_store.py's module docstring still frames the schema as `stig.*` though the
  class is skill-parameterized (`self.skill`); the "prior SQLite implementation" note is correct
  history but the "Schema (per skill, in `stig.*`)" line is actively wrong (it's `<skill>.*`).
- **Why it matters:** Low — these are comments. But `skill: str = "stig"` defaults are a mild
  correctness trap: a caller who forgets the arg silently operates on the STIG schema (this is
  arguably a contributing factor to F-12's class of bug).
- **Fix:** correct the docstrings to `<skill>.*`; consider making `skill` a required arg (no default)
  in the memory modules so the schema is always explicit. Docstring edits are safe; removing defaults
  is a small typed change worth doing.
- **Disposition:** REPORTED (docstring part is a candidate cheap APPLY; default-removal is M and
  touches call sites)
- **Effort:** S

### F-22 — `except Exception` audit (seed lead 8): two sites hide real failures; rest are OK
- **Severity:** P2 quality (two genuine masks) / mostly WONTFIX (deliberate best-effort)
- **Status:** CONFIRMED
- **Location:** all `except Exception` in `ralph.py` + `dream/pass_.py` reviewed; the two that matter:
  `ralph.py:1858` and `ralph.py:1733-1751`.
- **Evidence & per-site ruling:**
  - **`ralph.py:1858` — silent `contextlib.suppress(Exception)` around the deferred-branch
    `checkpoint.save("progress")`.** The *success* branch (1907-1925) wraps the identical save with
    try/except that logs a `tool_error` event on failure; the deferred branch swallows it silently.
    A failed progress checkpoint on a deferred item is invisible in the run log — inconsistent and
    real-signal-hiding. **Fix:** mirror the success branch's logged handling. (S)
  - **`ralph.py:1733-1751` — evaluator exceptions are coerced to `FailureMode.HEALTH_FAILURE`.** A
    *bug* in the skill's Evaluator (raises) is indistinguishable from "target is broken" and triggers
    an immediate revert of a possibly-correct fix. It *is* logged (`logger.exception` +
    `tool_error`), so it's not silent, but the triage classification is wrong: an evaluator crash is
    an `EVALUATOR_GAP`/harness error, not a target health failure. **Fix:** add a distinct internal
    failure mode (or at least don't let repeated evaluator crashes look like health failures that
    burn the retry budget reverting good work). (S–M)
  - **Deliberate/OK (WONTFIX):** `912` (XCCDF prefetch optional), `972` (telemetry optional), `1037`
    (tip write best-effort), `1307` (tip-retired catch-up best-effort), `1558` (worker_context
    optional enrichment), `1667/1790/2539` (retrieval logging best-effort), `1909/2024/2056/2098`
    (all log + set a sensible fallback), `2642` (resolve_deferred failure → escalate, logged),
    `2860/2916` (consolidation is explicitly swallow-and-log by design). `dream/pass_.py` 443/481/512
    (judge/parse best-effort), 691/858 (embedding/scoring best-effort). These are correct
    best-effort patterns — do not "tighten" them into crashes.
- **Why it matters:** Only the two flagged sites hide real signal; the mission warned against burning
  budget "tightening" deliberate best-effort catches, so the value here is the *ruling* (most are
  fine) plus the two concrete fixes.
- **Fix:** the two above; leave the rest.
- **Disposition:** REPORTED (the 1858 silent-suppress is a clean cheap fix candidate)
- **Effort:** S

---

## Applied commits (this review branch)

Recorded here as each lands so the ledger is authoritative even if cut off.

- `a77f6a3` — **F-01 + F-06(call site) + F-11**. Skill-agnostic Worker prompt noun
  (`skill.manifest.ui.work_item` instead of literal "STIG rule"); dropped the eager dead
  `categorize_rule(...)` default at the category assignment; removed a discarded bare `time.time()`.
- `51bee07` — **F-03**. Boundary-aware `match_rule_in_response` helper (longest-id-first,
  `(?![\w-])` right boundary, title fallback) wired into rule selection + SKIP; SKIP now scans the
  candidate pool. +9 unit tests (`TestMatchRuleInResponse`).
- `74fa8ff` — **F-18**. Deleted dead `harness/loop.py` (506 LOC) + `AUDITOR_INSTRUCTION`; marked
  deferred.md DEF-22 resolved; flagged the "ralph.py is the sole harness" ADR.

Post-apply baseline: **218 passed** (210 + 8 new routing tests), mypy 45 files clean, ruff clean.

---

*(flush 2 complete — all 11 seed leads ruled on + 11 beyond-seed findings. F-01..F-22.
Next: apply the safe commits — F-11, F-06(1), F-01, F-03 (with tests), F-18 (loop.py deletion).)*
