"""HydraKit hook for HelixScreen on the Sovol M1D.

Rotation: the M1D's panel is 480x854, mounted on its side, and HelixScreen
doesn't know that: with no answer to its first-start question the picture
stays sideways. The hook sets the rotation after an install. Later changes are
the user's: it runs only then, and leaves a rotation that is already set alone.

Removal: HelixScreen's uninstaller enables Sovol's screen again but doesn't
start it, which would leave the panel dark until the next boot.
"""

import json
import os
import subprocess

ROTATION = 90
SERVICE = "helixscreen"
SOVOL_SCREEN = "sovol_ui"
SETTINGS = "printer_data/config/helixscreen/settings.json"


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
    info = os.stat(path)
    tmp = path + ".hydrakit"
    with open(tmp, "w") as f:
        json.dump(settings, f, indent=2)
        f.write("\n")
    os.chmod(tmp, info.st_mode & 0o777)
    if os.geteuid() == 0:
        os.chown(tmp, info.st_uid, info.st_gid)
    os.replace(tmp, path)
    return True


# ------------------------------------------------------------ entry points

def after_install(spec, log):
    if os.geteuid() != 0:
        log("  not root: HelixScreen's rotation is left as it is")
        return
    path = os.path.join(os.path.dirname(spec["abspath"]), SETTINGS)
    # HelixScreen writes the file too, so not while it runs.
    subprocess.call(["systemctl", "stop", SERVICE])
    try:
        if _set_rotation(path):
            log("  picture turned %d degrees for the M1D's panel" % ROTATION)
    except (OSError, ValueError, AttributeError) as e:
        log("  WARNING: could not set the rotation (%s); set it under "
            "Settings on the screen" % e)
    finally:
        subprocess.call(["systemctl", "start", SERVICE])


def after_remove(spec, log):
    if os.geteuid() != 0:
        return
    # enable: also when the uninstaller had no record of turning it off.
    subprocess.call(["systemctl", "enable", "--quiet", SOVOL_SCREEN])
    if subprocess.call(["systemctl", "start", SOVOL_SCREEN]) == 0:
        log("  Sovol's screen started")
    else:
        log("  WARNING: Sovol's screen didn't start; restart the printer")
