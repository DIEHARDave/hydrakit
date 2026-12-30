#!/bin/bash
# HydraKit installer for the Sovol M1D.
# Run as the sovol user from the cloned repo: ~/hydrakit/install.sh
# Safe to re-run, e.g. after a firmware update or a Factory reset.

set -e

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
CONFIG_DIR="${HOME}/printer_data/config"

msg() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -ne 0 ] || die "run as the sovol user, not root (sudo is used where needed)"
# The services point at this path.
[ "$REPO_DIR" = "${HOME}/hydrakit" ] \
    || die "clone the repo to ${HOME}/hydrakit (it is at $REPO_DIR)"
[ -x /usr/bin/python3 ] || die "/usr/bin/python3 not found"
[ -f "${CONFIG_DIR}/printer.cfg" ] || die "${CONFIG_DIR}/printer.cfg not found"
[ -f "${CONFIG_DIR}/moonraker.conf" ] || die "${CONFIG_DIR}/moonraker.conf not found"
[ -f "${HOME}/moonraker/moonraker/components/update_manager/common.py" ] \
    || die "this Moonraker is not the M1D's (no update_manager/common.py)"

state="$(curl -s -m 5 'http://127.0.0.1:7125/printer/objects/query?print_stats=state' 2> /dev/null || true)"
case "$state" in
    *'"printing"'*|*'"paused"'*) die "a print is running; install HydraKit when it has finished" ;;
esac

chmod 755 "${REPO_DIR}/hydrakit.py" "${REPO_DIR}/system/hydrakit-dpkg-hook" \
    "${REPO_DIR}/recovery/autorun.sh" 2> /dev/null || true

# The run installs the services and the dpkg hook, adds HydraKit's line to
# printer.cfg and moonraker.conf, links the Moonraker component and the
# macros, and restarts Moonraker and Klipper to load them.
msg "Running HydraKit (restarts Moonraker and Klipper)"
sudo /usr/bin/python3 "${REPO_DIR}/hydrakit.py" run

msg "HydraKit is installed."
msg ""
msg "NEXT: run PLUGINS in Mainsail's console to turn plugins on and off."
msg "Plugins are off until you turn them on there. We recommend the"
msg "heater limits fix for every M1D on firmware 1.8.4 or 1.8.6."
