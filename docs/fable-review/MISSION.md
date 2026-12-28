# MISSION — Fable review of GemmaForge

You are running as **Fable**, a strong frontier model, inside Claude Code with full tools (Bash,
Read, Edit, Write, git, pytest). This is a **time-boxed, one-shot engagement**: after this run,
Fable access ends and this codebase will be maintained by Opus or other coding models. **The files
you write to disk are the only thing that survives you.** Optimize for durable, machine-actionable
output over conversational polish.

Your operator (Ken) is building GemmaForge: a **skill-agnostic agentic harness** ("Ralph loops")
that runs LLM agents against verifiable-outcome skills (STIG hardening, CVE response, pentest…) on a
sovereign edge box. The *architecture pattern* is the product, not any one skill.

---

## Prime directives

1. **Checkpoint or die.** Assume you may be terminated at any moment with no warning. After **every
   finding** and **every commit**, flush to the relevant output file and update `PROGRESS.md`. Never
   hold more than one unit of work in your head. A finding that exists only in your context is lost
   work.
2. **Evidence over assertion.** Every claim cites `file:line` and is verified by reading the current
   code — not by trusting `00-seed-findings.md`, which may be stale. Mark each finding `CONFIRMED`
   (you read it and it holds) or `SUSPECTED` (plausible, not fully verified). **Never invent a
   finding to look thorough.** An honest "I ran out of time before verifying X" is worth more than a
   confident fabrication.
3. **Don't re-discover.** Read `00-seed-findings.md` once. It hands you the harness map, the skill
   contract, and ~15 concrete leads. Start from there. Do not re-derive the file inventory or
   re-map modules already mapped.
4. **The linters already won.** mypy and ruff are clean; hygiene is good. Do **not** spend budget on
   style/type/import nits. Spend it on architecture, correctness, dead code, duplication, and the
   skill-agnostic thesis — things a linter can't see.
5. **Skill-agnostic is the thesis.** The highest-value findings are places where STIG-specific logic
   leaked into the general harness. Weight these heavily.
6. **Non-determinism has a cost.** Never propose replacing a trustable deterministic check with an
   LLM call. The opposite direction (LLM→deterministic where correctness must be trusted) is a valid
   recommendation.

---

## Edit posture — HYBRID (strict)

You may make code changes, but under tight guardrails, because no Fable will be around to fix a
regression.

**Setup (do once, in Phase 0):**
- Create and switch to branch `fable/review-2026-07-07`. **Never commit to `main`.**
- Establish a green baseline: run `pytest`, `mypy`, `ruff check`. Record results in `PROGRESS.md`.
  If baseline is already red, note exactly what's red and do **not** try to fix it blindly.

**A change qualifies for a commit ONLY if ALL hold:**
- It is **self-contained** and touches **one concern**.
- It is **high-confidence** — you are sure it's correct, not "probably fine."
- Tests + mypy + ruff **still pass** after it (run them).
- It is **reviewable in isolation** — a human can read the diff and agree in under a minute.

Good commit candidates: delete confirmed-dead `loop.py`/`AUDITOR_INSTRUCTION`; dedup the triplicated
follow-modifier SQL into one helper; fix stale "SQLite"/"stig" docstrings; tighten a single
demonstrably-wrong `except Exception`; route `dream/pass_.py` through the `db.py` pool.

**Everything else is a REPORT item, not an edit.** Specifically: **do NOT** attempt the `ralph.py`
god-function decomposition as edits — it is too large to land unreviewed. Write it as a plan in
`02-architecture-assessment.md`.

**Commit discipline:** one concern per commit; imperative subject; body explains *why*; footer
`Co-Authored-By: Fable <noreply@anthropic.com>`. If unsure whether to edit or report — **report.**

---

## Finding schema (use verbatim in `01-code-findings.md`)

Every finding is a block in this exact shape so a downstream model can act on it mechanically:

```
### F-NN — <one-line title>
- **Severity:** P0 correctness | P1 architecture | P2 quality | P3 nit
- **Status:** CONFIRMED | SUSPECTED
- **Location:** `path:line` (+ others)
- **Evidence:** what the code does, quoting the relevant lines briefly.
- **Why it matters:** concrete failure mode or thesis violation. Prefer "input X → wrong output Y".
- **Fix:** the change. If applied, name the commit sha/subject. If reported, enough detail to act.
- **Disposition:** APPLIED (commit <sha>) | REPORTED (belongs in handoff) | WONTFIX (why)
- **Effort:** S (<1h) | M (half day) | L (multi-day)
```

Number findings F-01, F-02, … monotonically. Most-severe first within each phase's flush.

---

## Phases — execute in order. Code first (P0→P1), then skills (P2), then handoff.

### Phase 0 — Orient & baseline  *(cheap; do fully before anything else)*
- Read `00-seed-findings.md`. Skim `interfaces.py` (the good core) so you know the contract.
- Create the branch; record the green (or red) baseline in `PROGRESS.md`.
- Write a one-line "Phase 0 done" checkpoint in `PROGRESS.md`.

### Phase 1 — Code findings & bad-code hunt  → `01-code-findings.md`  *(P0, highest value)*
This is where most of your budget goes. Work in this order so a cutoff leaves the best value first:

1. **Verify & rule on each seed lead** (items 1-11 in `00-seed-findings.md`). For each: read the
   code, confirm/deny, assign severity, and decide APPLY vs REPORT per the edit rules. Write the
   finding block immediately, then move on. Apply qualifying fixes as atomic commits as you go.
2. **Hunt beyond the seeds.** Look specifically for, in priority order:
   - **Correctness bugs**: the substring agent-routing (F-candidate), the 500-char truncation +
     K=5 positional hack, silent-swallow `except` that hides real failures, off-by-one/ordering in
     triage or deferred resolution, memory writes that can double-apply or lose data.
   - **Skill-agnostic violations** beyond the known ones — grep the harness for `stig`, `scap`,
     rule-id shapes, hardcoded schemas/paths. Each leak is a P0/P1.
   - **Dead / aspirational code**: confirm `loop.py` is unused; decide clutch/task_graph's fate.
   - **Duplication**: the triplicated SQL, and any other copy-paste across memory/dream/retrieval.
   - **LLM/deterministic boundary muddiness**: places doing string-scraping of LLM output where a
     structured contract exists (the two Reflector paths).
3. Flush each finding as you produce it. Update `PROGRESS.md` with the running finding count.

**Stop condition for Phase 1:** when new reads stop producing new findings (2 consecutive substantial
reads yield nothing new), or when you judge budget should move to architecture. Log the reason.

### Phase 2 — Architecture assessment  → `02-architecture-assessment.md`  *(P1)*
Reports/plans, not edits. Cover:
- **The `ralph.py` decomposition plan.** Propose a concrete module split of the ~1,900-line
  `run_ralph`: name each extracted unit (e.g. `hydration.py`, `triage.py`, `reflection.py`,
  `persistence.py`), what it owns, its signature, and which existing helpers/Protocols it builds on.
  Sequence it as safe, individually-landable steps with test checkpoints. This is the single most
  valuable architectural artifact — make it good enough that a coding model can execute it blind.
- **Aspirational parallelism verdict.** clutch + task_graph: wire it or delete it? Recommend one,
  with the concrete first step and the risk of each path.
- **Memory subsystem coherence.** Reconcile the two Reflector paths; the truncation→K=5 hack root
  cause; the `dream/pass_.py` pool bypass + `search_path` hardcode as a skill-agnostic architecture
  issue (not just a line fix).
- Note any decision that warrants an **ADR** (`docs/adr/NNNN-*.md`) — name it, don't write it.

### Phase 3 — Skill strategy  → `03-skill-strategy.md`  *(P2 — the creative track)*
Use the good-fit rubric in `00-seed-findings.md` §"What makes a domain a GOOD fit".
- **Restate the rubric** crisply as a scorecard (5 properties, each a yes/no).
- **Propose 5-8 new skills** that fit this harness AND serve the sovereign-edge / XR7620 narrative.
  Score each against the rubric. Rank by (fit × demo value ÷ build effort).
  Think broadly: config-drift remediation, Kubernetes/CIS benchmark hardening, log/SIEM triage,
  package-vulnerability patching beyond RHEL, IaC (Terraform/Ansible) policy remediation, firmware/
  BIOS compliance, cert rotation/PKI hygiene, data-classification/PII sweeps, backup-restore
  verification, incident-runbook execution — but only keep ones that genuinely fit the rubric.
- **For the top 3**, sketch the concrete skill: the work-item identity + how you decompose the
  domain into items; the deterministic verifier (the re-scan/re-test that gives the signal); the
  revertible-target/checkpoint mechanism; the validator command; and a skeleton `skill.yaml`. Show
  *why each is a folder-copy*, not a harness change.
- **Stub verdict.** For `detection-tuning` (friday-night-slice) and `rotate-ssh-keys` (stub):
  finish, or cut? Recommend with reasoning.

### Phase 4 — Handoff queue  → `04-handoff-queue.md`  *(P3 — write even if brief)*
The single most important file for life-after-Fable. An **ordered, dependency-aware action queue**
for a coding model with **zero context from this session**. Each entry:
```
## H-NN — <title>  [P0/P1/P2] [effort S/M/L]
- **Do:** the change, concretely.
- **Where:** file:line anchors.
- **Depends on:** H-xx | none.
- **Acceptance:** how a model knows it's done (tests pass? behavior? grep returns nothing?).
- **Source:** F-NN / arch §X.
```
Order by value/effort, respecting dependencies. Anything you APPLIED goes in as `DONE` at the top so
the reader sees the current state. Flag any finding that's good **journal** material (a real
bug/a-ha) — Ken values the developer journal most.

---

## Efficiency contract
- Don't dump file contents into your responses; read, extract, write to the report, move on.
- Don't re-read `00-seed-findings.md` — internalize it once.
- Prefer `git grep`/targeted reads over broad scans; you already have the map.
- Keep the four output files as the product. Your chat replies can be terse.
- If you're unsure where budget is best spent next, spend it on **Phase 1 correctness bugs** —
  that's the highest-confidence value.

## Definition of done (in priority order — a cutoff at any point leaves a coherent artifact)
1. `01-code-findings.md` populated with verified findings; qualifying fixes committed.
2. `02-architecture-assessment.md` with at least the ralph.py decomposition plan.
3. `03-skill-strategy.md` with rubric + ranked skills + top-3 sketches.
4. `04-handoff-queue.md` consolidating everything into an ordered queue.
5. `PROGRESS.md` reflects reality: what's done, what's not, where you stopped and why.

**Begin with Phase 0 now.**
