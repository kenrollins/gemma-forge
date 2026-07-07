# PROGRESS — Fable review checkpoint ledger

> Fable updates this after every finding and every commit. If Fable is cut off, this file plus the
> four output files are the complete state of the review. A resuming model reads this first.

## Baseline (Phase 0)
- Branch: `fable/review-2026-07-07` — created from `main` (afffdb2). All commits go here, never main.
- `pytest -m "not slow"`: **GREEN** — 210 passed, 28 deselected (slow), 12.6s.
  Gotchas for future models: (1) activate `.venv/` first (`source .venv/bin/activate`) — bare shell
  is pyenv 3.13 with no project deps. (2) Live-DB tests read `PG_HOST` from `.env`, which had a
  **stale container IP** (172.21.0.4; supabase-db is now 172.21.0.12 on supabase_default). Run with
  `PG_HOST=172.21.0.12 pytest ...` or fix `.env`. Without it, each DB test burns a 30s pool timeout
  → the suite looks hung. Environment issue, not code red.
- `mypy gemma_forge`: **GREEN** — "Success: no issues found in 46 source files"
- `ruff check .`: **GREEN** — "All checks passed!"
- `ruff format --check .`: **GREEN** — 79 files already formatted
- `interfaces.py` skimmed: clean 5-Protocol boundary (WorkQueue/Executor/Evaluator/Checkpoint/SkillRuntime)
  plus OutcomeSignal/EvalResult/DeferredItemOutcome. Confirmed the good core; not touching it.

**Phase 0 done** (modulo pytest result pending — will backfill the line above).

## Phase status — ALL PHASES COMPLETE
- [x] Phase 0 — orient & baseline — ALL GREEN (pytest 210 passed / mypy / ruff / format)
- [x] Phase 1 — code findings (`01-code-findings.md`) — **22 findings F-01..F-22**, all 11 seed
      leads ruled on + 11 beyond-seed. 4 commits applied (baseline now 218 passed, mypy 45, ruff clean).
      All core modules read fully: ralph.py, memory_store.py, retrieval.py, eviction.py, dream/pass_.py,
      clutch.py, agents.py, base.py, vllm_llm.py, interfaces.py.
- [x] Phase 2 — architecture (`02-architecture-assessment.md`) — 9-step run_ralph decomposition plan
      (LoopContext + 8 leaf extractions, per-step signatures/tests); clutch verdict (delete scheduling,
      keep difficulty model); memory coherence (V1→V2, dream-pass schema bug); 4 ADRs named.
- [x] Phase 3 — skill strategy (`03-skill-strategy.md`) — 5-property scorecard; 8 ranked skills;
      top-3 sketches (cis-k8s, config-drift, cert-hygiene) with skeleton skill.yaml; stub verdict
      (finish detection-tuning, cut rotate-ssh-keys).
- [x] Phase 4 — handoff queue (`04-handoff-queue.md`) — 3 DONE + 15 ordered TODO (H-01..H-15),
      dependency-aware, each with acceptance criteria; ADR list; journal material flagged.

## Commits landed on the review branch
- `a77f6a3` — fix(harness): make run_ralph rule path skill-agnostic; drop dead code (F-01/F-06/F-11)
- `51bee07` — fix(harness): boundary-aware Architect→rule routing (F-03) + 9 tests
- `74fa8ff` — refactor(harness): delete dead legacy loop.py + AUDITOR_INSTRUCTION (F-18); DEF-22 resolved
- `bd3d3b1` — docs(review): the four Fable review deliverables + PROGRESS
- `1448fda` — fix(harness): promote deferred items' work_items outcome after resolution (H-02/F-14) + DB test
- `7c2d6b9` — docs(review): checkpoint H-02 done; IMPLEMENT ledger
- `4ebddf4` — fix(harness): persist winning attempts; unbreak dead [PASSED] branch (H-03/F-04, +F-09) + DB test
- `7774173` — docs(review): checkpoint H-03 done
- `32b775d` — refactor(harness): remove STIG categorize_rule from harness (H-08a/F-06) + relocated tests
- `cc799cc` — refactor(harness): make safety bans skill-declared, not harness-hardcoded (H-08b/F-06)
- `24d1501` — docs(review): checkpoint H-08 done; file H-16
- `124d331` — fix(dream): route dream pass through pooled per-skill role; kill hardcoded stig (H-01/F-12,F-13)

## IMPLEMENT phase (2026-07-07 continuation) — cashing findings into fixes — COMPLETE
- [x] **H-02** (F-14) — deferred work_items promotion — commit `1448fda`. Static + fast-suite verified
      (219 passed); live CVE-run acceptance pending.
- [x] **H-03** (F-04, +F-09 incidental) — persist winning attempts / unbreak dead `[PASSED]` branch —
      commit `4ebddf4`. Static + fast-suite verified (220 passed); live-run acceptance pending.
- [x] **H-08** (F-06) — relocate STIG policy out of harness — commits `32b775d` + `cc799cc`. Harness
      grep-clean of SCAP categorization + ban regexes; safety bans now skill-declared. 226 passed.
      Discovered `validate_script` has no caller → filed **H-16** (wire the safety gate).
- [x] **H-01** (F-12/F-13, P0) — dream pass through pooled per-skill role — commit `124d331`. All
      `search_path TO stig`/`forge_admin`/`psycopg.connect` gone; skill-parameterized. Static-only
      (236 passed, new no-DB wiring test); **live CVE-run acceptance pending** (must update cve.*, not stig.*).

## Where I stopped and why
- **Review phase complete + IMPLEMENT phase complete.** All four IMPLEMENT.md items landed:
  H-02 ✓ (`1448fda`) → H-03 ✓ (`4ebddf4`) → H-08 ✓ (`32b775d`+`cc799cc`) → H-01 ✓ (`124d331`).
- Final baseline: **236 passed**, 28 deselected (slow), mypy 45 files clean, ruff clean.
- **What still needs a human/live run** (all documented in the handoff DONE block): H-01, H-02, H-03
  are static + fast-suite verified but their behavioral acceptance needs a live CVE/STIG run
  (VM+Vuls+Postgres+Neo4j) — none of that was runnable tonight. The logic is verified statically;
  the run is the last mile.
- New handoff item filed during the work: **H-16** (wire the now-parameterized but uncalled
  `validate_script` safety gate into the Worker apply path).
- Remaining handoff queue for the next model: H-04, H-05, H-06, H-07, H-09, H-10, H-11, H-12
  (run_ralph decomposition, L), H-13..H-16, plus the 4 ADRs. Nothing left half-done; no blind edits
  on the god function beyond the localized, tested fixes.

## Opus follow-on session (2026-07-07 later) — contained fixes + first live run
- **Env fixed:** stale `.env` `PG_HOST` `172.21.0.4` → `172.21.0.12` (current supabase-db IP);
  backup `.env.bak-prefable`. Full suite now runs without the 30s-per-DB-test hang.
- **Contained fixes landed** (all green, 235 passed / mypy 45 / ruff clean; see handoff DONE block):
  `d3683e2` H-04 · `ade3a03` H-06 · `0934aa8` H-10 · `ee402f1` H-11 · `e01dda9` H-14 · `1f46968` H-15(partial).
  Plus journal `217edc6` (entries 45-46).
- **H-16 reclassified** out of "contained": wiring `validate_script` is a tool-execution-boundary
  design change (the fix_script runs inside the skill's module-level `apply_fix`; bans aren't threaded
  there) — moved to the focused-effort bucket.
- **Focused-effort bucket (deliberately NOT rushed before the run):** H-05 (ADR + comparison run),
  H-07 + H-09 (fold into H-12 per arch §1), H-12 (decomposition), H-13 (detection-tuning), H-15
  remainder, H-16. Rationale: god-function surgery before a verification run risks the run.
- **FIRST LIVE RUN LAUNCHED:** STIG (`--skill stig-rhel9`), VM reset to golden baseline first.
  Run log `runs/run-20260707-025100.jsonl`, console `logs/stig-run-fable-review.log`, memory run
  `61408e2e`. Initial scan = **263 failing rules**; boundary-aware routing (H-00b) selecting cleanly;
  startup confirmed the H-01 pooled per-skill role live (`role=forge_stig search_path=stig`). This run
  exercises H-03/H-04/H-06/H-08 on the STIG path and regression-checks that H-01 didn't break the
  anchor. NOTE: it does **not** test H-01/H-02 behavioral acceptance — those still need a live **CVE**
  run (the schema-per-skill + deferred-learning paths).
