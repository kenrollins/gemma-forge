# Seed Findings — Opus recon handover (2026-07-07)

**Purpose.** This is pre-computed reconnaissance so the Fable review starts at *judgment*, not
discovery. Every item below was found by an Opus recon pass reading the actual code. Treat them as
**leads to verify and deepen**, not gospel — some may be stale. Where an item says `SUSPECTED`,
confirm against current code before acting. Where it says `CONFIRMED`, it was checked this session.

Do **not** spend cycles re-deriving what's in this file. Spend them confirming, extending, and
finding what this pass missed.

---

## Quality baseline (CONFIRMED, 2026-07-07)

- **~25k LOC Python**, 79 tracked `.py` files. 15 test files, ~3.9k test LOC.
- **`mypy` is clean**: "Success: no issues found in 46 source files."
- **`ruff` is clean**: no violations reported.
- **Only 9 TODO/FIXME/HACK/XXX markers** in the Python tree.
- Tooling is pinned: `ruff==0.15.9`, `mypy==1.20.0`, `pytest>=8,<9`. `requires-python = ">=3.11"`.

**Implication:** hygiene is already good. Fable's value is **NOT** lint/style/type cleanup — it is
architecture, correctness, dead code, duplication, and the skill-agnostic thesis. Do not burn budget
on things the linters already own.

---

## Harness map (from Opus recon; file:line are leads to confirm)

**Risk concentrates in one place: `gemma_forge/harness/ralph.py` (2,941 LOC).**

### Top-tier leads (P0 candidates)

1. **God function.** `run_ralph` spans roughly `ralph.py:873-2808` — a ~1,900-line function doing
   hydration, outer/inner loops, triage, reflection, re-engagement, deferred resolution,
   persistence, and consolidation all inline. This is the single biggest structural risk. Good
   *extractable* helpers already exist nearby (`assemble_prompt` ~103, `parse_architect_verdict`
   ~458, `detect_plateau` ~511; `EpisodicMemory`/`SemanticMemory`/`RunState` ~169-624). CONFIRMED it
   is very large; exact boundaries are leads.

2. **STIG hardcoding inside a "skill-agnostic" harness** (contradicts the core project thesis —
   see memory `feedback_general_purpose_harness`):
   - `categorize_rule` (~ralph.py:279) and `SemanticMemory.ALWAYS_BANNED` (~ralph.py:242) are
     STIG-specific but live in the harness. `categorize_rule` is marked deprecated yet is still the
     fallback at ~ralph.py:1439. SUSPECTED.
   - `gemma_forge/dream/pass_.py` hardcodes `SET search_path TO stig` (~lines 140, 260, 465) and
     opens its own `psycopg.connect(...)` bypassing the `db.py` pool, despite taking a `skill`
     param. SUSPECTED — this is both a skill-agnostic violation and a connection-management smell.

3. **Aspirational parallelism.** `harness/clutch.py` (191 LOC, adaptive concurrency) and
   `harness/task_graph.py` (284 LOC, DAG scheduler) are well-written but **largely unused** —
   `run_ralph` runs strictly serial and never calls `clutch.select_batch` / `graph.get_ready_items`
   (the graph is used only for `mark_*`/visualization). SUSPECTED. Decision needed: **wire it or
   delete it.** Dead-but-polished infra misleads readers and the whitepaper narrative.

4. **Dead legacy path.** `harness/loop.py` (506 LOC) is an older STIG-only Ralph loop using raw
   `AsyncOpenAI` + an Auditor role + `virsh` snapshots, duplicating ralph.py's flow with different
   mechanics. `agents.py`'s `AUDITOR_INSTRUCTION` is referenced **only** by loop.py.
   **CONFIRMED dead:** `git grep` finds no real importer of `harness.loop` (only a self-reference in
   its own module docstring). Candidate for deletion (and `agents.py` shrinks with it).

5. **Triplicated SQL.** The follow-modifier `CASE` SQL is duplicated verbatim across
   `memory/retrieval.py` (~138), `memory/eviction.py` (~110), and `dream/pass_.py` (~168). Prime
   dedup target — one helper, three call sites. SUSPECTED (verify the three are truly identical).

### Second-tier leads (P1 candidates)

6. **Fragile agent selection.** Architect→rule routing uses substring matching
   (`rule_id in arch_resp`, ~ralph.py:1431-1436). Brittle; a rule id that is a substring of another
   will mis-route. SUSPECTED.

7. **Two parallel Reflector memory paths.** Reflector output is scraped by inline
   `startswith("BANNED:")` (~ralph.py:2234-2268) *and* parsed as structured `TIPS_JSON`. Two code
   paths writing memory from one agent's output — reconcile to one. SUSPECTED.

8. **Broad `except Exception` swallowing** throughout ralph.py — audit which ones hide real
   failures vs. which are deliberate best-effort. SUSPECTED; needs per-site judgment.

9. **`attempts.approach` truncated to 500 chars** (`memory_store.py:299`) forces an acknowledged
   `K=5` positional hack in `dream/pass_.py:_attach_fix_scripts` (~569) to reconstruct
   attempt→tip linkage from JSONL. Root-cause the truncation instead of the downstream hack.
   SUSPECTED.

10. **Stale docs-in-code.** `memory_store.py` docstrings/comments still say "SQLite"/"stig.*"
    (~lines 1-20, 253) though it is now Postgres and skill-parameterized. Cheap, high-signal fix.
    SUSPECTED.

11. **Hand-rolled tool schema.** `models/vllm_llm.py:_tools_to_functions` (~189) hand-parses
    docstrings/signatures into JSON schema — fragile across ADK versions. SUSPECTED.

### The parts that are GOOD (don't "fix" these)

- `harness/interfaces.py` (415) — clean Protocol boundary (WorkQueue/Executor/Evaluator/Checkpoint/
  SkillRuntime). This is the well-designed core; the LLM-vs-deterministic split lives here and is
  mostly crisp.
- `memory/reflector_parser.py`, `memory/tip_writer.py` — clean parse + writer.
- `harness/ordering.py`, `harness/db.py`, `observability/otel.py`, `skills/base.py`,
  `skills/loader.py` — low risk.

### Single-run data flow (for orientation)

`main → run_ralph`: load skill + `_build_skill_runtime` (dynamic import) → `mem_store.start_run` →
cross-run hydration (bans/lessons/category stats) → checkpoint preflight → `work_queue.scan()` →
`TaskGraph` → **outer loop**: Architect selects rule (LLM) → **inner loop**: assemble budgeted
Worker prompt (episodic + semantic + cross-run tips) → Worker calls `apply_fix` → `evaluator.evaluate()`
(deterministic) → triage (PASS→checkpoint+success-Reflector; deferrable→pending_verification;
FAIL→diagnostics+restore+Reflector+every-N Architect re-engagement) → escalate on budget → persist.
Post-loop: `resolve_deferred` → `end_run` → `_run_auto_consolidation` (dream credit-assignment +
eviction sweep).

---

## Skill authoring contract (for the skill-strategy track)

**Anatomy** (`docs/adding-a-skill.md:50-63`, enforced by `skills/base.py:SkillManifest`):

| Item | Required? | Role |
|---|---|---|
| `skill.yaml` | yes | Manifest: identity, `runtime:`, `prompts:`, `tools:`, `validators:`, `ordering_constraints:`, `ui:` |
| `runtime.py` | yes | `build_runtime(harness_cfg) -> SkillRuntime` bundling the 5 interfaces |
| `prompts/{architect,worker,auditor}.md` | yes | Role system prompts (lazy-loaded) |
| `prompts/reflector.md` | optional | Falls back to harness default |
| `prompts/tip_follow_judge.md` | optional | Only pentest + stig ship one |
| `validators/*.yaml` | optional | Declarative shell health gates |
| `DESIGN.md` | optional | Design notes (cve-response only) |

**Interface:** discovery via `skills/loader.py:discover_skills()` (scans `skills/*/skill.yaml`);
`load_skill(name)`; `find_skill_dir_by_schema()` maps Postgres schema→dir for dream/eviction.
Runtime instantiated by `ralph.py:_build_skill_runtime` (~844-870) via `importlib` calling the
manifest-declared builder. **No `if skill_name ==` branching anywhere** — the contract is honored
today (the STIG hardcoding in items 2 above is the exception that proves it, and is the bug).
Skills implement 5 Protocols in `interfaces.py`: `WorkQueue.scan`, `Executor.apply/get_agent_tools`,
`Evaluator.evaluate/signal_for/metadata`, `Checkpoint`, `SkillRuntime` bundle.

**What makes a domain a GOOD fit** (the rubric — all existing good skills share these):
1. **Deterministic, verifiable outcome** — a re-scan/re-test gives a binary or high-confidence
   signal (OpenSCAP re-scan, Vuls re-scan, msf session/RCE, precision/recall).
2. **A revertible target** — libvirt snapshot, or text-file snapshots (detection-tuning).
3. **Decomposable work items** with stable identity + category (270 STIG rules, 44 CVEs).
4. **Idempotent apply** guarded by a health gate.
5. Irreversible/deferred steps (reboot, propagation) modeled via `resolve_deferred`, not excluded.
   Weaker fit = graded/judgment signals (pentest, detection-tuning) — still work, need higher
   eviction thresholds.

**Validators mechanism:** `ValidatorConfig = {name, command, success_pattern, failure_pattern}`
(`base.py:25-31`). A validator is a shell command whose stdout is regex-matched; it is the
**Auditor's revert gate** — failing the pattern → `FailureMode.HEALTH_FAILURE` → immediate revert,
independent of the domain check. Graded skills declare `validators: []` and assert health inside the
Evaluator.

**Skill maturity (2026-07-07):**
- **stig-rhel9** — anchor/complete. 859-line runtime, full prompts, validators, ordering.
- **cve-response** — complete MVP (`status: mvp`). 1015-line runtime, 468-line `DESIGN.md`.
- **network-pentest** — near-complete (`v0.0.1`). 986-line runtime, richest prompt set (5 roles),
  no host validators by design. (Large `tools/pentest/` subtree, ~4k LOC — its own review surface.)
- **detection-tuning** — `status: friday-night-slice`. Partial: eval helpers but **no runtime.py, no
  prompts on disk, one hardcoded work item**.
- **rotate-ssh-keys** — explicit **STUB**. 10-14 line placeholder prompts, no runtime.py.

---

## Project context Fable should honor (from Ken's memory)

- **The architecture pattern is the message, not any single use case.** Improvements must be
  skill-agnostic — if it only helps STIG, it belongs in the skill, not the harness.
- **Non-determinism has a cost.** Deterministic code belongs where correctness must be trustable;
  don't propose turning trustable deterministic checks into LLM calls.
- **Document decisions as ADRs** (`docs/adr/NNNN-*.md`). If the review implies an architectural
  decision, note that it warrants an ADR (don't write the ADR unless it's cheap and clearly right).
- **The developer journal is the most valued artifact.** If the review surfaces a good story
  (a real bug, an a-ha), flag it as journal material in the handoff.
