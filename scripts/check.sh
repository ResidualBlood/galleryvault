#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

log=$(mktemp)
trap 'rm -f -- "$log"' EXIT
diagnostic_limit=4096

run_check() {
    local label=$1 check_status=0 diagnostic_status=0 output_size
    shift

    printf '[check] %s\n' "$label"
    "$@" >"$log" 2>&1 || check_status=$?
    if head -c "$diagnostic_limit" "$log" && output_size=$(wc -c <"$log"); then
        if (( output_size > diagnostic_limit )); then
            printf '\n[check] Output truncated to %d bytes.\n' "$diagnostic_limit" || diagnostic_status=$?
        fi
    else
        diagnostic_status=$?
    fi
    if (( check_status != 0 )); then
        printf '\n[check] %s failed (exit %d).\n' "$label" "$check_status" >&2 || :
        return "$check_status"
    fi
    return "$diagnostic_status"
}

run_check 'Design guard' node frontend/scripts/check-design.mjs
run_check 'Legacy endpoint parity' node frontend/scripts/check-parity.mjs --strict
printf '[check] Passed (2 checks).\n'
