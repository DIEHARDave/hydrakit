"""HydraKit hook for Fluidd on the Sovol M1D.

Fluidd gets an nginx site of its own beside Sovol's Mainsail. One of them is
on port 80 (Mainsail, unless [web] port_80 in hydrakit_plugins.cfg says
fluidd; the WEB macro sets it) and the other on port 81. Fluidd's site is
made from Sovol's own Mainsail site (/etc/nginx/sites-available/mainsail)
with the port, the folder and the log names changed, so it has the same
Moonraker and camera settings and follows them when a firmware update changes
them. In Sovol's site only the port in the listen lines ever changes, and it
goes back to 80 when the plugin or HydraKit is removed.
"""

import os
import re
import subprocess

PORTS = (80, 81)
MAINSAIL_SITE = "/etc/nginx/sites-available/mainsail"
SITE = "/etc/nginx/sites-available/fluidd"
ENABLED = "/etc/nginx/sites-enabled/fluidd"
MARKER = "# Written by HydraKit's fluidd hook"
HEADER = (MARKER + " from Sovol's Mainsail site; rewritten at every\n"
          "# HydraKit run and removed with the plugin. Fluidd on port %d.\n\n")
LISTEN_RE = re.compile(r"^(\s*listen\s+(?:\[::\]:)?)(?:80|81)\b", re.M)
ROOT_RE = re.compile(r"^(\s*root\s+)[^;]+;", re.M)
LOG_RE = re.compile(r"^(\s*(?:access|error)_log\s+\S*?)mainsail(-\w+\.log)",
                    re.M)


def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return None


def _write(path, text):
    with open(path, "w") as f:
        f.write(text)


def _on_port(text, port):
    """The site with its listen lines on the port, and how many it has."""
    return LISTEN_RE.subn(lambda m: m.group(1) + str(port), text)


def _render(spec, mainsail, port):
    """Fluidd's site, or None if Sovol's Mainsail site isn't as expected."""
    text, listens = _on_port(mainsail, port)
    text, roots = ROOT_RE.subn(
        lambda m: m.group(1) + spec["abspath"] + ";", text)
    if not listens or roots != 1:
        return None
    return HEADER % port + LOG_RE.sub(r"\1fluidd\2", text)


def _nginx_ok(log):
    res = subprocess.run(["nginx", "-t"], stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, universal_newlines=True)
    if res.returncode != 0:
        for line in res.stdout.strip().splitlines():
            log("  | " + line)
    return res.returncode == 0


def _reload(log):
    # Restart: nginx isn't running if both sites were on one port at boot.
    if subprocess.call(["systemctl", "reload-or-restart", "nginx"]) != 0:
        log("WARNING: nginx didn't reload; the change to the web interfaces "
            "applies at the next boot")


def _ensure_site(spec, log, fluidd_first):
    """Writes and enables Fluidd's site and puts both on their ports;
    reloads nginx if anything changed."""
    if os.geteuid() != 0:
        log("  not root: Fluidd's nginx site is left as it is")
        return
    if not os.path.isdir(os.path.dirname(ENABLED)):
        log("WARNING: nginx's sites folder not found; Fluidd isn't served")
        return
    port, mainsail_port = PORTS if fluidd_first else PORTS[::-1]
    mainsail = _read(MAINSAIL_SITE)
    text = None if mainsail is None else _render(spec, mainsail, port)
    if text is None:
        log("WARNING: Sovol's Mainsail site (%s) isn't as expected; "
            "Fluidd's site is left as it is" % MAINSAIL_SITE)
        return
    current = _read(SITE)
    moved = _on_port(mainsail, mainsail_port)[0]
    if (current == text and moved == mainsail
            and os.path.realpath(ENABLED) == SITE):
        return
    if current is not None and MARKER not in current:
        log("  %s is not HydraKit's; leaving it alone" % SITE)
        return
    _write(SITE, text)
    if moved != mainsail:
        _write(MAINSAIL_SITE, moved)
    if os.path.lexists(ENABLED):
        os.remove(ENABLED)
    os.symlink(SITE, ENABLED)
    if not _nginx_ok(log):
        # A broken site would take Mainsail down at nginx's next start.
        os.remove(ENABLED)
        # Alone, Mainsail belongs on port 80.
        _write(MAINSAIL_SITE, _on_port(mainsail, PORTS[0])[0])
        log("WARNING: nginx rejected Fluidd's site, so it's turned off")
        _reload(log)
        return
    log("  serving Fluidd on port %d, Mainsail on port %d"
        % (port, mainsail_port))
    _reload(log)


# ------------------------------------------------------------ entry points

def after_install(spec, log):
    _ensure_site(spec, log, spec["web_port80"] == "fluidd")


def at_run(spec, log):
    """On every HydraKit run while Fluidd is installed."""
    _ensure_site(spec, log, spec["web_port80"] == "fluidd")


def at_uninstall(spec, log):
    """HydraKit goes and Fluidd stays: nothing looks after a swap any more,
    so both go back to their usual ports."""
    _ensure_site(spec, log, False)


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
    mainsail = _read(MAINSAIL_SITE)
    if mainsail is not None:
        moved = _on_port(mainsail, PORTS[0])[0]
        if moved != mainsail:
            _write(MAINSAIL_SITE, moved)
            log("  Mainsail is on port %d again" % PORTS[0])
            removed = True
    if removed:
        log("  Fluidd's nginx site removed")
        _reload(log)
