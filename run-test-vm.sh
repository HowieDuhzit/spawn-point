#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$(realpath "${BASH_SOURCE[0]}")")"
case ${1:-start} in
  start) python3 vm-desktop-spawn7/launch.py ;;
  install) ./vm-desktop-test/install.sh ;;
  stop|status|screenshot) python3 vm-desktop-spawn7/control.py "$1" ;;
  *) echo 'Usage: ./run-test-vm.sh [start|stop|status|screenshot|install]'; exit 2 ;;
esac
