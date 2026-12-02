#!/usr/bin/env bash
# Sign the ISO with minisign (PLAN.md 5.3). The secret key arrives base64-encoded
# in SPAWN_MINISIGN_KEY and is written to a private temp file that is removed on
# exit; it never touches the workspace or logs.
#   ci/sign.sh output/spawn-point.iso   ->  output/spawn-point.iso.minisig
# Verify: minisign -Vm output/spawn-point.iso -p spawn-point.pub
set -euo pipefail
iso=${1:?usage: ci/sign.sh <iso>}
[[ -f $iso ]] || { echo "sign: no such file: $iso" >&2; exit 2; }
[[ -n ${SPAWN_MINISIGN_KEY:-} ]] || { echo "sign: SPAWN_MINISIGN_KEY not set" >&2; exit 2; }
command -v minisign >/dev/null || { echo "sign: minisign not installed" >&2; exit 2; }
key=$(mktemp)
trap 'rm -f -- "$key"' EXIT
chmod 600 "$key"
printf '%s' "$SPAWN_MINISIGN_KEY" | base64 -d >"$key"
# The CI key is created without a password (minisign -G -W) because minisign
# reads passwords from the terminal; protect it as a repository secret instead.
minisign -S -s "$key" -m "$iso" -x "$iso.minisig" -t "Spawn Point $(basename "$iso") $(sha256sum "$iso" | cut -d' ' -f1)"
echo "signed: $iso.minisig"
