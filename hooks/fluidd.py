"""HydraKit hook for Fluidd on the Sovol M1D.

Fluidd gets an nginx site of its own on port 81, beside Sovol's Mainsail on
port 80. The site is made from Sovol's own Mainsail site
(/etc/nginx/sites-available/mainsail) with the port, the folder and the log
names changed, so it has the same Moonraker and camera settings and follows
them when a firmware update changes them. Sovol's site is only read.
"""

import os
import re
import subprocess

PORT = 81
MAINSAIL_SITE = "/etc/nginx/sites-available/mainsail"
SITE = "/etc/nginx/sites-available/fluidd"
ENABLED = "/etc/nginx/sites-enabled/fluidd"
MARKER = "# Written by HydraKit's fluidd hook"
HEADER = (MARKER + " from Sovol's Mainsail site; rewritten at every\n"
          "# HydraKit run and removed with the plugin. Fluidd on port %d.\n\n"
          % PORT)
LISTEN_RE = re.compile(r"^(\s*listen\s+(?:\[::\]:)?)\d+\b", re.M)
ROOT_RE = re.compile(r"^(\s*root\s+)[^;]+;", re.M)
LOG_RE = re.compile(r"^(\s*(?:access|error)_log\s+\S*?)mainsail(-\w+\.log)",
                    re.M)


def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return None


def _render(spec):
    """Fluidd's site, or None if Sovol's Mainsail site isn't as expected."""
    text = _read(MAINSAIL_SITE)
    if text is None:
        return None
    text, listens = LISTEN_RE.subn(lambda m: m.group(1) + str(PORT), text)
    text, roots = ROOT_RE.subn(
        lambda m: m.group(1) + spec["abspath"] + ";", text)
    if not listens or roots != 1:
        return None
    return HEADER + LOG_RE.sub(r"\1fluidd\2", text)


def _nginx_ok(log):
    res = subprocess.run(["nginx", "-t"], stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, universal_newlines=True)
    if res.returncode != 0:
        for line in res.stdout.strip().splitlines():
            log("  | " + line)
    return res.returncode == 0


def _reload(log):
    if subprocess.call(["systemctl", "reload", "nginx"]) != 0:
        log("WARNING: nginx didn't reload; the change to Fluidd's site "
            "applies at the next boot")


def _ensure_site(spec, log):
    """Writes and enables the site; reloads nginx if anything changed."""
    if os.geteuid() != 0:
        log("  not root: Fluidd's nginx site is left as it is")
        return
    if not os.path.isdir(os.path.dirname(ENABLED)):
        log("WARNING: nginx's sites folder not found; Fluidd isn't served")
        return
    text = _render(spec)
    if text is None:
        log("WARNING: Sovol's Mainsail site (%s) isn't as expected; "
            "Fluidd's site is left as it is" % MAINSAIL_SITE)
        return
    current = _read(SITE)
    if current == text and os.path.realpath(ENABLED) == SITE:
        return
    if current is not None and MARKER not in current:
        log("  %s is not HydraKit's; leaving it alone" % SITE)
        return
    with open(SITE, "w") as f:
        f.write(text)
    if os.path.lexists(ENABLED):
        os.remove(ENABLED)
    os.symlink(SITE, ENABLED)
    if not _nginx_ok(log):
        # A broken site would take Mainsail down at nginx's next start.
        os.remove(ENABLED)
        log("WARNING: nginx rejected Fluidd's site, so it's turned off")
        return
    log("  serving Fluidd on port %d" % PORT)
    _reload(log)


# ------------------------------------------------------------ entry points

def after_install(spec, log):
    _ensure_site(spec, log)


def at_run(spec, log):
    """On every HydraKit run while Fluidd is installed."""
    _ensure_site(spec, log)


def before_remove(spec, log):
    if os.geteuid() != 0:
        return
    removed = False
    if os.path.lexists(ENABLED) and os.path.realpath(ENABLED) == SITE:
        os.remove(ENABLED)
        removed = True
    if MARKER in (_read(SITE) or ""):
        os.remove(SITE)
        removed = True
    if removed:
        log("  Fluidd's nginx site removed")
        _reload(log)
