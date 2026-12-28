---
id: gotcha-baseline-clock-skew
type: gotcha
title: "Gotcha: A restored memory-snapshot resumes with a frozen clock, and stale time breaks dnf/TLS"
date: 2026-07-09
tags: [L1-infrastructure, libvirt, clock, snapshot, cve, dnf]
related:
  - journey/46-a-skills-name-baked-into-the-engine
  - improvements/04-snapshot-based-revert
one_line: "The `baseline` libvirt snapshot is an internal memory+disk checkpoint, so restoring it RESUMES the frozen guest RAM — including its wall clock, stuck at the moment the snapshot was taken. Weeks later the guest thinks it's still that day; the Rocky mirror's TLS certs read 'not yet valid' (curl error 60); every `dnf upgrade` fails with 0 packages. The CVE skill then re-scanned an unpatched box, found the advisory 'absent', and falsely marked it remediated. Fix: sync the guest clock to host UTC in the snapshot-restore path, gated to `baseline`."
---

# Gotcha: A restored memory-snapshot resumes with a frozen clock

## Symptom

A CVE run against a freshly `make vm-reset` VM reported dozens of advisories
`REMEDIATED` — while every single `dnf upgrade --advisory=...` had actually
failed:

```
Exit code: 1   Packages upgraded: 0
... Curl error (60): SSL peer certificate ... — the SSL certificate is not yet valid
```

The Reflector even flagged the contradiction ("the attempt actually failed …
but the outcome was PASSED"). STIG runs were immune, which made it look
skill-specific.

## Root cause

Two independent facts combine into a trap:

1. **`baseline` is an *internal memory+disk* snapshot** (`virsh
   snapshot-create-as` with no `--disk-only`; `snapshot-info` shows
   `State: running`). Restoring it with `snapshot-revert` **resumes the frozen
   RAM**, it does not reboot. So the guest wall clock returns to the instant
   the snapshot was captured — here **2026-05-24** — every time. `chronyd` is
   running but cannot step a 46-day offset on the isolated libvirt NAT network
   (no reachable NTP, and the jump exceeds the slew threshold). `<clock
   offset='utc'/>` doesn't help because that applies on *boot*, and we resume.

2. **A guest clock in the past breaks TLS.** The Rocky Linux mirror's leaf
   certificate was *issued after* 2026-05-24, so to the guest it is "not yet
   valid" → `curl error 60` → `dnf` can't fetch anything.

STIG dodged it because its `dnf install`s were satisfiable without a fresh
TLS fetch to the mirror; CVE's `dnf upgrade --advisory` *must* reach the
mirror, so it hit the wall immediately.

The second-order damage is the more dangerous part: the CVE **Evaluator
re-scans and, finding the advisory still present-but-unfetchable / reported
absent, counts it remediated even though the apply failed.** That is logged
separately as handoff item **H-17** — a stale clock shouldn't be able to
manufacture false "remediated" results.

## Fix

The clock only needs correcting for the *old* snapshot (`baseline`); the
harness's rolling `progress` / `stig-pre-family-*` snapshots are captured live
during a run and already carry a good clock. So the fix is one point, gated:

`infra/vm/scripts/vm-snapshot.sh`, `restore` action — after `snapshot-revert`,
if the restored snapshot is `baseline`, SSH in and set the guest clock to the
host's UTC (`date -u -s` + `hwclock --systohc`), reading `vm.{ip,ssh_key,user}`
from `config/harness.yaml`. Best-effort: a failed sync warns but never fails
the restore. Because *every* revert (both `make vm-reset` and the harness's
first-attempt `baseline` fallback in `ssh.py`) flows through this script, one
gated hook covers them all, and the fast `progress` path is untouched.

Verified: `make vm-reset` → `guest clock: 2026-07-09 …`, `dnf/TLS: OK`, with no
manual step.

## Why not just re-take the snapshot?

You can (`delete` + `create` `baseline` with a current clock), but: `baseline`
is an internal snapshot *with children* (the tree is
`baseline-prefips → baseline → progress`), so replacing it means merging the
COW chain — fiddly and risky. And a re-taken snapshot ages right back into the
same problem in a few months. Correcting the clock **on restore** is durable
regardless of how old the snapshot gets, and leaves the golden baseline
untouched. If you ever *do* want the baseline itself current (smaller jump),
re-snapshot as a separate deliberate step; it isn't required for correctness.
