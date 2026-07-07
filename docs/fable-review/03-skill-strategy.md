# 03 — Skill strategy (Fable review, 2026-07-07)

The creative track. The thesis: **the architecture pattern is the product; a good new skill is a
folder-copy, not a harness change.** Every proposal below is scored against the rubric, ranked, and
the top 3 are sketched to the point a coding model could scaffold them. Then the stub verdict.

---

## 1. The rubric as a scorecard (5 yes/no properties)

A domain is a GOOD fit for this harness iff it scores YES on the load-bearing properties. Derived
from `00-seed-findings.md` §"What makes a domain a GOOD fit" and confirmed against the three mature
skills (STIG, CVE, pentest).

| # | Property | The question | Why it's load-bearing |
|---|---|---|---|
| **R1** | **Deterministic verifiable outcome** | Is there a re-scan / re-test that gives a binary or high-confidence signal *the harness can trust without an LLM*? | This is the Evaluator. Without it, the reflexion loop has no ground truth and memory credit is noise. Non-negotiable. |
| **R2** | **Revertible target** | Can state be snapshotted and restored (VM snapshot, text-file copy, DB transaction)? | This is the Checkpoint. It's what makes autonomous apply *safe* — the whole "revert-on-failure" narrative. |
| **R3** | **Decomposable work items with stable identity** | Does the domain split into many independent units each with a durable id + category? | This is the WorkQueue. Stable ids are what cross-run memory keys on; without them, tips can't accrue per-item history. |
| **R4** | **Idempotent apply behind a health gate** | Can a fix be re-applied safely, and is there a cheap "did I break the box" check? | This is the Executor + validators. Enables retry-with-reflection without compounding damage. |
| **R5** | **Deferred/irreversible steps are modeled, not excluded** | If some steps need reboot/propagation/human, can they route through `resolve_deferred` instead of blocking? | This is what lets *realistic* ops domains fit (CVE's reboots) rather than only toy ones. Optional-but-valuable. |

**Scoring:** R1-R4 are must-haves (a NO on any is disqualifying or forces a graded-signal variant
with higher eviction thresholds). R5 is a bonus that widens realism. A "graded" signal (precision/
recall, LLM-judge) is a *weak* R1 — it works but needs the higher `min_retrievals`/`eviction_threshold`
knobs `EvaluatorMetadata` already exposes (detection-tuning and pentest are the precedent).

---

## 2. Candidate skills, scored & ranked

Score each R1-R5 as ✓/~/✗ (~ = graded/partial). Rank by **fit × demo-value ÷ build-effort**, where
fit rewards clean R1-R4, demo-value rewards the sovereign-edge/XR7620 narrative, effort penalizes new
tool/target infrastructure. Only skills that genuinely clear the rubric are kept; rejected ideas are
listed with the disqualifying property so the reasoning is auditable.

| Skill | R1 | R2 | R3 | R4 | R5 | Demo value | Effort | Rank |
|---|---|---|---|---|---|---|---|---|
| **A. CIS Benchmark hardening (Kubernetes / kube-bench)** | ✓ | ✓ | ✓ | ✓ | ~ | High (cloud-native sovereignty) | M | **1** |
| **B. Config-drift remediation (Ansible-check / desired-state)** | ✓ | ✓ | ✓ | ✓ | ✗ | High (fleet ops) | M | **2** |
| **C. TLS/PKI certificate hygiene & rotation** | ✓ | ✓ | ✓ | ✓ | ~ | Med-High (edge trust) | M | **3** |
| D. Container image CVE patching (Trivy re-scan) | ✓ | ✓ | ✓ | ✓ | ✗ | High | M-L | 4 |
| E. IaC policy remediation (Terraform + OPA/Conftest) | ✓ | ✓ | ✓ | ✓ | ✗ | Med | M | 5 |
| F. Log/SIEM detection triage (alert → verdict, graded) | ~ | ✓ | ✓ | ~ | ✗ | High | M | 6 |
| G. Firmware/BIOS compliance (Redfish attributes) | ✓ | ~ | ✓ | ~ | ✓ | High (XR7620-native!) | L | 7 |
| H. Backup/restore verification (restore → checksum) | ✓ | ✓ | ~ | ✓ | ✓ | Med | M | 8 |

**Rejected (fail the rubric — recorded so the reasoning is visible):**
- *Incident-runbook execution* — R1 fails: "did the runbook step succeed" is usually a judgment call
  with no deterministic re-scan. Would collapse to an LLM-judge-everything loop (thesis violation:
  non-determinism where correctness must be trusted).
- *Data-classification / PII sweep* — R2 fails: no clean revert (you can't un-read data), and R1 is
  graded (classifier precision). Possible as a graded read-only *audit* skill, but the revert
  narrative — the demo's core — doesn't apply.
- *Generic "fix any bug in this repo"* — R1/R3 fail: no stable per-item identity, no deterministic
  per-item signal beyond "tests pass" (which is repo-global, not per-item).

Ranking rationale: A/B/C top the list because they clear **all** of R1-R4 with a *deterministic*
re-scan (strong R1), reuse the existing SSH/VM target + checkpoint machinery (low new infra), and
each tells a distinct sovereign-edge story (cloud-native / fleet-config / trust-fabric). D is nearly
tied with A but adds a container-registry dependency. G is the most *on-brand* (it's literally the
XR7620's own firmware) but R2 is weak — you can't cheaply snapshot/restore BIOS — so it's high-effort
and higher-risk; parked as an aspirational headline once the pattern is proven.

---

## 3. Top-3 concrete sketches

Each shows: work-item identity + decomposition, the deterministic verifier (the re-scan that is the
signal), the revertible-target/checkpoint mechanism, the validator command, and a skeleton
`skill.yaml`. The point of each sketch is to show it's a **folder copy** — five Protocols + prompts +
manifest — with **zero harness change**.

### Skill A — CIS Kubernetes Benchmark hardening (`cis-k8s`)  [RANK 1]

- **Narrative:** "The same autonomous harden-verify-revert loop, now on the cluster control plane."
  Sovereign edge increasingly means a small on-box k8s/k3s; CIS is the recognized bar.
- **Work-item identity (R3):** one item per **kube-bench check id** (e.g. `1.2.6`, `4.2.1`). Stable,
  categorized by kube-bench section (`master`, `etcd`, `controlplane`, `node`, `policies`).
  `WorkItem.id = "kube-bench:{check_id}"`, `category = section`.
- **Decomposition:** `WorkQueue.scan()` runs `kube-bench run --json`, parses `[FAIL]` checks into
  WorkItems — the exact shape of STIG's OpenSCAP parse (the closest analog).
- **Deterministic verifier (R1):** `Evaluator.evaluate(item)` re-runs `kube-bench` scoped to the
  check id (or full + filter) and returns `passed = (status == "PASS")`. Binary, deterministic,
  `EvaluatorMetadata(signal_type="binary", expected_confidence="high", min_retrievals=3,
  eviction_threshold=0.3)` — same profile as STIG.
- **Revertible target (R2):** the checks remediate config files (`/etc/kubernetes/manifests/*.yaml`,
  kubelet config) and RBAC objects. Checkpoint = the existing VM snapshot for file-level checks; for
  API-server objects, a per-item `kubectl get -o yaml > backup` / `kubectl apply` revert (a Checkpoint
  impl backed by object YAML, ~the detection-tuning text-snapshot pattern).
- **Idempotent apply + health gate (R4):** `apply_fix` edits manifests / applies RBAC; validator =
  `kubectl get --raw='/healthz'` returns `ok` + a mission-pod readiness probe. Re-applying a manifest
  edit is idempotent.
- **Deferred (R5):** static-pod manifest changes require kubelet to re-read (seconds, not reboot) —
  mostly not needed; control-plane restarts could route through `resolve_deferred` if desired.
- **Validator command:** `kubectl wait --for=condition=Ready pod -l app=mission --timeout=60s` →
  success pattern `condition met`.
- **Skeleton `skill.yaml`:**
  ```yaml
  name: "CIS Kubernetes Benchmark — k3s"
  description: "Autonomous CIS k8s hardening: kube-bench scan → remediate → re-scan, revert on control-plane health loss."
  version: "0.1.0"
  target_os: "Rocky Linux 9 + k3s"
  runtime: { module: runtime.py, builder: build_runtime, schema: cisk8s }
  prompts: { architect: prompts/architect.md, worker: prompts/worker.md, reflector: prompts/reflector.md, auditor: prompts/auditor.md }
  tools:
    architect: [run_kube_bench_scan]
    worker: [apply_fix]
    auditor: [check_health, revert_last_fix]
  validators:
    - { name: control-plane-health, command: "kubectl get --raw=/healthz", success_pattern: "ok", failure_pattern: "." }
  ui: { title: "CIS k8s", work_item: "CIS check", work_item_plural: "CIS checks", fixed_label: "Hardened" }
  ```
- **Why a folder copy:** it implements the same 5 Protocols STIG does; `kube-bench --json` replaces
  OpenSCAP, `kubectl` replaces `dnf`. No harness edit.

### Skill B — Config-drift remediation (`config-drift`)  [RANK 2]

- **Narrative:** "Declare desired state; the harness converges the box and proves it." The purest
  demonstration that the pattern is domain-agnostic — the "scanner" is *your own policy file*.
- **Work-item identity (R3):** one item per **drifted resource** from a desired-state check. Concrete
  cheap implementation: an Ansible playbook run in `--check --diff` mode; each *changed* task becomes
  a WorkItem `id = "drift:{role}:{task_name}"`, `category = role`. (Alternatively `ansible-lint` rule
  hits, but check-mode drift is the stronger demo — it's real convergence.)
- **Deterministic verifier (R1):** re-run the playbook `--check` scoped to that task/tag; `passed =
  (changed == 0)`. Binary, deterministic. Ansible's idempotence *is* the signal.
- **Revertible target (R2):** VM snapshot (existing machinery) — the fix is whatever the Worker does
  to make the task converge; if it breaks health, restore.
- **Idempotent apply + health gate (R4):** apply = run the task for real (`--tags`), or let the
  Worker write the change; validator = the mission healthcheck. Ansible tasks are idempotent by
  construction — a perfect R4.
- **Deferred (R5):** none typically; service restarts handled inline.
- **Validator command:** existing `/usr/local/bin/mission-healthcheck.sh` → `HEALTHY`.
- **Skeleton:** identical shape to A with `run_drift_scan` (wraps `ansible-playbook --check --diff
  --limit target`) and `schema: drift`. `ui.work_item: "drifted resource"`, `fixed_label: "Converged"`.
- **Why a folder copy:** the WorkQueue wraps `ansible-playbook --check`, the Evaluator re-runs it —
  both subprocess-parse, exactly STIG's shape. **Bonus:** the cleanest possible *proof* of the thesis
  for a technical audience — "we didn't touch the harness, we handed it a different scanner."

### Skill C — TLS/PKI certificate hygiene (`cert-hygiene`)  [RANK 3]

- **Narrative:** "Autonomous trust-fabric maintenance on the edge box: find weak/expiring/misissued
  certs, rotate them, prove the services still handshake." Distinct from STIG (posture) and CVE
  (patches) — it's *trust*.
- **Work-item identity (R3):** one item per **certificate finding**, keyed by cert location + defect:
  `id = "cert:{path_or_endpoint}:{defect}"` where defect ∈ {expiring<30d, weak-key(<2048/non-EC),
  sha1-sig, self-signed-in-prod, SAN-mismatch}. `category = defect`. Scan endpoints (`openssl
  s_client`) and on-disk stores (`/etc/pki`, service configs).
- **Deterministic verifier (R1):** re-inspect the cert after rotation — `passed =` (not-expiring AND
  key-strength-ok AND sig-alg-ok AND chain-valid) via `openssl x509 -noout` checks. Fully
  deterministic; `signal_type="binary"`.
- **Revertible target (R2):** cert/key files → VM snapshot + a per-item file backup Checkpoint (the
  rotation writes new key material; revert restores the old cert/key pair and reloads the service).
  **Careful:** rotation is security-sensitive; the revert must restore the *exact* prior key — this
  is the one real subtlety and it lives entirely in the skill's Checkpoint impl.
- **Idempotent apply + health gate (R4):** apply = generate key+CSR, sign (local CA / step-ca),
  install, reload service. Validator = `openssl s_client -connect localhost:443 </dev/null` handshake
  + mission healthcheck. Re-running rotation is idempotent (the *check* is stateless).
- **Deferred (R5):** cert propagation to dependent services / short-lived cache TTLs route through
  `resolve_deferred` (verify the handshake after the TTL) — a natural R5 showcase.
- **Validator command:** `bash -c 'echo | openssl s_client -connect localhost:443 2>/dev/null | grep -q "Verify return code: 0"' && echo OK` → `OK`.
- **Skeleton:** `run_cert_scan` (architect), `apply_fix` (worker), `schema: cert`, `ui.work_item:
  "certificate finding"`, `fixed_label: "Rotated"`.
- **Why a folder copy:** WorkQueue wraps an `openssl`/`step` scan, Evaluator re-inspects with
  `openssl` — subprocess-parse again. The only new consideration (key-material revert safety) is in
  the skill's Checkpoint, not the harness.

---

## 4. Stub verdict: finish or cut?

### `detection-tuning` (status: friday-night-slice) — **FINISH (it's the strategic one), but scope it.**
- **What exists:** real eval helpers (`sigma_eval.py` 10.6KB, `corpus_loader.py`), a thoughtful
  manifest with graded PASS criteria (precision≥0.95, recall≥0.80), UI config, and *futures* design
  docs. **What's missing:** `runtime.py` (no `build_runtime`), the prompt files on disk, and it has
  **one hardcoded work item** (WorkQueue doesn't decompose).
- **Why finish:** it's the *only* skill that exercises the **graded-signal** path
  (`signal_type="graded"`, higher eviction thresholds) end-to-end. That path is a first-class part of
  the architecture (`EvaluatorMetadata` was built for it) and is currently unproven in production.
  Finishing it validates that the memory-curation knobs actually work for non-binary skills — which is
  what lets *any* judgment-signal skill (F above, pentest) be trusted. It also needs **no VM** (a clean
  CI story) and demonstrates the text-snapshot Checkpoint (R2 without libvirt).
- **Concrete finish (M):** (1) write `runtime.py` bundling the 5 Protocols over the existing
  `sigma_eval` helpers; (2) `WorkQueue.scan()` enumerates N Sigma rules from the corpus instead of the
  hardcoded one (the `hardcoded_work_item` becomes a fallback/smoke fixture); (3) author the three
  prompt files. The eval math already exists — this is wiring, not research.
- **Cut condition:** if graded-signal skills are explicitly out of scope for the demo, cut it — but
  that leaves `EvaluatorMetadata`'s graded knobs unexercised, which is a worse story.

### `rotate-ssh-keys` (STUB) — **CUT (or absorb into `cert-hygiene`).**
- **What exists:** a 983-byte manifest and 10-14 line placeholder prompts. No `runtime.py`, no
  decomposition, one predefined task. Built as an extensibility *demo of the manifest*, not a real
  skill.
- **Why cut:** it fails **R3** as written — "rotate the SSH host key" is a single task, not a
  decomposable work queue with stable per-item identity, so it can't exercise cross-run memory (the
  harness's whole point). It also overlaps `cert-hygiene` (Skill C), which *does* decompose (many
  certs, keyed findings) and subsumes "rotate SSH host key" as one finding category.
- **Recommendation:** delete `skills/rotate-ssh-keys/` and, if the SSH-key-rotation demo is wanted,
  fold it in as a *category* of `cert-hygiene` (or an `ssh-host-key` defect type). Keeping a
  known-stub skill in the tree invites the same "is this real?" confusion `loop.py` caused (F-18).

---

## 5. One meta-observation for the narrative

The three mature skills (STIG, CVE, pentest) plus the top-3 proposals (CIS-k8s, config-drift,
cert-hygiene) share one shape: **a domain with an existing deterministic scanner** (OpenSCAP, Vuls,
Metasploit, kube-bench, Ansible-check, openssl). The harness's real precondition isn't "is this
security" — it's "does a trustworthy re-scan exist." That is the crispest way to state the thesis to
a technical audience, and `config-drift` (Skill B) is the cleanest single demo of it: *the scanner is
your own policy file, and we changed nothing in the harness to support it.*
