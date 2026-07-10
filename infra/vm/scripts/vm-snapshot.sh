#!/usr/bin/env bash
#
# vm-snapshot.sh — create, restore, or list snapshots of the mission-app VM.
#
# Uses libvirt's built-in snapshotting for sub-10-second demo resets.
#
# Usage:
#   vm-snapshot.sh create <name>     create a snapshot (e.g., "baseline")
#   vm-snapshot.sh restore <name>    restore to a named snapshot
#   vm-snapshot.sh list              list all snapshots
#   vm-snapshot.sh delete <name>     delete a named snapshot

set -euo pipefail

VM_NAME="gemma-forge-mission-app"
ACTION="${1:?usage: vm-snapshot.sh <create|restore|list|delete> [name]}"
SNAP_NAME="${2:-}"

log() { printf "\033[1;32m[snapshot]\033[0m %s\n" "$*"; }
err() { printf "\033[1;31m[snapshot]\033[0m %s\n" "$*" >&2; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG="${SCRIPT_DIR}/../../../config/harness.yaml"

# Memory-state snapshots (e.g. `baseline`) resume with a FROZEN clock — on
# restore the guest wall-clock jumps back to whenever the snapshot was taken.
# A stale guest clock makes the Rocky mirror's TLS certs read "not yet valid"
# (curl error 60) and breaks `dnf`. After restoring such a snapshot we set the
# guest clock to the host's UTC. Best-effort: never fails the restore.
sync_guest_clock() {
    local ip key user host_utc
    ip="$(awk '/^vm:/{f=1;next} f&&/^[^[:space:]]/{f=0} f&&/ip:/{print $2; exit}' "${CONFIG}" 2>/dev/null || true)"
    key="$(awk '/^vm:/{f=1;next} f&&/^[^[:space:]]/{f=0} f&&/ssh_key:/{print $2; exit}' "${CONFIG}" 2>/dev/null || true)"
    user="$(awk '/^vm:/{f=1;next} f&&/^[^[:space:]]/{f=0} f&&/user:/{print $2; exit}' "${CONFIG}" 2>/dev/null || true)"
    if [[ -z "${ip}" || -z "${key}" || -z "${user}" ]]; then
        err "clock sync skipped: could not read vm.{ip,ssh_key,user} from ${CONFIG}"
        return 0
    fi
    host_utc="$(date -u '+%Y-%m-%d %H:%M:%S')"
    log "syncing guest clock -> host UTC ${host_utc} (memory-snapshot restores freeze the clock)"
    sleep 2
    if ssh -i "${key}" -o StrictHostKeyChecking=no -o ConnectTimeout=10 "${user}@${ip}" \
        "sudo date -u -s '${host_utc}' >/dev/null && sudo hwclock --systohc 2>/dev/null" 2>/dev/null; then
        log "guest clock synced."
    else
        err "guest clock sync failed (VM not up yet?); if dnf/TLS fails, re-run or set the clock manually"
    fi
    return 0
}

case "${ACTION}" in
    create)
        [[ -z "${SNAP_NAME}" ]] && { err "usage: vm-snapshot.sh create <name>"; exit 1; }
        log "creating snapshot '${SNAP_NAME}' of ${VM_NAME}"
        sudo virsh snapshot-create-as "${VM_NAME}" "${SNAP_NAME}" \
            --description "GemmaForge demo snapshot $(date -Is)" \
            --atomic 2>&1
        log "done."
        ;;
    restore)
        [[ -z "${SNAP_NAME}" ]] && { err "usage: vm-snapshot.sh restore <name>"; exit 1; }
        log "restoring ${VM_NAME} to snapshot '${SNAP_NAME}'"
        sudo virsh snapshot-revert "${VM_NAME}" "${SNAP_NAME}" 2>&1
        log "done. VM is back to '${SNAP_NAME}' state."
        # `baseline` is a months-old memory snapshot whose resumed clock is
        # stale and breaks TLS/dnf; re-sync it to host time. Run-time snapshots
        # (`progress`, `stig-pre-family-*`, etc.) are captured live during a run
        # with a good clock, so they are left untouched (keeps the fast path fast).
        [[ "${SNAP_NAME}" == "baseline" ]] && sync_guest_clock
        ;;
    list)
        log "snapshots for ${VM_NAME}:"
        sudo virsh snapshot-list "${VM_NAME}" 2>&1
        ;;
    delete)
        [[ -z "${SNAP_NAME}" ]] && { err "usage: vm-snapshot.sh delete <name>"; exit 1; }
        log "deleting snapshot '${SNAP_NAME}' from ${VM_NAME}"
        sudo virsh snapshot-delete "${VM_NAME}" "${SNAP_NAME}" 2>&1
        log "done."
        ;;
    *)
        err "unknown action: ${ACTION}"
        err "usage: vm-snapshot.sh <create|restore|list|delete> [name]"
        exit 1
        ;;
esac
