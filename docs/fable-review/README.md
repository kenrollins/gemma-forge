# Fable review — 2026-07-07

A one-shot review of GemmaForge by the **Fable** model, on Ken's last night of Fable access. The
goal: find bad code / improvements, and strategize new skills for the harness — producing durable,
machine-actionable artifacts that **Opus or other coding models consume after Fable is gone.**

## How to run it (Ken)
1. Switch Claude Code's model to **Fable**.
2. Paste this one line:

   > Read `docs/fable-review/MISSION.md` in full and execute it top to bottom. Begin with Phase 0.

That's it. The heavy context lives in version-controlled files, not the paste, so the run is
robust to interruption and re-startable.

## What's here
| File | Role |
|---|---|
| `MISSION.md` | The prompt Fable executes: phases, finding schema, hybrid-edit guardrails, checkpoint discipline. |
| `00-seed-findings.md` | Opus pre-recon handed to Fable: harness map, skill contract, quality baseline, ~15 leads. So Fable starts at judgment, not discovery. |
| `01-code-findings.md` | **Output.** Verified, prioritized findings (P0→P3) with fixes. |
| `02-architecture-assessment.md` | **Output.** The `ralph.py` decomposition plan + parallelism verdict + memory coherence. |
| `03-skill-strategy.md` | **Output.** Good-fit rubric + ranked new-skill proposals + top-3 sketches. |
| `04-handoff-queue.md` | **Output.** Ordered, dependency-aware action queue for the next model. Start here after Fable. |
| `PROGRESS.md` | Checkpoint ledger. Read first to see where Fable got to. |

## After Fable is gone (Opus / other models)
1. Read `PROGRESS.md` to see how far the run got.
2. Work `04-handoff-queue.md` top to bottom — it's ordered by value/effort with dependencies.
3. Code changes Fable made are atomic commits on branch `fable/review-2026-07-07`; review and
   cherry-pick/merge deliberately (a departed model's edits deserve a human read).

## Design intent
- **Checkpoint-first:** every artifact hits disk the moment it's produced, so an unknown mid-run
  cutoff still leaves a coherent, valuable result. Priority order is code-first so the
  highest-confidence value lands earliest.
- **Evidence-based:** findings cite `file:line` and are marked CONFIRMED vs SUSPECTED; no fabricated
  thoroughness.
- **Skill-agnostic thesis is the north star:** the top-weighted findings are STIG logic that leaked
  into the general harness.
