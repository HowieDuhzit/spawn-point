#!/usr/bin/env bash
set -Eeuo pipefail
cd -- "$(dirname -- "$(realpath -- "${BASH_SOURCE[0]}")")"
ROOT=$PWD
MODE=${1:---build}
[[ $MODE == --build || $MODE == --prepare || $MODE == --validate || $MODE == --vm-test ]] || { echo 'Usage: ./build-spawn-iso.sh [--prepare|--validate|--build|--vm-test]'; exit 2; }
# --vm-test: run the headless kiosk suite (tests/kiosk-vm) against the built ISO,
# which already carries the inert test agent. Never touches host input/display.
if [[ $MODE == --vm-test ]]; then
  [[ -f output/spawn-point.iso ]] || { echo 'Build the ISO first (./build-spawn-iso.sh --build)' >&2; exit 2; }
  exec ./tests/kiosk-vm/run.sh --no-inject
fi
for tool in git python3 curl sha256sum; do command -v "$tool" >/dev/null; done
mkdir -p vendor output logs
# source-lock.json pins all three official source trees. Existing dirty checkouts
# are retained; prepare.py applies checked, idempotent patches to the ISO tree.
python3 scripts/checkout.py
python3 scripts/download-spawn.py
python3 scripts/prepare.py
python3 tests/check_profile.py
# Per-feature offline checks: every tests/*_test.py must pass, host-safe by contract.
# Plus the pure-Python smoke tests (fakes only). tests/menu_smoke.py launches qs
# offscreen and stays a separate, manual run.
for check in tests/*_test.py tests/gamepad_smoke.py tests/wifi_smoke.py tests/payload_smoke.py; do
  [[ -f $check ]] || continue
  python3 "$check"
done
[[ $MODE == --validate || $MODE == --prepare ]] && exit 0
command -v docker >/dev/null
DOCKER=(docker)
if ! docker version >/dev/null 2>&1; then DOCKER=(sudo -n docker); fi
"${DOCKER[@]}" version >/dev/null
# The upstream builder uses privileged Docker for archiso mounts. Only project
# paths are bind-mounted; it must never bind the host pacman cache.
touch logs/.build-started
(cd upstream && ./bin/omarchy-iso-make --keep-pkg-cache --no-boot-offer \
  --local-source "$ROOT/sources/omarchy" "$ROOT/sources/omarchy-pkgs") 2>&1 | tee "logs/build-$(date -u +%Y%m%dT%H%M%SZ).log"
mapfile -t images < <(find upstream/release -maxdepth 1 -name '*.iso' -type f -newer logs/.build-started)
[[ ${#images[@]} == 1 ]] || { echo 'Expected exactly one ISO in upstream/release' >&2; exit 1; }
cp --reflink=auto -- "${images[0]}" output/spawn-point.iso
(cd output && sha256sum spawn-point.iso > spawn-point.iso.sha256)
cp source-lock.json spawn-release.json vendor/Spawn.AppImage.sha256 output/
printf 'ISO ready: %s/output/spawn-point.iso\n' "$ROOT"
