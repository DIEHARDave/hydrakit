#!/bin/bash
# Removes HydraKit. Plugins it installed stay installed unless you pass
# --plugins, which runs their uninstallers first.
# Restarts Moonraker and Klipper; waits for a running print to finish.

set -e

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
[ "$(id -u)" -ne 0 ] || { echo "run as the sovol user, not root" >&2; exit 1; }
sudo /usr/bin/python3 "${REPO_DIR}/hydrakit.py" uninstall "$@"
echo "HydraKit is removed. Delete ${REPO_DIR} and ~/printer_data/hydrakit if you don't want them."
