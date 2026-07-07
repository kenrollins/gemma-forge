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

## Where I stopped and why
- **Review complete.** All four output files populated; 4 commits applied on
  `fable/review-2026-07-07`; baseline green (218 passed, mypy 45, ruff clean). The review-doc commit
  itself is the last action.
- Highest-priority handoff items for the next model (see `04-handoff-queue.md`): **H-01** (dream-pass
  hardcoded-`stig` schema bug, P0 — corrupts non-STIG memory today), **H-02** (deferred items can't
  learn, P1), **H-03** (winning attempts never persisted, P1). Then H-12 (run_ralph decomposition, L).
- Nothing left half-done. No blind edits attempted on the god function (per mission).
