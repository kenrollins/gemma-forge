---
id: journey-45-memory-only-remembered-failure
type: journey
title: "A Memory That Only Remembered Failure"
date: 2026-07-07
tags: [memory, cross-run-learning, harness, reflexion, audit, bug]
related:
  - journey/43-memory-isnt-reasoning
  - journey/11-the-missing-reflector
  - architecture/02-context-graphs-decision-provenance
one_line: "On the last night with Fable access I turned it loose on the codebase to audit it cold. It found a branch that could never execute: every attempt we persisted to cross-run memory was written with eval_passed=False, hardcoded. The whole project is a memory that lifts a smaller model — and the memory had never once recorded a win. It remembered every way we failed and none of the ways we succeeded."
---

# A Memory That Only Remembered Failure

I had one night of access to Fable left and spent it the way you'd spend a
last hour with a sharper pair of eyes than your own: I pointed it at
GemmaForge cold and told it to find what I'd stopped being able to see. Most
of what came back was the expected texture of a codebase this age — a dead
legacy loop, some triplicated SQL, a 1,900-line function that wants to be
nine. Then it flagged something I had to read three times before it landed,
because the code around it looked completely fine.

## The branch that could never run

The Worker prompt assembles a "cross-run history" for each rule — the record
of what past runs tried on this exact rule, so the model doesn't re-derive a
dead end someone already walked into. The render is unremarkable:

```python
status = "PASSED" if pa.eval_passed else "FAILED"
```

Standard. Show the wins as wins, the failures as failures. Except Fable
traced `eval_passed` back to where those attempt rows are written, at the end
of every rule, and found this:

```python
mem_store.save_attempt(
    ...,
    False,   # individual attempts within a rule are always pre-resolution
    ...,
)
```

Hardcoded `False`. Every attempt we have ever persisted to cross-run memory
was written as a failure — including the ones that *worked*. The `"PASSED"`
half of that ternary has never executed. Not once across 53 runs. It is live
code, syntactically reachable, gated on a value that is set to a constant a
thousand lines away.

> The system that is supposed to learn across runs had never recorded a
> single success. It remembered every way we failed and none of the ways we
> won.

## Why this is worse than a dead branch

A dead branch is a cleanliness problem. This is a *teaching* problem, and it
cuts at the project's spine.

The entire thesis of GemmaForge is that the **system** around a model — the
memory, the reflexion, the cross-run learning — can lift a smaller model to
outcomes it couldn't reach alone. [Journey 43](43-memory-isnt-reasoning.md)
found where that thesis breaks: memory isn't reasoning, and on the hard tail
the 12B had the right lesson and still couldn't execute it. That was an
honest ceiling. This is different, and in a way more damning: the memory
wasn't hitting a ceiling, it was **actively miseducating the model.**

Think about what the next run's Worker actually saw. It asked memory, "what
happened last time on this rule?" and memory handed back a list of failures —
even for rules a prior run had *solved on the first try*. The one piece of
information most likely to help — "here is the approach that actually passed
the checker" — was the one piece the memory was structurally incapable of
storing. We built a system to accumulate hard-won knowledge and wired it to
retain only the scar tissue.

Two smaller bugs fell out of the same seam once we were looking. On success,
the code was still saving a *failure* lesson for the rule it had just
passed — reinforcing the wrong signal. And when a rule ran out its time
budget mid-attempt, that final attempt was dropped from the episodic record
entirely, so the most informative failure — the one where we ran out of road —
never made it to disk either. The memory wasn't just failing to keep wins. At
the edges it was keeping the wrong losses.

## The fix, and what it does not yet prove

The change (commit `4ebddf4`) is small and surgical, which is its own kind of
uncomfortable — the blast radius of the bug was large and the diff to fix it
is not:

- The success branch now appends an episodic entry with `eval_passed=True`,
  so a win is recorded as a win.
- The end-of-rule persistence loop writes the real per-attempt outcome
  instead of a hardcoded `False`.
- The final failed attempt under a tight time budget is retained.

A unit test now asserts that a solved rule round-trips at least one
`eval_passed=True` row and that the `"PASSED"` line actually renders. The
suite is green — 236 tests, mypy and ruff clean.

Here is the honest part. **What's verified is the mechanism, not the
payoff.** I can prove the branch now executes and the win is now stored. I
cannot yet prove that showing the model its past successes measurably lifts
the next run's remediation rate — that claim needs a live STIG run against the
VM, and the memory has to accumulate a run or two of real wins before the
effect, if it exists, would show. That run is the last mile, and it hasn't
happened yet. The hypothesis is clean and testable: a Worker shown "here's
what passed last time" should converge faster and escalate less on
previously-solved rules. We'll know when we run it, and I'll report the number
we get, not the one I'm hoping for.

## What this means for building learning systems

1. **A dead branch and a hardcoded constant, a thousand lines apart, are
   invisible in isolation.** Each half looks correct. The bug only exists in
   the relationship between them. Auditing the render told you nothing;
   auditing the write told you nothing; you had to follow the value across the
   whole file. That is exactly the kind of trace a fresh model with no
   priors will do and a familiar author will skip.
2. **A memory that only stores failure is not a neutral bug — it inverts the
   system's purpose.** If your thesis is "the system teaches the model,"
   audit what the memory actually hands back, not whether the memory
   subsystem "works." Ours worked. It just taught the wrong lesson.
3. **The most dangerous bugs are the ones that look like a design decision.**
   The hardcoded `False` had a plausible comment next to it —
   "attempts are always pre-resolution." A comment is not a proof. It was
   wrong, and the comment is exactly why it survived review for 53 runs.

## Housekeeping

Found during the 2026-07-07 Fable audit; full findings and handoff in
`docs/fable-review/`. Fix landed on branch `fable/review-2026-07-07` as commit
`4ebddf4` (H-03, findings F-04 and F-09). Static- and fast-suite-verified;
behavioral verification pending a live STIG run. The dead `"PASSED"` branch
lived at `gemma_forge/harness/ralph.py`; the hardcoded write was in the
end-of-rule persistence loop of the same file. See also
[journey 46](46-a-skills-name-baked-into-the-engine.md) — the second, quieter
bug the same audit surfaced.
