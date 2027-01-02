#!/usr/bin/env python3
"""HydraKit for the Sovol M1D: plugins and their updates on Sovol's firmware.

Installs and removes the plugins listed in plugins.moonraker.conf to match
the choices in ~/printer_data/config/hydrakit_plugins.cfg, lists them in
Moonraker's update manager, and keeps all of it in place when Sovol's
firmware puts its own printer.cfg and moonraker.conf back.

    hydrakit.py run          Repair, then install or remove plugins. Needs
                             root. hydrakit.service runs this at boot,
                             whenever hydrakit_plugins.cfg is saved, and
                             after Moonraker updates HydraKit.
    hydrakit.py repair       Put HydraKit's lines back in printer.cfg and
                             moonraker.conf if they are gone. Quick, and
                             needs no network. Runs before Klipper starts
                             (hydrakit-repair.service), whenever one of the
                             two files changes, and from dpkg right after a
                             Sovol firmware update unpacks (--dpkg).
    hydrakit.py list         Show the plugins and which are installed.
    hydrakit.py make-stick DIR
                             Make a USB stick (mounted at DIR) that puts
                             HydraKit back on a printer that lost it.
    hydrakit.py uninstall    Remove HydraKit. Needs root.

What Sovol's firmware does, and what HydraKit does about it:

  - A firmware update is a Debian package that replaces printer.cfg,
    moonraker.conf and the other files in the config folder with Sovol's.
    dpkg calls "repair --dpkg" as soon as the package has unpacked, before
    Sovol's updater restarts Klipper and Moonraker.
  - config_guard.service copies Sovol's printer.cfg back at boot when it
    looks damaged, and Factory reset copies all of Sovol's config files
    back. hydrakit-repair.service runs after config_guard and before
    Klipper, and again whenever printer.cfg or moonraker.conf changes.

HydraKit keeps one line in each of Sovol's two files, [include
hydrakit_includes.cfg] in printer.cfg and [include hydrakit.conf] in
moonraker.conf. It remembers the other [include] lines that plugins or the
owner added, and puts those back as well when Sovol's file returns.

HydraKit never changes Sovol's Klipper and Moonraker: see
moonraker/hydrakit.py. Three plugins do, and only if the files are exactly
the ones they were made for: sovol-m1d-heater-limits (two Klipper files),
sovol-m1d-skip-object (one) and sovol-m1d-moonraker (all of Moonraker).

Standard library only (Python 3.9 on the M1D).
"""

import argparse
import configparser
import contextlib
import fcntl
import glob
import importlib.util
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
import zipfile

REPO_DIR = os.path.dirname(os.path.realpath(__file__))
REGISTRY = os.path.join(REPO_DIR, "plugins.moonraker.conf")
# The printer's user owns the home folder (sovol). Tests point this at a
# copy of the printer's files.
HOME = os.environ.get("HYDRAKIT_HOME", "/home/sovol")
USER_PW = pwd.getpwuid(os.stat(HOME).st_uid)
USER = USER_PW.pw_name
ROOT = os.geteuid() == 0
SELF_NAME = "hydrakit"
SELF_DIR = os.path.join(HOME, "hydrakit")
SELF_ORIGIN = "https://github.com/DIEHARDave/hydrakit.git"
DATA_DIR = os.path.join(HOME, "printer_data")
CONFIG_DIR = os.path.join(DATA_DIR, "config")
# Sovol's own copy of the config files, which config_guard and Factory
# reset copy back. Read to tell Sovol's [include] lines from added ones;
# never written.
STOCK_DIR = os.path.join(HOME, "patch", "config")
MOONRAKER_CONF = os.path.join(CONFIG_DIR, "moonraker.conf")
PRINTER_CFG = os.path.join(CONFIG_DIR, "printer.cfg")
SELECTION = os.path.join(CONFIG_DIR, "hydrakit_plugins.cfg")
# Moonraker's side: the update manager and the [hydrakit] component.
# Written on every run.
GENERATED = os.path.join(CONFIG_DIR, "hydrakit.conf")
# Klipper's side: what printer.cfg includes.
INCLUDES = os.path.join(CONFIG_DIR, "hydrakit_includes.cfg")
MACROS_SRC = os.path.join(REPO_DIR, "klipper", "hydrakit-macros.cfg")
MACROS_LINK = os.path.join(CONFIG_DIR, "hydrakit-macros.cfg")
KLIPPER_INCLUDE = "[include %s]" % os.path.basename(INCLUDES)
MOONRAKER_INCLUDE = "[include %s]" % os.path.basename(GENERATED)
ASVC = os.path.join(DATA_DIR, "moonraker.asvc")
WORK_DIR = os.path.join(DATA_DIR, "hydrakit")
STATE = os.path.join(WORK_DIR, "state.json")
GENERATED_SAVED = os.path.join(WORK_DIR, "hydrakit.conf.saved")
SELECTION_SAVED = os.path.join(WORK_DIR, "hydrakit_plugins.cfg.saved")
BACKUP_DIR = os.path.join(WORK_DIR, "before-hydrakit")
# What a plugin replaced (Sovol's Mainsail), for when it is removed.
STOCK_KEEP = os.path.join(WORK_DIR, "stock")
STAGING = os.path.join(WORK_DIR, "staging")
HOOKS_DIR = os.path.join(REPO_DIR, "hooks")
RUN_LOCK = os.path.join(WORK_DIR, ".run.lock")
EDIT_LOCK = os.path.join(WORK_DIR, ".edit.lock")
LOG = os.path.join(DATA_DIR, "logs", "hydrakit.log")
MOONRAKER_DIR = os.path.join(HOME, "moonraker")
COMPONENT_SRC = os.path.join(REPO_DIR, "moonraker", "hydrakit.py")
COMPONENTS_DIR = os.path.join(MOONRAKER_DIR, "moonraker", "components")
COMPONENT_LINK = os.path.join(COMPONENTS_DIR, "hydrakit.py")
COMPONENT_SECTION = "hydrakit"
MOONRAKER_GIT_EXCLUDE = os.path.join(MOONRAKER_DIR, ".git", "info", "exclude")
COMPONENT_REL = "moonraker/components/hydrakit.py"
SAVE_CONFIG_MARK = \
    "#*# <---------------------- SAVE_CONFIG ---------------------->"

SYSTEMD = "/etc/systemd/system"
# (file in system/, where it goes, mode)
SYSTEM_FILES = [
    ("hydrakit.service", SYSTEMD + "/hydrakit.service", 0o644),
    ("hydrakit.path", SYSTEMD + "/hydrakit.path", 0o644),
    ("hydrakit-repair.service", SYSTEMD + "/hydrakit-repair.service", 0o644),
    ("hydrakit-printer.path", SYSTEMD + "/hydrakit-printer.path", 0o644),
    ("hydrakit-moonraker.path", SYSTEMD + "/hydrakit-moonraker.path", 0o644),
    # dpkg runs the hook after every package operation: Sovol's firmware
    # update is one.
    ("hydrakit-dpkg-hook", "/usr/local/sbin/hydrakit-dpkg-hook", 0o755),
    ("dpkg.cfg", "/etc/dpkg/dpkg.cfg.d/hydrakit", 0o644),
]
UNITS_ENABLED = ("hydrakit.service", "hydrakit.path",
                 "hydrakit-repair.service", "hydrakit-printer.path",
                 "hydrakit-moonraker.path")
PATH_UNITS = tuple(u for u in UNITS_ENABLED if u.endswith(".path"))
# After a firmware update: a full run once Sovol's updater has finished.
AFTER_UPDATE_DELAY = 120

# The web interfaces that share ports 80 and 81; the first is the default.
WEB_UIS = ("mainsail", "fluidd")
CLOCK_VALID_AFTER = 1790000000  # 2026-09-21; the M1D has no clock battery
NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
# A release tag: v1.2.3 or v1.2.3-beta.4.
VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$")
GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
OPTION_PREFIX = "hydrakit_"
INCLUDE_LINE_RE = re.compile(r"^\[include\s+([^\]]+)\]\s*$")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
USER_ENV = {
    "HOME": HOME,
    "USER": USER,
    "LOGNAME": USER,
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    "LANG": "C.UTF-8",
    "TERM": "dumb",
}
# Tests on a copy of the printer's files run without root and keep their
# own environment (their systemctl, first on the PATH, needs it).
if "HYDRAKIT_HOME" in os.environ:
    USER_ENV = dict(os.environ, HOME=HOME)

_log_file = None
_quiet = False


def log(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
    if not _quiet:
        print(line, flush=True)
    if _log_file is not None:
        _log_file.write(line + "\n")
        _log_file.flush()


def open_log():
    global _log_file
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    if os.path.exists(LOG) and os.path.getsize(LOG) > 512 * 1024:
        os.replace(LOG, LOG + ".1")
    _log_file = open(LOG, "a")
    give_to_user(LOG)


def require_root(command):
    # HYDRAKIT_NO_ROOT: tests on a copy of the printer's files. The parts
    # that need root (services, the dpkg hook) are left out.
    if not ROOT and not os.environ.get("HYDRAKIT_NO_ROOT"):
        sys.exit("hydrakit.py %s needs root: sudo %s %s"
                 % (command, sys.argv[0], command))


def give_to_user(path):
    if ROOT:
        os.lchown(path, USER_PW.pw_uid, USER_PW.pw_gid)


def make_dir(path):
    if not os.path.isdir(path):
        os.makedirs(path)
        give_to_user(path)


def read_text(path):
    """The file as it is on disk: undecodable bytes and line endings come
    back unchanged from write_text."""
    with open(path, encoding="utf-8", errors="surrogateescape",
              newline="") as f:
        return f.read()


def write_text(path, text):
    """Replaces path in one step, on the disk before it returns: a power
    cut leaves the old file or the new one, never part of one (Sovol's
    config_guard puts printer.cfg back when it looks damaged)."""
    try:
        mode = os.stat(path).st_mode & 0o7777
    except FileNotFoundError:
        mode = 0o644
    tmp = path + ".hydrakit.tmp"
    with open(tmp, "w", encoding="utf-8", errors="surrogateescape",
              newline="") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, mode)
    give_to_user(tmp)
    os.replace(tmp, path)


def write_if_changed(path, text):
    """Returns True if the file changed."""
    try:
        if read_text(path) == text:
            return False
    except FileNotFoundError:
        pass
    write_text(path, text)
    return True


def run_logged(cmd, cwd=None, as_user=False):
    """Runs cmd, copying its output to the log; returns True on success."""
    if as_user and ROOT and USER_PW.pw_uid != 0:
        cmd = ["runuser", "-u", USER, "--"] + cmd
    env = USER_ENV if as_user else None
    try:
        proc = subprocess.Popen(
            cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            universal_newlines=True, errors="replace")
    except OSError as e:
        log("  could not run %s: %s" % (cmd[0], e))
        return False
    for line in proc.stdout:
        line = ANSI_RE.sub("", line.rstrip())
        if line:
            log("  | " + line)
    return proc.wait() == 0


def user_output(cmd, cwd):
    # As the printer's user, so that git trusts its checkouts.
    if ROOT and USER_PW.pw_uid != 0:
        cmd = ["runuser", "-u", USER, "--"] + cmd
    try:
        res = subprocess.run(
            cmd, cwd=cwd, env=USER_ENV,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, universal_newlines=True)
    except OSError:
        return None
    return res.stdout.strip() if res.returncode == 0 else None


def systemctl(*args):
    try:
        return subprocess.call(("systemctl",) + args,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
    except OSError:
        return 127


@contextlib.contextmanager
def locked(path, wait=True):
    """Yields True with the lock held, or False if wait is off and another
    process has it."""
    make_dir(WORK_DIR)
    with open(path, "w") as lock:
        give_to_user(path)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except OSError:
            yield False
            return
        yield True


# ---------------------------------------------------------------- Moonraker

def moonraker_url():
    port = 7125
    try:
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        parser.read(MOONRAKER_CONF)
        port = parser.getint("server", "port", fallback=7125)
    except (configparser.Error, ValueError, OSError):
        pass
    return "http://127.0.0.1:%d" % port


def moonraker(method, path, timeout=10):
    req = urllib.request.Request(moonraker_url() + path, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())["result"]


def wait_moonraker(limit):
    deadline = time.time() + limit
    while True:
        try:
            moonraker("GET", "/server/info")
            return True
        except (OSError, ValueError, KeyError):
            if time.time() > deadline:
                return False
            time.sleep(5)


def print_state():
    try:
        res = moonraker("GET", "/printer/objects/query?print_stats=state")
        return res["status"]["print_stats"]["state"]
    except (OSError, ValueError, KeyError):
        return None


def printing():
    return print_state() in ("printing", "paused")


def wait_until_idle():
    """Installers and restarts wait for a running print to finish."""
    waiting = False
    while printing():
        if not waiting:
            log("A print is running; waiting for it to finish")
            waiting = True
        time.sleep(60)


def restart_service(name):
    """Never during a print: checked right before the restart."""
    wait_until_idle()
    log("Restarting " + name)
    systemctl("restart", name)


def restart_moonraker(klipper_new):
    """klipper_new: a plugin's installer has just restarted Klipper. What
    plugins do right after Klipper's start may need Moonraker (AFC reads and
    writes its lanes there), so Klipper waits until Moonraker is back."""
    if not klipper_new:
        restart_service("moonraker")
        wait_moonraker(180)
        return
    wait_until_idle()
    log("Restarting moonraker, with klipper stopped until it is back")
    systemctl("stop", "klipper")
    try:
        systemctl("restart", "moonraker")
        wait_moonraker(180)
    finally:
        systemctl("start", "klipper")


def main_pid(name):
    """The process of a running service, or None."""
    try:
        res = subprocess.run(
            ["systemctl", "show", "-p", "MainPID", "--value", name],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            universal_newlines=True)
        return int(res.stdout.strip() or 0) or None
    except (OSError, ValueError):
        return None


def wait_clock(limit=180):
    """The M1D has no clock battery: git's https needs the date that
    Sovol's time service sets once the network is up."""
    deadline = time.time() + limit
    while time.time() < CLOCK_VALID_AFTER:
        if time.time() > deadline:
            log("The clock is not set (%s); downloads may fail"
                % time.strftime("%Y-%m-%d"))
            return False
        time.sleep(5)
    return True


# ------------------------------------------------------------- system files

def system_text(name):
    with open(os.path.join(REPO_DIR, "system", name)) as f:
        return f.read()


def ensure_system():
    """Installs the services and the dpkg hook from the repo, so an update
    of HydraKit also brings new or changed ones. Root only."""
    if not ROOT:
        log("Not root: the services and the dpkg hook are left as they are")
        return
    if REPO_DIR != SELF_DIR:
        # The units run ~/hydrakit/hydrakit.py.
        log("Not installing the services: HydraKit is in %s, not %s"
            % (REPO_DIR, SELF_DIR))
        return
    changed, restart = False, []
    for name, dst, mode in SYSTEM_FILES:
        text = system_text(name)
        try:
            with open(dst) as f:
                if f.read() == text and os.stat(dst).st_mode & 0o777 == mode:
                    continue
        except FileNotFoundError:
            pass
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = dst + ".tmp"
        with open(tmp, "w") as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, dst)
        log("Installed " + dst)
        if dst.startswith(SYSTEMD):
            changed = True
            if name.endswith(".path"):
                restart.append(name)
    if changed:
        systemctl("daemon-reload")
    for unit in UNITS_ENABLED:
        if systemctl("-q", "is-enabled", unit) != 0:
            log("Enabling " + unit)
            systemctl("enable", "-q", unit)
            if unit in PATH_UNITS and unit not in restart:
                restart.append(unit)
    for unit in restart:
        # A path unit watches what it was started with until restarted.
        systemctl("restart", unit)


def remove_system():
    if not ROOT:
        return
    systemctl("disable", "--now", "-q", *PATH_UNITS)
    systemctl("disable", "-q", "hydrakit.service", "hydrakit-repair.service")
    for _name, dst, _mode in SYSTEM_FILES:
        with contextlib.suppress(FileNotFoundError):
            os.remove(dst)
            log("Removed " + dst)
    systemctl("daemon-reload")


# ---------------------------------------------- Sovol's two files, our lines

def config_part(text):
    """(config, SAVE_CONFIG block): Klipper's saved calibration must stay
    last, and config_guard puts Sovol's printer.cfg back if anything but
    '#' lines follows the marker."""
    head, mark, tail = text.partition(SAVE_CONFIG_MARK)
    return head, mark + tail


def include_lines(text):
    """The [include ...] lines of the config part, in order."""
    return [line.strip() for line in config_part(text)[0].splitlines()
            if not line[:1].isspace() and INCLUDE_LINE_RE.match(line.strip())]


def has_line(text, line):
    return line in include_lines(text)


def add_lines(text, lines):
    """text with the lines added: right above SAVE_CONFIG's block, or at the
    end of a file without one. Nothing else changes, so remove_line can
    take a line out again exactly."""
    if not lines:
        return text
    head, rest = config_part(text)
    if rest:
        if head and not head.endswith("\n"):
            head += "\n"
        return head + "".join(l + "\n\n" for l in lines) + rest
    if text and not text.endswith("\n"):
        text += "\n"
    return text + "".join("\n" + l + "\n" for l in lines)


def remove_line(text, line):
    """text without the include line, as it was before add_lines."""
    head, rest = config_part(text)
    if rest and (line + "\n\n") in head:
        return head.replace(line + "\n\n", "", 1) + rest
    if not rest and ("\n" + line + "\n") in head:
        i = head.rindex("\n" + line + "\n")
        return head[:i] + head[i + len(line) + 2:]
    kept, done = [], False
    for l in head.splitlines(True):
        if not done and l.strip() == line and not l[:1].isspace():
            done = True
            continue
        kept.append(l)
    return "".join(kept) + rest


def fix_misplaced_includes(text):
    """Moves [include] lines that an installer appended below SAVE_CONFIG's
    block to above it. Below it Klipper stops reading the saved calibration,
    and config_guard puts Sovol's printer.cfg back at the next boot.
    Returns (text, the lines moved)."""
    head, rest = config_part(text)
    if not rest:
        return text, []
    kept, moved = [], []
    for line in rest.splitlines(True):
        if INCLUDE_LINE_RE.match(line.strip()) and not line[:1].isspace():
            moved.append(line.strip())
        else:
            kept.append(line)
    if not moved:
        return text, []
    rest = "".join(kept)
    new = [l for l in moved if not has_line(text, l)]
    return add_lines(head + rest, new), moved


def include_target_exists(line):
    m = INCLUDE_LINE_RE.match(line)
    return bool(m and glob.glob(os.path.join(CONFIG_DIR, m.group(1).strip())))


def stock_includes(name):
    try:
        return set(include_lines(read_text(os.path.join(STOCK_DIR, name))))
    except OSError:
        return set()


SOVOL_FILES = ((PRINTER_CFG, KLIPPER_INCLUDE),
               (MOONRAKER_CONF, MOONRAKER_INCLUDE))


def remember_includes(state):
    """Records the [include] lines that are not Sovol's, in order, while
    ours is among them: repair_file puts them back with ours when Sovol's
    file returns."""
    saved = state.setdefault("includes", {})
    for path, ours in SOVOL_FILES:
        name = os.path.basename(path)
        try:
            lines = include_lines(read_text(path))
        except OSError:
            continue
        if ours not in lines:
            continue
        stock = stock_includes(name)
        saved[name] = [l for l in lines if l == ours or l not in stock]


def repair_file(path, ours, saved):
    """Puts our include line back in one of Sovol's two files, with the
    remembered lines of plugins and the owner whose files are still there.
    Returns (changed, replaced): replaced means our line was gone, so
    Sovol's file came back."""
    if not os.path.isfile(path):
        return False, False
    with locked(EDIT_LOCK):
        text = read_text(path)
        new, moved = fix_misplaced_includes(text)
        if moved:
            log("%s: moved %s above the saved calibration"
                % (os.path.basename(path), ", ".join(moved)))
        replaced = not has_line(new, ours)
        if replaced:
            wanted = [l for l in (saved or []) if l != ours
                      and include_target_exists(l)]
            # Ours first: the macros load before the plugins that use them.
            missing = [l for l in [ours] + wanted if not has_line(new, l)]
            new = add_lines(new, missing)
            log("%s: added %s" % (os.path.basename(path), ", ".join(missing)))
        if new == text:
            return False, replaced
        write_text(path, new)
    return True, replaced


def includes_text():
    return ("# HydraKit: what printer.cfg loads for it. Written by HydraKit; "
            "don't edit.\n"
            "[include %s]\n" % os.path.basename(MACROS_LINK))


def replace_link(src, link):
    tmp = link + ".tmp"
    with contextlib.suppress(FileNotFoundError):
        os.remove(tmp)
    os.symlink(src, tmp)
    give_to_user(tmp)
    os.replace(tmp, link)


def ensure_own_files():
    """Our files in the config folder, there before a line includes them:
    Klipper and Moonraker don't start when an included file is missing.
    Returns (Klipper's changed, Moonraker's changed)."""
    klipper = False
    if os.path.realpath(MACROS_LINK) != MACROS_SRC:
        replace_link(MACROS_SRC, MACROS_LINK)
        klipper = True
    klipper = write_if_changed(INCLUDES, includes_text()) or klipper
    moon = False
    if not os.path.isfile(GENERATED):
        # Factory reset took it: the last one written, or just enough for
        # Moonraker to start. The next run writes the real one.
        try:
            text = read_text(GENERATED_SAVED)
        except OSError:
            text = "[%s]\n" % COMPONENT_SECTION
        write_text(GENERATED, text)
        log("Put %s back" % os.path.basename(GENERATED))
        moon = True
    if not os.path.isfile(SELECTION) and os.path.isfile(SELECTION_SAVED):
        write_text(SELECTION, read_text(SELECTION_SAVED))
        log("Put %s back" % os.path.basename(SELECTION))
    return klipper, moon


def ensure_component():
    """Links the Moonraker component. Returns True if Moonraker needs a
    restart to load it."""
    if not os.path.isdir(COMPONENTS_DIR):
        log("WARNING: Moonraker's components folder not found")
        return False
    changed = False
    if os.path.realpath(COMPONENT_LINK) != COMPONENT_SRC:
        replace_link(COMPONENT_SRC, COMPONENT_LINK)
        log("Linked the Moonraker component")
        changed = True
    exclude_component(True)
    return changed


def exclude_component(present):
    """Keeps the linked component out of Moonraker's own git status."""
    info = os.path.dirname(MOONRAKER_GIT_EXCLUDE)
    if not os.path.isdir(info):
        return
    try:
        lines = read_text(MOONRAKER_GIT_EXCLUDE).splitlines()
    except OSError:
        lines = []
    out = [l for l in lines if l.strip() != COMPONENT_REL]
    if present:
        out.append(COMPONENT_REL)
    if out != lines:
        with open(MOONRAKER_GIT_EXCLUDE, "w", encoding="utf-8") as f:
            f.write("\n".join(out) + "\n")
        with contextlib.suppress(OSError):
            owner = os.stat(info)
            os.chown(MOONRAKER_GIT_EXCLUDE, owner.st_uid, owner.st_gid)


def repair_files(state):
    """Everything "repair" does to files. Returns (Klipper's config
    changed, Moonraker's config changed, one of Sovol's files came back)."""
    make_dir(WORK_DIR)
    klipper, moon = ensure_own_files()
    moon = ensure_component() or moon
    saved = state.get("includes", {})
    replaced = False
    for path, ours in SOVOL_FILES:
        changed, back = repair_file(path, ours,
                                    saved.get(os.path.basename(path)))
        replaced = replaced or back
        if path == PRINTER_CFG:
            klipper = klipper or changed
        else:
            moon = moon or changed
    return klipper, moon, replaced


# ------------------------------------------------------------------ plugins

def expand(path):
    return os.path.join(HOME, path[2:]) if path.startswith("~/") else path


def plugin_url(p):
    return re.sub(r"\.git$", "", p["repo"])


def flag(o, key):
    return o.get(OPTION_PREFIX + key, "").strip().lower() in ("yes", "true", "1")


def load_registry():
    """Reads plugins.moonraker.conf: Moonraker [update_manager] sections,
    plus hydrakit_* options that only HydraKit reads."""
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    with open(REGISTRY) as f:
        parser.read_file(f)
    plugins = []
    for section in parser.sections():
        m = re.match(r"update_manager\s+(\S+)$", section)
        o = dict(parser.items(section))
        name = m.group(1) if m else ""
        path = os.path.realpath(expand(o.get("path", "")))
        kind = {"git_repo": "git", "web": "web"}.get(o.get("type"))
        hook = o.get(OPTION_PREFIX + "hook", "")
        if (not m or not NAME_RE.match(name) or name == SELF_NAME
                or name in ("klipper", "moonraker", "system")
                or kind is None
                or (kind == "git" and not o.get("origin"))
                or (kind == "web" and not GITHUB_REPO_RE.match(
                    o.get("repo", "")))
                or (hook and not (NAME_RE.match(hook) and os.path.isfile(
                    os.path.join(HOOKS_DIR, hook + ".py"))))
                or (kind == "web" and flag(o, "keep_stock")
                    and flag(o, "installer"))
                or not path.startswith(HOME + "/")):
            log("Skipping an invalid entry in %s: [%s]"
                % (os.path.basename(REGISTRY), section))
            continue
        plugins.append({
            "name": name,
            "title": o.get(OPTION_PREFIX + "title", name),
            "description": o.get(OPTION_PREFIX + "description", ""),
            "kind": kind,
            # git: the clone URL. web: the GitHub project's page; its
            # releases are read from "github" (owner/name).
            "repo": (o["origin"] if kind == "git"
                     else "https://github.com/" + o["repo"]),
            "github": o.get("repo", ""),
            "asset": o.get(OPTION_PREFIX + "asset", name + ".zip"),
            "persistent_files": o.get("persistent_files", "").split(),
            "hook": hook,
            "keep_stock": flag(o, "keep_stock"),
            # web: "asset" is the release's own install script. It installs,
            # updates and removes the program; Moonraker gets no entry.
            "installer": kind == "web" and flag(o, "installer"),
            "min_version": o.get(OPTION_PREFIX + "min_version", ""),
            "path": o["path"],
            "abspath": path,
            "branch": o.get("primary_branch", "master"),
            "channel": o.get("channel", "stable"),
            "install": (o.get(OPTION_PREFIX + "install", "install.sh")
                        if kind == "git" else None),
            "uninstall": (o.get(OPTION_PREFIX + "uninstall", "uninstall.sh")
                          if kind == "git" else None),
            # Listed only where it's installed (or chosen), so it can be
            # turned off there; hidden everywhere else.
            "retired": flag(o, "retired"),
            # The installer has to run again after each update.
            "rerun_install": kind == "git" and flag(o, "rerun_install"),
            # What Moonraker gets: the section without HydraKit's options.
            "moonraker": [(k, v) for k, v in parser.items(section)
                          if not k.startswith(OPTION_PREFIX)],
        })
    return plugins


def load_state():
    state = {}
    try:
        with open(STATE) as f:
            state = json.load(f)
    except (OSError, ValueError):
        pass
    if not isinstance(state, dict):
        state = {}
    state.setdefault("installed", {})
    # Plugins whose install failed: tried again at the next run.
    state.setdefault("failed", {})
    state.setdefault("includes", {})
    # The commit each rerun_install plugin's installer last ran for.
    state.setdefault("commits", {})
    return state


def save_state(state):
    make_dir(WORK_DIR)
    write_if_changed(STATE, json.dumps(state, indent=2, sort_keys=True) + "\n")


def same_repo(a, b):
    def norm(url):
        return re.sub(r"(\.git)?/*$", "", url.strip()).lower()
    return norm(a) == norm(b)


def is_installed(p, state):
    if p["name"] in state["installed"]:
        return True
    if p["name"] in state.get("failed", {}):
        return False
    if p["kind"] == "web":
        # keep_stock: the folder is there on every printer (Sovol's
        # Mainsail), so only HydraKit's own install counts. Others: one
        # installed by hand from the same project's release counts too.
        return not p["keep_stock"] and same_release(p, p["abspath"])
    # Cloned by hand, before HydraKit.
    if not os.path.isdir(os.path.join(p["abspath"], ".git")):
        return False
    origin = user_output(["git", "remote", "get-url", "origin"], p["abspath"])
    return origin is not None and same_repo(origin, p["repo"])


def update_header_re(name, commented=False):
    return re.compile(r"^%s\[update_manager\s+(client\s+)?%s\]\s*$"
                      % ("#" if commented else "", re.escape(name)))


def other_conf_files():
    return [p for p in sorted(glob.glob(os.path.join(CONFIG_DIR, "*.conf")))
            if p != GENERATED]


def own_update_file(name):
    """The config file other than ours that declares [update_manager name],
    e.g. one a plugin's installer added, or None. A section switched off
    (commented out with #) counts too. Moonraker refuses to start when a
    section is declared twice."""
    active, commented = update_header_re(name), update_header_re(name, True)
    for path in other_conf_files():
        try:
            lines = read_text(path).splitlines()
        except OSError:
            continue
        if any(active.match(l) or commented.match(l) for l in lines):
            return path
    return None


def base_section_elsewhere():
    """The file other than ours that turns the update manager on with its
    own [update_manager] section, or None."""
    for path in other_conf_files():
        try:
            lines = read_text(path).splitlines()
        except OSError:
            continue
        if any(re.match(r"^\[update_manager\]\s*$", l) for l in lines):
            return path
    return None


def update_block(lines, name, commented):
    """(first, end) line indexes of the [update_manager name] section, as
    written or commented out with #, or None."""
    header = update_header_re(name, commented)
    for i, line in enumerate(lines):
        if not header.match(line):
            continue
        j = i + 1
        while j < len(lines):
            t = lines[j].strip()
            if commented:
                if not t.startswith("#") or t.startswith("#["):
                    break
            elif t.startswith(("[", "#[")):
                break
            j += 1
        while j > i + 1 and not lines[j - 1].strip():
            j -= 1
        return i, j
    return None


def set_own_entry(path, name, enabled):
    """Comments a plugin's own update manager section out (updates: no in
    hydrakit_plugins.cfg) or back in. Returns True if the file changed."""
    lines = read_text(path).split("\n")
    block = update_block(lines, name, commented=enabled)
    if not block:
        return False
    for k in range(*block):
        if enabled:
            if lines[k].startswith("#"):
                lines[k] = lines[k][1:]
        elif lines[k].strip():
            lines[k] = "#" + lines[k]
    write_text(path, "\n".join(lines))
    log("Updates for %s turned %s in %s"
        % (name, "on" if enabled else "off", os.path.basename(path)))
    return True


def read_selection():
    """Returns {name: bool}, or None if the file doesn't exist yet. Raises
    configparser.Error if it can't be read."""
    if not os.path.exists(SELECTION):
        return None
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(SELECTION)
    choices = {}
    if parser.has_section("plugins"):
        for name in parser.options("plugins"):
            try:
                choices[name] = parser.getboolean("plugins", name)
            except ValueError:
                log("%s: '%s' is not yes or no; leaving it as it is"
                    % (os.path.basename(SELECTION), name))
    return choices


def read_updates_off():
    """The plugins set to no in the choices file's [updates] section: the
    update manager doesn't list them."""
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read(SELECTION)
    except configparser.Error:
        return set()
    off = set()
    if parser.has_section("updates"):
        for name in parser.options("updates"):
            try:
                if not parser.getboolean("updates", name):
                    off.add(name)
            except ValueError:
                log("%s: [updates] '%s' is not yes or no; updates stay on"
                    % (os.path.basename(SELECTION), name))
    return off


def read_web_port80():
    """The web interface the choices file's [web] section puts on port 80;
    the other one is on port 81 while the Fluidd plugin is installed."""
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read(SELECTION)
    except configparser.Error:
        return WEB_UIS[0]
    value = parser.get("web", "port_80", fallback="").strip().lower()
    if value and value not in WEB_UIS:
        log("%s: [web] port_80 must be mainsail or fluidd; using mainsail"
            % os.path.basename(SELECTION))
    return value if value in WEB_UIS else WEB_UIS[0]


def write_selection(plugins, choices, updates_off=(), web_port80=WEB_UIS[0]):
    lines = [
        "# HydraKit: choose which plugins are installed on this printer.",
        "#",
        "# The easy way: run PLUGINS in Mainsail's console. It opens a window",
        "# to turn each plugin on or off.",
        "#",
        "# Or edit this file. Set a plugin to yes to install it or no to remove it, then save.",
        "# The printer makes the change right away, or after the current print",
        "# finishes. Progress is logged in logs/hydrakit.log.",
        "#",
        "# HydraKit adds new plugins here as they are published. It keeps",
        "# your choices but not comments you add.",
        "",
        "[plugins]",
    ]
    for p in plugins:
        lines += [
            "# %s: %s" % (p["title"], p.get("description", "")),
            "# " + plugin_url(p),
            "%s: %s" % (p["name"], "yes" if choices[p["name"]] else "no"),
            "",
        ]
    lines += [
        "[updates]",
        "# Updates in Mainsail's update manager, for each installed plugin:",
        "# yes (listed) or no (left out). The PLUGINS macro sets these too.",
    ]
    # The component reads "updates itself" for its PLUGINS window.
    lines += ["# %s: updates itself" % p["name"] if p["installer"]
              else "%s: %s" % (p["name"], "no" if p["name"] in updates_off
                               else "yes") for p in plugins]
    lines += [
        "",
        "[web]",
        "# The web interface at http://<printer-ip> (port 80): mainsail or",
        "# fluidd. The other one is at http://<printer-ip>:81 while the Fluidd",
        "# plugin is installed. The WEB macro swaps them.",
        "port_80: %s" % web_port80,
        "",
    ]
    text = "\n".join(lines)
    write_if_changed(SELECTION, text)
    # Factory reset may take the file: ensure_own_files puts this one back.
    write_if_changed(SELECTION_SAVED, text)


def run_plugin_script(p, key):
    """Runs the repo's install or uninstall script, if it has one. Plugins
    that only need to be cloned have none. As the printer's user, which may
    use sudo without a password on Sovol's firmware."""
    script = p.get(key)
    if not script or script == "none":
        return True
    path = os.path.join(p["abspath"], script)
    if not os.path.isfile(path):
        return True
    log("  running %s" % script)
    cmd = [path] if os.access(path, os.X_OK) else ["bash", path]
    return run_logged(cmd, cwd=p["abspath"], as_user=True)


def install_git_plugin(p):
    path = p["abspath"]
    if not os.path.exists(path):
        wait_clock()
        if not run_logged(["git", "clone", "-q", "--branch", p["branch"],
                           "--",
                           p["repo"], path], cwd=HOME, as_user=True):
            log("  could not download %s" % p["repo"])
            return False
        if p["channel"] == "stable":
            # Start on the newest release tag, as Moonraker's stable channel
            # would, not on untested commits at the branch head.
            tag = user_output(["git", "describe", "--tags", "--abbrev=0",
                               "--match", "v[0-9]*"], path)
            if tag and run_logged(["git", "reset", "-q", "--hard", tag],
                                  cwd=path, as_user=True):
                log("  on release %s" % tag)
    else:
        origin = user_output(["git", "remote", "get-url", "origin"], path)
        if origin is None or not same_repo(origin, p["repo"]):
            log("  %s exists but is not a copy of %s; move it out of the way"
                % (path, p["repo"]))
            return False
    return run_plugin_script(p, "install")


# ------------------------------------------------------------ web plugins
# type: web: a GitHub release zip unpacked into a folder (Mainsail, Fluidd).
# HydraKit makes the first install; Moonraker's update manager, which has
# this type built in, installs the updates.

def release_info(root):
    try:
        with open(os.path.join(root, "release_info.json")) as f:
            info = json.load(f)
    except (OSError, ValueError):
        return None
    return info if isinstance(info, dict) else None


def same_release(p, root):
    """True if the folder holds a release of the plugin's project."""
    info = release_info(root) or {}
    found = "%s/%s" % (info.get("project_owner"), info.get("project_name"))
    return found.lower() == p["github"].lower()


def load_hook(p):
    if not p.get("hook"):
        return None
    spec = importlib.util.spec_from_file_location(
        "hydrakit_hook_" + p["hook"],
        os.path.join(HOOKS_DIR, p["hook"] + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def call_hook(p, func):
    """Runs the plugin's hook function, if it has one: what a plugin needs
    outside its folder (Fluidd's nginx site). As root, like HydraKit."""
    try:
        module = load_hook(p)
        if module is not None and hasattr(module, func):
            getattr(module, func)(dict(p, web_port80=read_web_port80()), log)
    except Exception as e:
        log("  %s's %s hook failed: %s" % (p["title"], func, e))


def version_key(tag):
    """Sorts release tags by version (v1.2.0-beta.6 before v1.2.0), or None
    if the tag isn't a version."""
    m = VERSION_RE.match(tag or "")
    if not m:
        return None
    pre = [(0, int(x), "") if x.isdigit() else (1, 0, x)
           for x in (m.group(4) or "").split(".") if x]
    return tuple(int(x) for x in m.groups()[:3]) + (not pre, pre)


def find_release(p):
    """(tag, download URL) of the newest release on the plugin's channel
    that has its zip, or None. Installer plugins: the highest version, not
    the last one published, since a fix for an older line may come out after
    a pre-release of the next; and none below min_version."""
    lowest = version_key(p["min_version"])
    found = []
    req = urllib.request.Request(
        "https://api.github.com/repos/%s/releases?per_page=20" % p["github"],
        headers={"Accept": "application/vnd.github+json",
                 "User-Agent": "hydrakit"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        releases = json.loads(resp.read().decode())
    for rel in releases:
        if rel.get("draft") or (rel.get("prerelease")
                                and p["channel"] == "stable"):
            continue
        for asset in rel.get("assets", []):
            if asset.get("name") != p["asset"]:
                continue
            release = rel["tag_name"], asset["browser_download_url"]
            if not p["installer"]:
                return release
            key = version_key(rel["tag_name"])
            if key and (lowest is None or key >= lowest):
                found.append((key, release))
    return max(found)[1] if found else None


def remove_item(path):
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.lexists(path):
        os.remove(path)


def copy_item(src, dst):
    if os.path.isdir(src) and not os.path.islink(src):
        shutil.copytree(src, dst, symlinks=True)
    else:
        shutil.copy2(src, dst, follow_symlinks=False)


def give_tree_to_user(path):
    if ROOT:
        subprocess.call(["chown", "-R", "%d:%d" % (USER_PW.pw_uid,
                                                   USER_PW.pw_gid), path])


def extract_zip(zip_path, dest):
    real_dest = os.path.realpath(dest)
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            target = os.path.realpath(os.path.join(dest, info.filename))
            if target != real_dest and not target.startswith(
                    real_dest + os.sep):
                raise RuntimeError("unsafe path in the release: "
                                   + info.filename)
        zf.extractall(dest)


def stock_keep(p):
    return os.path.join(STOCK_KEEP, p["name"])


def apply_release(p, zip_path):
    """Puts a release zip in the plugin's folder. What was there before
    goes to the stock keep (keep_stock, once) or is replaced."""
    root = p["abspath"]
    new = root + ".hydrakit-new"
    remove_item(new)
    os.makedirs(new)
    try:
        extract_zip(zip_path, new)
        if not same_release(p, new):
            raise RuntimeError("the download is not a %s release"
                               % p["github"])
        log("  unpacking %s %s" % (
            p["title"], release_info(new).get("version", "?")))
        for name in p["persistent_files"]:
            src, dst = os.path.join(root, name), os.path.join(new, name)
            if os.path.lexists(src):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                remove_item(dst)
                copy_item(src, dst)
        give_tree_to_user(new)
    except Exception:
        remove_item(new)
        raise
    if os.path.lexists(root):
        keep = stock_keep(p)
        if p["keep_stock"] and not os.path.lexists(keep):
            make_dir(STOCK_KEEP)
            shutil.move(root, keep)
            log("  kept the %s that was there (%s) for when the plugin is "
                "removed" % (os.path.basename(root),
                             (release_info(keep) or {}).get("version", "?")))
        else:
            remove_item(root)
    os.rename(new, root)


def install_web_plugin(p):
    root = p["abspath"]
    if os.path.lexists(root):
        ours = same_release(p, root)
        # An installer plugin gets here with its folder in place only after
        # an install that failed part way: its installer runs again.
        if ours and not p["installer"] and (
                not p["keep_stock"] or os.path.lexists(stock_keep(p))):
            # Installed by hand, or by HydraKit before its notes were lost.
            log("  found %s %s in %s" % (
                p["title"], release_info(root).get("version", "?"), root))
            call_hook(p, "after_install")
            return True
        if not p["keep_stock"] and not (ours and p["installer"]):
            log("  %s exists but is not %s; move it out of the way"
                % (root, p["title"]))
            return False
    wait_clock()
    try:
        found = find_release(p)
    except (OSError, ValueError) as e:
        log("  could not read %s's releases: %s" % (p["github"], e))
        return False
    if found is None:
        log("  %s has no %s release with %s" % (p["github"], p["channel"],
                                                p["asset"]))
        return False
    tag, url = found
    make_dir(STAGING)
    if p["installer"]:
        return run_release_installer(p, tag, url)
    zip_path = os.path.join(STAGING, p["name"] + ".zip")
    log("  downloading %s %s" % (p["title"], tag))
    try:
        if not run_logged(["curl", "-fsSL", "--retry", "3", "-o", zip_path,
                           url], cwd=STAGING, as_user=True):
            log("  the download failed")
            return False
        apply_release(p, zip_path)
    except (OSError, RuntimeError, zipfile.BadZipFile) as e:
        log("  %s" % e)
        return False
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.remove(zip_path)
    call_hook(p, "after_install")
    return True


def run_release_installer(p, tag, url):
    """Runs the release's own install script for that version, as the
    printer's user. It downloads the program and checks its signature."""
    script = os.path.join(STAGING, p["name"] + "-install.sh")
    log("  running %s %s's own installer" % (p["title"], tag))
    try:
        if not run_logged(["curl", "-fsSL", "--retry", "3", "-o", script,
                           url], cwd=STAGING, as_user=True):
            log("  the download failed")
            return False
        if not run_logged(["bash", script, "--yes", "--version", tag],
                          cwd=STAGING, as_user=True):
            log("  the installer failed; see above")
            return False
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.remove(script)
    if not same_release(p, p["abspath"]):
        log("  the installer finished, but %s is not there" % p["abspath"])
        return False
    call_hook(p, "after_install")
    return True


def run_release_uninstaller(p):
    """The installed version's own script takes it out again. It can't run
    from the folder it deletes."""
    root = p["abspath"]
    if not os.path.lexists(root):
        return True
    src = os.path.join(root, p["asset"])
    if not same_release(p, root) or not os.path.isfile(src):
        log("  %s has no %s to remove it with" % (root, p["asset"]))
        return False
    make_dir(STAGING)
    script = os.path.join(STAGING, p["name"] + "-uninstall.sh")
    shutil.copyfile(src, script)
    give_to_user(script)
    call_hook(p, "before_remove")
    try:
        ok = run_logged(["bash", script, "--uninstall", "--yes"],
                        cwd=STAGING, as_user=True)
    finally:
        os.remove(script)
    if not ok or os.path.lexists(root):
        return False
    call_hook(p, "after_remove")
    return True


def remove_web_plugin(p):
    if p["installer"]:
        return run_release_uninstaller(p)
    root, keep = p["abspath"], stock_keep(p)
    remove_item(root + ".hydrakit-new")
    if p["keep_stock"] and not os.path.lexists(keep):
        # Without it the printer would be left with no web interface.
        log("  the %s that was there before is not in %s; leaving the "
            "current one in place" % (os.path.basename(root), STOCK_KEEP))
        return True
    call_hook(p, "before_remove")
    remove_item(root)
    if os.path.lexists(keep):
        shutil.move(keep, root)
        log("  put back the %s that was there before (%s)" % (
            os.path.basename(root),
            (release_info(root) or {}).get("version", "?")))
    return True


def head_commit(p):
    return user_output(["git", "rev-parse", "HEAD"], p["abspath"])


def run_installer_again(p, state):
    commit = head_commit(p)
    if not run_plugin_script(p, "install"):
        log("  WARNING: it failed, so %s may not work; see above"
            % p["title"])
        # Tried again at the next run, for a plugin that asks for reruns.
        if state["commits"].pop(p["name"], None):
            save_state(state)
        return
    if p["rerun_install"] and commit:
        state["commits"][p["name"]] = commit
        save_state(state)


def install_plugin(p, state):
    log("Installing %s" % p["title"])
    # Marked as failed until it has finished: a run cut short (power) leaves
    # a clone that is_installed would take for a finished install.
    state.setdefault("failed", {})[p["name"]] = {"at": int(time.time())}
    save_state(state)
    if not (install_web_plugin(p) if p["kind"] == "web"
            else install_git_plugin(p)):
        log("  %s was not installed; it will be tried again at the next "
            "run" % p["title"])
        return
    state.setdefault("failed", {}).pop(p["name"], None)
    state["installed"][p["name"]] = {"installed_at": int(time.time())}
    if p["rerun_install"]:
        state["commits"][p["name"]] = head_commit(p)
    save_state(state)
    log("  %s installed" % p["title"])


def remove_plugin(p, state):
    log("Removing %s" % p["title"])
    if p["kind"] == "web":
        if not remove_web_plugin(p):
            log("  %s was not removed; see above" % p["title"])
            return
    elif os.path.isdir(p["abspath"]):
        if not run_plugin_script(p, "uninstall"):
            log("  %s's uninstaller failed; leaving it in place" % p["title"])
            return
        shutil.rmtree(p["abspath"])
    state["installed"].pop(p["name"], None)
    state.setdefault("failed", {}).pop(p["name"], None)
    state["commits"].pop(p["name"], None)
    save_state(state)
    log("  %s removed" % p["title"])


def render_section(name, options):
    lines = ["[update_manager %s]" % name]
    for key, value in options:
        if "\n" in value.strip():
            lines.append("%s:" % key)
            lines += ["    " + v.strip() for v in value.strip().splitlines()]
        else:
            lines.append("%s: %s" % (key, value.strip()))
    return "\n".join(lines) + "\n"


GENERATED_HEADER = (
    "# Written by HydraKit on every run; don't edit. Moonraker's update\n"
    "# manager, with an entry for HydraKit and for each plugin it installed,\n"
    "# and HydraKit's own Moonraker component.\n\n")
SAFE_HEADER = (
    "# Written by HydraKit on every run; don't edit.\n"
    "# The update manager is OFF: HydraKit's Moonraker component did not\n"
    "# load, and without it Moonraker offers to update and recover Sovol's\n"
    "# Klipper, which would damage it. See logs/hydrakit.log.\n\n")


def self_entry():
    return render_section(SELF_NAME, [
        ("type", "git_repo"),
        ("channel", "stable"),
        ("primary_branch", "main"),
        ("path", "~/hydrakit"),
        ("origin", SELF_ORIGIN),
        # Restarting the service after an update adds newly listed plugins
        # to hydrakit_plugins.cfg.
        ("managed_services", SELF_NAME),
    ])


def write_update_entries(plugins, state, updates_off=(), safe=False):
    """Writes hydrakit.conf: the update manager, HydraKit's entry, the
    entries of installed plugins (leaving out those whose updates are off)
    and the [hydrakit] component. safe: no update manager at all, and the
    plugins' own entries commented out. Returns True if Moonraker needs a
    restart to see the change."""
    blocks, services = [], [SELF_NAME]
    own_changed = False
    for p in plugins:
        # An installer plugin updates itself. Moonraker 0.9.3 would install
        # the first file of its release, whichever printer that is for.
        if p["installer"] or not is_installed(p, state):
            continue
        own = own_update_file(p["name"])
        if own:
            # e.g. lanetag-klipper's installer adds its own entry;
            # updates: no comments it out there.
            own_changed = set_own_entry(
                own, p["name"],
                not safe and p["name"] not in updates_off) or own_changed
            continue
        if safe or p["name"] in updates_off:
            continue
        opts = dict(p["moonraker"])
        svcs = opts.get("managed_services", "")
        is_service = opts.get("is_system_service", "true").lower()
        if p["kind"] == "git" and (p["name"] in svcs.split() or (
                not svcs and is_service in ("true", "yes", "1"))):
            services.append(p["name"])
        blocks.append(render_section(p["name"], p["moonraker"]))
    if safe:
        head, body = SAFE_HEADER, []
    else:
        head, body = GENERATED_HEADER, []
        elsewhere = base_section_elsewhere()
        if elsewhere:
            log("%s has its own [update_manager] section; using that one"
                % os.path.basename(elsewhere))
        else:
            # Sovol's firmware updates look after the OS packages.
            body.append("[update_manager]\nenable_system_updates: False\n")
        if own_update_file(SELF_NAME) is None:
            body.append(self_entry())
        body += blocks
    body.append("[%s]\n" % COMPONENT_SECTION)
    text = head + "\n".join(body)
    changed = write_if_changed(GENERATED, text) or own_changed
    write_if_changed(GENERATED_SAVED, text)
    if os.path.exists(ASVC):
        current = read_text(ASVC)
        missing = [s for s in services if s not in current.split()]
        if missing:
            sep = "" if not current or current.endswith("\n") else "\n"
            write_text(ASVC, current + sep + "".join(s + "\n" for s in missing))
            changed = True
    return changed


def component_status():
    """What the running Moonraker's HydraKit component reports, or None
    when it isn't loaded (or Moonraker isn't up)."""
    try:
        return moonraker("GET", "/server/hydrakit/status")
    except (OSError, ValueError, KeyError):
        return None


def update_manager_running():
    try:
        return "update_manager" in moonraker("GET", "/server/info").get(
            "components", [])
    except (OSError, ValueError, KeyError):
        return False


def moonraker_started():
    """When the running Moonraker started (time.time() scale), or None."""
    pid = main_pid("moonraker")
    if pid is None:
        return None
    try:
        with open("/proc/%d/stat" % pid) as f:
            # The fields after the command name: starttime is field 22.
            start_ticks = int(f.read().rsplit(")", 1)[1].split()[19])
        with open("/proc/uptime") as f:
            uptime = float(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None
    return time.time() - (uptime - start_ticks / os.sysconf("SC_CLK_TCK"))


def component_outdated():
    """True if the component changed after Moonraker started: Moonraker
    updated HydraKit, and the component is a link, so Moonraker still runs
    the old one."""
    started = moonraker_started()
    if started is None:
        return False
    return os.path.getmtime(COMPONENT_SRC) > started + 2


def protection_id():
    """Changes when HydraKit's component or Moonraker's update manager
    does: a component that didn't load is tried again only then."""
    import hashlib
    digest = hashlib.sha256()
    for path in (COMPONENT_SRC,
                 os.path.join(COMPONENTS_DIR, "update_manager",
                              "update_manager.py"),
                 os.path.join(COMPONENTS_DIR, "update_manager", "common.py")):
        try:
            with open(path, "rb") as f:
                digest.update(f.read())
        except OSError:
            digest.update(b"missing")
    return digest.hexdigest()[:16]


def apply_moonraker(plugins, state, updates_off, restart, klipper_new=False):
    """Writes hydrakit.conf and restarts Moonraker if it has to, then makes
    sure the update manager never runs without the component that keeps
    Sovol's Klipper and Moonraker read-only: if the component isn't loaded,
    the update manager is turned off again."""
    # Tried again once HydraKit's component or Moonraker changes.
    safe = state.get("safe_mode") == protection_id()
    restart = write_update_entries(plugins, state, updates_off, safe) or restart
    if restart:
        restart_moonraker(klipper_new)
    if not wait_moonraker(180):
        log("WARNING: Moonraker doesn't answer; see logs/moonraker.log")
        return
    status = component_status()
    if status and status.get("protected"):
        if state.pop("safe_mode", None):
            save_state(state)
        return
    if safe:
        if update_manager_running():
            log("WARNING: the update manager is on without HydraKit's "
                "component: another config file turns it on. Don't use "
                "Update, Recover or Roll back for Klipper or Moonraker.")
        else:
            log("The update manager stays off: HydraKit's Moonraker "
                "component doesn't load. See logs/moonraker.log")
        return
    if status is None and not restart and not update_manager_running():
        # hydrakit.conf was already right, but Moonraker never loaded it.
        restart_moonraker(klipper_new)
        status = component_status()
        if status and status.get("protected"):
            return
    log("WARNING: HydraKit's Moonraker component didn't load (%s); turning "
        "the update manager off so that Sovol's Klipper can't be changed "
        "from it" % ("not loaded" if status is None else status))
    state["safe_mode"] = protection_id()
    save_state(state)
    if write_update_entries(plugins, state, updates_off, True):
        restart_moonraker(klipper_new)


def macros_missing():
    """True if Klipper runs without a macro the macros file defines. False
    when Klipper can't be asked."""
    with open(MACROS_SRC) as f:
        wanted = set(m.lower() for m in re.findall(
            r"^\[gcode_macro\s+(\S+)\]", f.read(), re.M))
    deadline = time.time() + 60
    while True:
        try:
            # While Klipper starts (a plugin's installer has just restarted
            # it) its list is short, which would look like missing macros.
            if moonraker("GET", "/server/info")["klippy_state"] != "ready":
                raise ValueError("Klipper is not ready")
            loaded = moonraker("GET", "/printer/objects/list")["objects"]
            break
        except (OSError, ValueError, KeyError):
            # Klipper not ready yet, or Moonraker restarting.
            if time.time() > deadline:
                return False
            time.sleep(5)
    have = set(o.split(None, 1)[1].lower() for o in loaded
               if o.startswith("gcode_macro "))
    missing = sorted(wanted - have)
    if missing:
        log("Klipper hasn't loaded HydraKit's macros yet: "
            + ", ".join(m.upper() for m in missing))
    return bool(missing)


def choices_changed(applied):
    """Were the choices saved again since a run read them? systemd doesn't
    start the service for a save that comes while it is running."""
    if applied is None:
        return False
    choices, updates_off, web_port80 = applied
    try:
        now = read_selection()
    except configparser.Error:
        return False
    return now is not None and (
        any(now.get(name, wanted) != wanted
            for name, wanted in choices.items())
        or read_updates_off() != updates_off
        or read_web_port80() != web_port80)


def sync_plugins(state, moonraker_restart):
    """Installs and removes plugins as chosen. Returns the choices it went
    by (None: they can't be read), and False if it stopped before changing
    anything because newer ones came in."""
    plugins = load_registry()
    try:
        selection = read_selection()
    except configparser.Error as e:
        log("Can't read %s, so no plugins were changed: %s"
            % (os.path.basename(SELECTION), e))
        return None, True
    installed = {p["name"]: is_installed(p, state) for p in plugins}
    plugins = [p for p in plugins
               if not p["retired"] or installed[p["name"]]
               or (selection or {}).get(p["name"])]
    choices = {}
    for p in plugins:
        wanted = None if selection is None else selection.get(p["name"])
        choices[p["name"]] = installed[p["name"]] if wanted is None else wanted
    for name in sorted(set(selection or {}) - set(choices)):
        log("%s: '%s' is not in the plugin list; ignored"
            % (os.path.basename(SELECTION), name))
    updates_off = read_updates_off()
    web_port80 = read_web_port80()
    write_selection(plugins, choices, updates_off, web_port80)
    applied = (choices, read_updates_off(), web_port80)

    todo = [p for p in plugins if choices[p["name"]] != installed[p["name"]]]
    # Sovol's config came back (a firmware update, Factory reset): the
    # installers of the plugins that stay run again, to put back whatever
    # of theirs went with it.
    again = [p for p in plugins if state.get("reinstall")
             and installed[p["name"]] and choices[p["name"]]]
    # Moonraker only pulls a plugin's new version. Some need their installer
    # after that (sovol-m1d-heater-limits: a new version of its patch).
    updated = [p for p in plugins if p["rerun_install"] and p not in again
               and installed[p["name"]] and choices[p["name"]]
               and head_commit(p) != state["commits"].get(p["name"])]
    klipper_new = False
    if todo or again or updated:
        wait_moonraker(300)
        wait_until_idle()
        # That may have been a whole print
        if choices_changed(applied):
            return applied, False
        klipper_before = main_pid("klipper")
        for p in again:
            log("Running %s's installer again (Sovol's config files came "
                "back)" % p["title"])
            run_installer_again(p, state)
        for p in updated:
            log("Running %s's installer again (new version, or it "
                "failed last time)" % p["title"])
            run_installer_again(p, state)
        for p in todo:
            if choices[p["name"]]:
                install_plugin(p, state)
            else:
                remove_plugin(p, state)
        # An installer may have appended below the saved calibration.
        for path, ours in SOVOL_FILES:
            repair_file(path, ours, None)
        klipper_new = main_pid("klipper") != klipper_before
    else:
        log("Plugins match %s" % os.path.basename(SELECTION))
    # What a plugin needs outside its folder is checked at every run: a
    # firmware update or Factory reset may have taken it.
    for p in plugins:
        if p["hook"] and is_installed(p, state):
            call_hook(p, "at_run")
    if state.pop("reinstall", None):
        save_state(state)

    if not moonraker_restart and component_outdated():
        log("Moonraker runs the previous HydraKit component")
        moonraker_restart = True
    apply_moonraker(plugins, state, updates_off, moonraker_restart,
                    klipper_new)
    return applied, True


# ----------------------------------------------------------------- commands

def first_backup():
    """Sovol's two files as they were before HydraKit's first change."""
    if os.path.isdir(BACKUP_DIR):
        return
    make_dir(WORK_DIR)
    make_dir(BACKUP_DIR)
    for path, _ours in SOVOL_FILES:
        if os.path.isfile(path):
            dst = os.path.join(BACKUP_DIR, os.path.basename(path))
            shutil.copy2(path, dst)
            give_to_user(dst)


def cmd_run(_args):
    require_root("run")
    make_dir(WORK_DIR)
    with locked(RUN_LOCK):
        open_log()
        log("HydraKit run started")
        state = load_state()
        klipper = moon = False
        try:
            first_backup()
            ensure_system()
            klipper, moon, replaced = repair_files(state)
            if replaced and state["installed"]:
                state["reinstall"] = True
            save_state(state)
        except Exception:
            log("repair failed:\n%s" % traceback.format_exc())
        # Again while the choices change under it; the limit only keeps a
        # mistake from restarting Moonraker forever.
        for _ in range(20):
            applied, done = None, True
            try:
                applied, done = sync_plugins(state, moon)
            except Exception:
                log("sync_plugins failed:\n%s" % traceback.format_exc())
            if done:
                moon = False
                try:
                    if klipper or macros_missing():
                        restart_service("klipper")
                    klipper = False
                    remember_includes(state)
                    save_state(state)
                except Exception:
                    log("finishing failed:\n%s" % traceback.format_exc())
            if not choices_changed(applied):
                break
            log("%s was saved during this run; applying the new choices"
                % os.path.basename(SELECTION))
        log("HydraKit run finished")


def cmd_repair(args):
    """Quick and offline. Starts a full run when it changed something,
    unless dpkg called (Sovol's updater restarts Klipper and Moonraker
    itself right after; the full run follows two minutes later)."""
    global _quiet
    _quiet = args.dpkg
    make_dir(WORK_DIR)
    open_log()
    state = load_state()
    try:
        klipper, moon, replaced = repair_files(state)
    except Exception:
        log("repair failed:\n%s" % traceback.format_exc())
        return
    if replaced:
        log("Sovol's config files came back%s; HydraKit's lines are in again"
            % (" (package install)" if args.dpkg else ""))
        if state["installed"]:
            state["reinstall"] = True
    remember_includes(state)
    save_state(state)
    if not ROOT:
        return
    try:
        ensure_system()
    except Exception:
        log("ensure_system failed:\n%s" % traceback.format_exc())
    if not (klipper or moon):
        return
    if args.dpkg:
        subprocess.call(
            ["systemd-run", "--no-block", "--collect", "--quiet",
             "--on-active=%d" % AFTER_UPDATE_DELAY,
             "--unit=hydrakit-after-update-%d" % int(time.time()),
             "systemctl", "start", "--no-block", "hydrakit.service"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        systemctl("start", "--no-block", "hydrakit.service")


def cmd_list(_args):
    plugins = load_registry()
    state = load_state()
    try:
        selection = read_selection() or {}
    except configparser.Error:
        selection = {}
    print("%-22s %-10s %-7s %s" % ("PLUGIN", "INSTALLED", "CHOSEN", "SOURCE"))
    for p in plugins:
        chosen = selection.get(p["name"])
        print("%-22s %-10s %-7s %s" % (
            p["name"], "yes" if is_installed(p, state) else "no",
            "-" if chosen is None else ("yes" if chosen else "no"),
            plugin_url(p)))


def cmd_make_stick(args):
    """A USB stick that puts HydraKit back without SSH: Sovol's firmware
    runs a stick's autorun.sh as root when the stick goes in."""
    dst = args.dir
    if not os.path.isdir(dst):
        sys.exit("%s is not a folder (the mounted USB stick)" % dst)
    sub = os.path.join(dst, "hydrakit")
    os.makedirs(sub, exist_ok=True)
    shutil.copyfile(os.path.join(REPO_DIR, "recovery", "autorun.sh"),
                    os.path.join(dst, "autorun.sh"))
    bundle = os.path.join(sub, "hydrakit.bundle")
    with contextlib.suppress(FileNotFoundError):
        os.remove(bundle)
    if subprocess.call(["git", "-C", REPO_DIR, "bundle", "create", "-q",
                        bundle, "--all"]) != 0:
        sys.exit("could not pack HydraKit onto the stick")
    for src in (SELECTION, SELECTION_SAVED):
        if os.path.isfile(src):
            shutil.copyfile(src, os.path.join(sub, "hydrakit_plugins.cfg"))
            break
    print("Recovery stick ready in %s: autorun.sh, hydrakit/hydrakit.bundle"
          "%s.\nPut it in the printer's USB port while the printer is on "
          "and idle; the result is written to hydrakit-recovery.log on the "
          "stick." % (dst, ", hydrakit/hydrakit_plugins.cfg"
                      if os.path.isfile(os.path.join(
                          sub, "hydrakit_plugins.cfg")) else ""))


def cmd_uninstall(args):
    """Takes HydraKit out again: Sovol's two files end as they were."""
    require_root("uninstall")
    make_dir(WORK_DIR)
    with locked(RUN_LOCK):
        open_log()
        log("Removing HydraKit")
        wait_until_idle()
        state = load_state()
        if args.plugins:
            for p in load_registry():
                if is_installed(p, state):
                    remove_plugin(p, state)
        for p in load_registry():
            if p["hook"] and is_installed(p, state):
                call_hook(p, "at_uninstall")
        # The services first: the path units would put our lines back.
        remove_system()
        for path, ours in SOVOL_FILES:
            if not os.path.isfile(path):
                continue
            with locked(EDIT_LOCK):
                text = read_text(path)
                new = remove_line(text, ours)
                if new != text:
                    write_text(path, new)
                    log("Took %s out of %s" % (ours, os.path.basename(path)))
        for path in (GENERATED, INCLUDES, MACROS_LINK, SELECTION,
                     COMPONENT_LINK):
            with contextlib.suppress(FileNotFoundError):
                os.remove(path)
        exclude_component(False)
        if os.path.exists(ASVC):
            current = read_text(ASVC)
            lines = [l for l in current.splitlines(True)
                     if l.strip() != SELF_NAME]
            if "".join(lines) != current:
                write_text(ASVC, "".join(lines))
        restart_service("moonraker")
        restart_service("klipper")
        log("HydraKit removed. %s and %s can be deleted."
            % (SELF_DIR, WORK_DIR))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("run", help="repair, then install or remove plugins")
    repair = sub.add_parser("repair", help="put HydraKit's lines back in "
                            "printer.cfg and moonraker.conf")
    repair.add_argument("--dpkg", action="store_true",
                        help="called by dpkg after a package install")
    sub.add_parser("list", help="show the plugins")
    stick = sub.add_parser("make-stick", help="make a recovery USB stick")
    stick.add_argument("dir", help="where the USB stick is mounted")
    uninstall = sub.add_parser("uninstall", help="remove HydraKit")
    uninstall.add_argument("--plugins", action="store_true",
                           help="remove the plugins it installed first")
    args = parser.parse_args()
    commands = {"run": cmd_run, "repair": cmd_repair, "list": cmd_list,
                "make-stick": cmd_make_stick, "uninstall": cmd_uninstall}
    if args.command not in commands:
        parser.print_help()
        sys.exit(2)
    commands[args.command](args)


if __name__ == "__main__":
    main()
