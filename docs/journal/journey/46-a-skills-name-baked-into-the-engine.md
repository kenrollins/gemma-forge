---
id: journey-46-skills-name-baked-into-the-engine
type: journey
title: "A Skill's Name, Baked Into the Engine"
date: 2026-07-07
tags: [skill-agnostic, memory, consolidation, harness, multi-tenant, audit, bug]
related:
  - journey/45-a-memory-that-only-remembered-failure
  - journey/07-skills-system
  - architecture/00-system-architecture
one_line: "The same Fable audit found a second bug, quieter and structurally worse: the dream pass — the consolidation engine that does cross-run credit assignment — opened its own connection and ran SET search_path TO stig six times, despite taking a skill parameter. Every non-STIG run had been consolidating into STIG's memory. The skill-agnostic thesis was pristine at the front door and violated three layers down, where nobody was looking, because STIG was always the skill we tested."
---

# A Skill's Name, Baked Into the Engine

[Journey 45](45-a-memory-that-only-remembered-failure.md) was the loud bug
from the Fable audit — a memory that only remembered failure, the kind of
thing that makes you wince because it touches the whole point of the project.
This is the quiet one. It's worse. It sat at the deepest layer of the system,
it produced no error, no crash, no wrong-looking output, and it silently
violated the single claim the entire architecture is built to make.

## The claim, and where it held

GemmaForge's product is not any one skill. It's the assertion that the harness
is **skill-agnostic** — that adding a new domain (CVE response, pen-testing,
config drift) is a folder copy, not a code change, because nothing in the
harness knows or cares which skill it's running. We've been careful about this
at the seams. The skill loader discovers skills by scanning a directory. The
runtime is built by dynamic import. There is not a single `if skill_name ==`
anywhere in the orchestration path — I've checked, and the audit confirmed it.
At the interface layer, the thesis holds cleanly.

Which is exactly why the bug survived. When your front door is well-guarded,
you stop checking the back.

## The engine with a hardcoded name

The dream pass is the back. It's the after-hours consolidation engine — the
part that runs once a rule loop is done and does the actual cross-run
learning: credit assignment (which tips helped, which lessons earned their
weight) and projecting the results back into the skill's memory. It is the
machinery that makes "the system learns" true rather than aspirational.

It takes a `skill` parameter. It threads a schema around. And then, six
separate times, it does this:

```python
with psycopg.connect(_pg_conninfo("forge_admin")) as conn:
    conn.execute("SET search_path TO stig")
```

Its own raw connection, bypassing the pool. The admin role, bypassing the
per-skill privilege boundary. And `search_path TO stig` — a string literal —
regardless of what skill it was handed. There was even a
`skill_dir_map = {"stig": ..., "cve": ...}` hardcoded a few hundred lines down,
a second copy of a mapping the loader already knew how to compute.

> The consolidation engine took a skill parameter and ignored it. Every
> non-STIG run — every CVE run, every pen-test run — did its cross-run credit
> assignment against the STIG schema. CVE's dream pass was rewriting STIG's
> lessons.

## Why nobody saw it

This is the part worth sitting with, because it's a general trap, not a
GemmaForge quirk.

The bug is **invisible for the skill you test most.** STIG is our anchor —
it's the skill in nearly every run, every demo, every debugging session. For
STIG, `SET search_path TO stig` is correct. So the engine looked correct
every single time anyone watched it. It only misbehaved for the skills we ran
least, in the layer we observed least, doing work that produces no visible
output — a background consolidation writing to a schema, silently, to the
wrong one. There is no error to trip over. A CVE run completes, reports its
remediations, and its hard-won lessons quietly land in STIG's memory and are
never seen again. The skill that most needed the cross-run learning — CVE,
the one whose whole [design](07-skills-system.md) leans on deferred
verification and reboot batching — was the one silently denied it.

"Skill-agnostic" turns out to be easy to prove at the interface and easy to
violate in the plumbing. The interface is where you look when you're asking
"is this general?" The batch jobs, the consolidation passes, the async
after-the-fact work — those are where a hardcoded default hides, because
they're written once, they work for the default case, and nobody reads them
again.

## The fix

Commit `124d331`. Every database touch in the dream pass now goes through
`get_pool(f"forge_{schema}")` — the pooled per-skill role whose `search_path`
is pinned at bootstrap, so there is no `SET` to get wrong and no way to
address the wrong schema. The raw `psycopg.connect`, the `forge_admin` admin
role, the duplicate connection-string and env helpers, and the hardcoded
directory map are all gone; the engine now resolves the skill's schema the
same way the rest of the harness does. It's the exact pattern `eviction.py`
already used — the fix was less "invent something" and more "make the deepest
layer obey the convention every other layer already follows." Privilege-safe,
checked against the migration GRANTs.

The honest caveat is the same as its sibling bug. This is **verified
statically and with a no-DB wiring test** — the green suite proves the code
now routes to the parameterized schema and that no `stig` literal or
`forge_admin` remains in live code (the two that grep still finds are in
docstrings, documenting what it used to do). What it does *not* yet prove is
the behavior end to end: that a real CVE run's consolidation lands in `cve.*`
and leaves `stig.*` untouched. That needs a live CVE run — VM, Vuls, Postgres,
Neo4j — and it's the one thing tonight couldn't produce. The mechanism is
fixed and tested; the live confirmation is the open item, and it's written
down as such in the handoff rather than waved away.

## What this means for "general-purpose" anything

1. **A generality claim is only as strong as its least-observed layer.** We
   proved skill-agnosticism at the loader and the interfaces and believed the
   whole system inherited it. Generality doesn't inherit. Every layer that
   touches per-skill state has to earn the claim on its own, and the ones that
   run unattended earn it last.
2. **Your default test case is your blind spot.** The value you hardcode is
   almost always the value you test with, which is precisely why the hardcode
   is invisible. If you want to find these, run the case you *don't* usually
   run — or better, make it structurally impossible to name a default at all.
   The fix here isn't "remember to pass the schema," it's routing through a
   role where the wrong schema can't be addressed.
3. **Silent-correct-for-one is the most expensive failure mode.** No crash, no
   error, no wrong-looking output — just the least-tested tenant's data going
   quietly to the wrong place. A loud bug gets fixed in an afternoon. This one
   would have shipped in a whitepaper about how skill-agnostic the
   architecture is.

The uncomfortable, useful truth: it took a model that had never seen this
codebase, on the last night I had access to it, to notice that the engine
underneath our central claim had a skill's name typed into it six times.
Familiarity reads `SET search_path TO stig` as "yes, obviously." A cold
reader asks why the engine that took a skill parameter is naming one.

## Housekeeping

Found during the 2026-07-07 Fable audit (findings F-12/F-13); full trail in
`docs/fable-review/`. Fix on branch `fable/review-2026-07-07` as commit
`124d331` (H-01). The offending code was `gemma_forge/dream/pass_.py`; the fix
adopts the `get_pool(f"forge_{schema}")` pattern from
`gemma_forge/memory/eviction.py`. Static- and wiring-verified; live CVE-run
confirmation is the open acceptance item. This closes a leak against the
harness's core skill-agnostic principle — see the standing note that every
improvement must benefit *any* skill, not just STIG.
