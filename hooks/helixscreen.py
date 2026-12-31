"""HydraKit hook for HelixScreen on the Sovol M1D.

Rotation: the M1D's panel is 480x854, mounted on its side, and HelixScreen
doesn't know that: with no answer to its first-start question the picture
stays sideways. The hook sets the rotation after an install. Later changes are
the user's: it runs only then, and leaves a rotation that is already set alone.

Removal: HelixScreen's uninstaller enables Sovol's screen again but doesn't
start it, which would leave the panel dark until the next boot.

Remote Screen (the hydrakit-remotescreen plugin) is for Sovol's screen only:
HelixScreen shares its screen itself. With both installed, the hook turns
HelixScreen's screen sharing on, with control, and Remote Screen stands down.
When HelixScreen is removed, Remote Screen starts again. The same as DeltaKit.
"""

import json
import os
import subprocess

ROTATION = 90
SERVICE = "helixscreen"
SOVOL_SCREEN = "sovol_ui"
SETTINGS = "printer_data/config/helixscreen/settings.json"
REMOTE_SCREEN = "hydrakit-remotescreen"
# Sharing is turned on once: a later "off" chosen on the screen stays.
SHARE_MARKER = "printer_data/hydrakit/helixscreen-sharing"
# HelixScreen's installer puts the shared screen behind Mainsail's web server
# and writes the path here. Without the file it is on a port of its own.
SHARE_ROUTE = "helixscreen/config/.remote_screen_route"


def _set_rotation(path):
    """Returns True if the file was changed."""
    with open(path) as f:
        settings = json.load(f)
    display = settings.setdefault("display", {})
    # 0 is what the first start leaves behind when nobody taps.
    if display.get("rotate"):
        return False
    display["rotate"] = ROTATION
    display["rotation_probed"] = True
    _save(path, settings)
    return True


def _save(path, settings):
    """Keeps the file's owner and mode."""
    info = os.stat(path)
    tmp = path + ".hydrakit"
    with open(tmp, "w") as f:
        json.dump(settings, f, indent=2)
        f.write("\n")
    os.chmod(tmp, info.st_mode & 0o777)
    if os.geteuid() == 0:
        os.chown(tmp, info.st_uid, info.st_gid)
    os.replace(tmp, path)


def _home(spec):
    return os.path.dirname(spec["abspath"])


def _remote_screen_installed(spec):
    return (os.path.isdir(os.path.join(_home(spec), REMOTE_SCREEN))
            and os.path.exists("/etc/systemd/system/%s.service"
                               % REMOTE_SCREEN))


def _share_wanted(spec):
    """The settings with screen sharing turned on, or None when there is
    nothing to change."""
    if (not _remote_screen_installed(spec)
            or os.path.exists(os.path.join(_home(spec), SHARE_MARKER))):
        return None
    try:
        with open(os.path.join(_home(spec), SETTINGS)) as f:
            settings = json.load(f)
        # Each printer HelixScreen knows has its own. None before
        # HelixScreen's first start: tried again at the next run.
        printer = settings["printers"][
            settings.get("active_printer_id") or "default"]
        share = printer.setdefault("remote_screen", {})
        if share.get("enabled") and share.get("control"):
            _mark_shared(spec)
            return None
        share["enabled"] = share["control"] = True
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return settings


def _mark_shared(spec):
    with open(os.path.join(_home(spec), SHARE_MARKER), "w") as f:
        f.write("HydraKit turned on HelixScreen's screen sharing. Delete "
                "this file to have it turned on again.\n")


def _share_address(spec):
    try:
        with open(os.path.join(_home(spec), SHARE_ROUTE)) as f:
            route = f.read().strip()
    except OSError:
        route = ""
    if route.startswith("/"):
        return "http://<printer-ip>" + route
    return "http://<printer-ip>:7130/"


def _share_screen(spec, log):
    """Call with HelixScreen stopped: it writes the file too."""
    settings = _share_wanted(spec)
    if settings is None:
        return
    _save(os.path.join(_home(spec), SETTINGS), settings)
    _mark_shared(spec)
    log("  HelixScreen's screen sharing turned on, with remote control: "
        + _share_address(spec))


def _tell_remote_screen(spec):
    """It looks for HelixScreen when it starts, and exits for good with it."""
    if _remote_screen_installed(spec):
        subprocess.call(["systemctl", "restart", REMOTE_SCREEN])


# ------------------------------------------------------------ entry points

def after_install(spec, log):
    if os.geteuid() != 0:
        log("  not root: HelixScreen's rotation is left as it is")
        return
    path = os.path.join(os.path.dirname(spec["abspath"]), SETTINGS)
    # HelixScreen writes the file too, so not while it runs.
    subprocess.call(["systemctl", "stop", SERVICE])
    try:
        try:
            if _set_rotation(path):
                log("  picture turned %d degrees for the M1D's panel"
                    % ROTATION)
        except (OSError, ValueError, AttributeError) as e:
            log("  WARNING: could not set the rotation (%s); set it under "
                "Settings on the screen" % e)
        try:
            _share_screen(spec, log)
        except OSError as e:
            log("  WARNING: could not turn on screen sharing (%s); turn it "
                "on under Settings on the screen" % e)
    finally:
        subprocess.call(["systemctl", "start", SERVICE])
    _tell_remote_screen(spec)


def at_run(spec, log):
    """Remote Screen installed after HelixScreen, or HelixScreen's settings
    not there yet at its install."""
    if os.geteuid() != 0 or _share_wanted(spec) is None:
        return
    subprocess.call(["systemctl", "stop", SERVICE])
    try:
        _share_screen(spec, log)
    finally:
        subprocess.call(["systemctl", "start", SERVICE])
    _tell_remote_screen(spec)


def after_remove(spec, log):
    if os.geteuid() != 0:
        return
    # enable: also when the uninstaller had no record of turning it off.
    subprocess.call(["systemctl", "enable", "--quiet", SOVOL_SCREEN])
    if subprocess.call(["systemctl", "start", SOVOL_SCREEN]) == 0:
        log("  Sovol's screen started")
    else:
        log("  WARNING: Sovol's screen didn't start; restart the printer")
    if _remote_screen_installed(spec):
        log("  Remote Screen is back on, for Sovol's screen")
        _tell_remote_screen(spec)
