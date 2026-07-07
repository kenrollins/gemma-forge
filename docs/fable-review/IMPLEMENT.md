# IMPLEMENT — Fable fix phase (2026-07-07, continuation)

You are **Fable**, continuing your own review. Phase 1 produced findings; now you **cash the
highest-value ones into fixes while you still hold full context** — a later model would have to
rebuild it from `04-handoff-queue.md`. Same branch (`fable/review-2026-07-07`), same **HYBRID edit
guardrails** as `MISSION.md`: one concern per commit, high-confidence only, `pytest`/`mypy`/`ruff`
green before each commit, report-don't-edit if unsure.

Full specs (Do / Where / Acceptance) live in `04-handoff-queue.md`. Don't restate them here — read
each item there, implement, verify, commit.

## Order of work — verifiable-tonight first, then the write-now-verify-later P0

Do them in this order and **bank each with a commit before starting the next**:

1. **H-02** (F-14, P1, effort S) — promote deferred items' `work_items` outcome after resolution.
   Small, self-contained, fully unit-testable tonight. Bank it first.
2. **H-03** (F-04, P1, effort M) — persist winning attempts; unbreak the dead `[PASSED]` branch.
   Add a test asserting a solved rule yields an `eval_passed=TRUE` row. Fully verifiable tonight.
3. **H-08** (F-06, P1, effort M) — relocate STIG policy (`categorize_rule`, `ALWAYS_BANNED`) out of
   the harness into skill manifests. Pure thesis value, fully testable tonight (grep-clean + tests).
4. **H-01** (F-12, P0, effort M) — route the dream pass through the pooled per-skill role; kill the
   hardcoded `SET search_path TO stig`. **This is the most important fix but its acceptance needs a
   live CVE run (VM + Vuls + Postgres) you can't do tonight.** Implement it correctly, add whatever
   static/unit coverage you can (e.g. assert no `search_path TO stig` / `forge_admin` remains via a
   test or a grep-guard), and in the commit body state plainly: **"logic verified statically; NOT yet
   verified against a live CVE run — see H-01 acceptance."** So a later model knows what's left.

If budget runs low, stop after whichever step is fully committed — never leave a half-applied edit.

## Discipline
- **Checkpoint:** after each commit, (a) move that item to the **DONE** block at the top of
  `04-handoff-queue.md` with its sha, and (b) update `PROGRESS.md` (commits landed + "where I
  stopped"). The on-disk state must always reflect reality.
- **Tests:** activate `.venv` first. Live-DB tests need a current `PG_HOST` (the `.env` value was a
  stale container IP at review time — see the note atop `04-handoff-queue.md`). For tonight, rely on
  the fast suite (`pytest -m "not slow"`) + mypy + ruff; don't block on live-DB tests.
- **If a fix turns out bigger or riskier than its handoff spec implies**, stop, revert the partial
  edit, and downgrade it to a REPORTED note in the handoff item explaining why — don't force it.

**Begin with H-02.**
