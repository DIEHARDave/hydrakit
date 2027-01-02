# HydraKit's Moonraker component, loaded by the [hydrakit] section that
# HydraKit writes to ~/printer_data/config/hydrakit.conf.
#
# 1. Sovol's Klipper and Moonraker. Moonraker's update manager always lists
#    Klipper and Moonraker and offers to update, recover and roll them
#    back. On the M1D those are Sovol's own builds (Klipper from a private
#    repo, with files changed by every firmware update): an update can't
#    work, and a recovery would throw Sovol's changes away. This component
#    makes both entries read-only: they show the installed version, never
#    contact a server, and refuse update, recovery and rollback. The OS
#    packages ("System") are taken off the list as well: Sovol's firmware
#    updates look after them.
#    This is the first thing the component does. HydraKit turns the update
#    manager on only while this component loads (hydrakit.py checks after
#    every Moonraker restart).
#
# 2. Plugin macros. ENABLE_PLUGIN, DISABLE_PLUGIN and LIST_PLUGINS (in
#    klipper/hydrakit-macros.cfg) call the remote methods registered here,
#    which set the plugin to yes or no in hydrakit_plugins.cfg. Saving that
#    file starts hydrakit.service, which installs or removes it. PLUGINS
#    opens a Mainsail/Fluidd window to do the same from buttons and to turn
#    each plugin's updates on or off ([updates] in hydrakit_plugins.cfg).
#    The same list and switch are endpoints for screens:
#    GET /server/hydrakit/list and POST /server/hydrakit/set.
#
# 3. Update all. Takes over Moonraker's full update, so Mainsail's and
#    Fluidd's "Update all components" button installs every plugin update
#    and skips repos it can't update (local changes, invalid) instead of
#    stopping there. UPDATE_ALL [CHECK=1] does the same from the console.
#
# Installed by HydraKit as a symlink in Moonraker's components folder.
# Adapted from the DeltaKit Updater's component.
#
# This file may be distributed under the terms of the GNU GPLv3 license.

from __future__ import annotations
import asyncio
import configparser
import json
import logging
import pathlib
import re

from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple
if TYPE_CHECKING:
    from ..confighelper import ConfigHelper

SELECTION = pathlib.Path("~/printer_data/config/hydrakit_plugins.cfg").expanduser()
STATE = pathlib.Path("~/printer_data/hydrakit/state.json").expanduser()
LOG = "logs/hydrakit.log"
# This file is a symlink into HydraKit's repo; the registry is there.
REGISTRY = (pathlib.Path(__file__).resolve().parent.parent
            / "plugins.moonraker.conf")
# The screen endpoints never list or switch these: turning them off from
# the screen would take the screen away.
SCREEN_PROTECTED = ("helixscreen",)
# Listed, but the screen can't turn itself off.
SCREEN_SELF = ("helix-plugin-manager",)
CHOICE_RE = re.compile(r"^([A-Za-z0-9_-]+)\s*[:=]\s*(\S+)")
# In [updates]: a plugin with its own installer isn't in the update manager.
OWN_UPDATES_RE = re.compile(r"^#\s*([A-Za-z0-9_-]+): updates itself\s*$")
ON_WORDS = ("yes", "true", "on", "1")

# Sovol's own software: updated by Sovol's firmware updates only.
SOVOL_APPS = ("klipper", "moonraker")
SOVOL_NOTE = "Part of Sovol's firmware: updated by Sovol's firmware updates"
# Written by the sovol-m1d-moonraker plugin while mainline Moonraker is in.
MAINLINE_MARK = pathlib.Path("~/moonraker-env/.sovol-m1d-moonraker").expanduser()
MAINLINE_NOTE = ("Mainline Moonraker: updated by the plugin that installed it, "
                 "sovol-m1d-moonraker")
# Update all never touches these. HydraKit itself goes last: its service
# run can restart Moonraker when the update manager entries change.
SKIP_ALL = ("system",) + SOVOL_APPS
LAST = ("hydrakit",)
# (key, value, reason): a repo Moonraker can't update, so Update all skips it.
UPDATE_PROBLEMS = (
    ("is_valid", False, "not a valid install"),
    ("is_dirty", True, "repo has local changes"),
    ("corrupt", True, "repo is corrupt"),
    ("detached", True, "repo is on a detached HEAD"),
    ("channel_invalid", True, "configured channel is invalid"),
)
DOWNLOAD_RE = re.compile(r"^Downloading .*\[\d+%\]$")


def has_update(info: Dict[str, Any]) -> bool:
    if info.get("configured_type") == "git_repo":
        behind = info.get("commits_behind_count")
        if behind is None:
            behind = len(info.get("commits_behind") or [])
        return behind > 0
    remote = info.get("remote_version")
    if not remote or remote == "?":
        return False
    return info.get("version") != remote


def update_problem(info: Dict[str, Any]) -> Optional[str]:
    for key, bad, reason in UPDATE_PROBLEMS:
        if key in info and info[key] == bad:
            return reason
    return None



# Rough advance widths (1/2048 em) of Roboto uppercase, the button font
# in Mainsail and Fluidd, plus Vuetify's button letter-spacing. Only
# used to pad the PLUGINS window's name buttons to about equal width.
_GLYPH_W = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ",
                    (1336, 1275, 1333, 1343, 1164, 1132, 1395, 1460, 557,
                     1130, 1284, 1102, 1788, 1460, 1408, 1292, 1408, 1260,
                     1218, 1222, 1328, 1302, 1814, 1284, 1229, 1227)))
_GLYPH_W.update({"_": 902, "-": 553, " ": 507, " ": 507})
_LETTER_SPACING = 183
_NBSP_W = 507 + _LETTER_SPACING


def _label_width(text: str) -> int:
    return sum(_GLYPH_W.get(c, 1150) + _LETTER_SPACING for c in text.upper())


def _pad_label(text: str, target: int) -> str:
    # Non-breaking spaces on both sides keep the name centered. Zero-width
    # spaces at the ends stop the UI's trim() from removing the padding.
    # Round down and drop one: the table overestimates, and a button even
    # a few px wider than the widest name wraps its row on a phone.
    n = max(0, (target - _label_width(text)) // _NBSP_W - 1)
    left = " " * (n // 2)
    right = " " * (n - n // 2)
    return f"​{left}{text}{right}​"




def sovol_note(name: str) -> str:
    if name == "moonraker" and MAINLINE_MARK.exists():
        return MAINLINE_NOTE
    return SOVOL_NOTE


def selection() -> pathlib.Path:
    return SELECTION


class SovolFirmwareApp:
    """Mixed into the update manager's Klipper and Moonraker entries: they
    show what is installed and can't be changed from here."""

    def _sovol_refuse(self, what: str) -> Any:
        raise self.server.error(  # type: ignore
            f"{self.name} can't be {what} here. "  # type: ignore
            f"{sovol_note(self.name)}.", 400)  # type: ignore

    async def refresh(self) -> None:
        # The installed version only: no fetch, so nothing is contacted
        # (Sovol's Klipper repo is on a server only Sovol can reach).
        try:
            repo = getattr(self, "repo", None)
            if repo is not None:
                await repo.refresh_repo_state(need_fetch=False)
        except Exception as e:
            logging.info(f"hydrakit: reading {self.name}'s version: {e}")  # type: ignore
        try:
            self._is_valid = True
            self._save_state()  # type: ignore
        except Exception:
            pass

    async def update(self, *args: Any, **kwargs: Any) -> bool:
        return False

    async def recover(self, *args: Any, **kwargs: Any) -> None:
        self._sovol_refuse("recovered")

    async def rollback(self, *args: Any, **kwargs: Any) -> bool:
        self._sovol_refuse("rolled back")
        return False

    async def reinstall(self, *args: Any, **kwargs: Any) -> None:
        self._sovol_refuse("reinstalled")

    def get_update_status(self) -> Dict[str, Any]:
        status: Dict[str, Any] = super().get_update_status()  # type: ignore
        if not status:
            return status
        status.update({
            "remote_version": status.get("version", "?"),
            "remote_hash": status.get("current_hash", "?"),
            "commits_behind": [],
            "commits_behind_count": 0,
            "is_valid": True,
            "is_dirty": False,
            "detached": False,
            "corrupt": False,
            "pristine": True,
            "channel_invalid": False,
            "git_messages": [],
            "warnings": [],
            "anomalies": [sovol_note(self.name)],  # type: ignore
            "rollback_version": status.get("version", "?"),
        })
        return status


def protect_sovol_apps(umgr: Any) -> List[str]:
    """Makes the Klipper and Moonraker entries read-only and drops the OS
    packages. Returns the names it could not protect."""
    failed: List[str] = []

    def protect(name: str, updater: Any) -> None:
        cls = type(updater)
        if not issubclass(cls, SovolFirmwareApp):
            updater.__class__ = type(
                "Sovol" + cls.__name__, (SovolFirmwareApp, cls), {})

    for name in SOVOL_APPS:
        try:
            protect(name, umgr.updaters[name])
        except Exception:
            logging.exception(f"hydrakit: protecting {name}")
            failed.append(name)
    # Moonraker swaps the Klipper entry when Klippy reports another path.
    swap = getattr(umgr, "_update_klipper_repo", None)
    if swap is not None:
        async def swap_protected(updater: Any, notify: bool) -> None:
            protect("klipper", updater)
            await swap(updater, notify)
        umgr._update_klipper_repo = swap_protected
    # No OS package updates from here.
    system = umgr.updaters.pop("system", None)
    if system is not None:
        logging.info("hydrakit: OS package updates are off (Sovol's "
                     "firmware updates look after them)")
    return failed


class HydraKit:
    def __init__(self, config: ConfigHelper) -> None:
        self.server = config.get_server()
        self._pending: Dict[Tuple[str, str], bool] = {}
        self._console_run = False
        self.full_hooked = False
        self.protected = False
        # Optional components load in no fixed order; update_manager must
        # have built its updaters and endpoints before they can be changed.
        # Nothing has used them yet: requests are served after every
        # component has loaded.
        self.umgr = self.server.load_component(config, "update_manager", None)
        if self.umgr is not None:
            failed = protect_sovol_apps(self.umgr)
            if failed:
                # Never leave them updatable: take them off the list.
                for name in failed:
                    self.umgr.updaters.pop(name, None)
                self.server.add_warning(
                    "[hydrakit]: could not make these read-only, so they "
                    "are not listed: " + ", ".join(failed))
            self.protected = True
            logging.info("hydrakit: Klipper and Moonraker are read-only in "
                         "the update manager")
        for method, func in (
                ("plugin_set", self._remote_set),
                ("plugin_list", self._remote_list),
                ("plugin_menu", self._remote_menu),
                ("plugin_menu_toggle", self._remote_menu_toggle),
                ("plugin_menu_updates", self._remote_menu_updates),
                ("plugin_menu_save", self._remote_menu_save),
                ("plugin_menu_close", self._remote_menu_close),
                ("web", self._remote_web),
                ("update_all", self._remote_update_all)):
            self.server.register_remote_method("hydrakit_" + method, func)
        self._register_endpoint("/server/hydrakit/list", "GET", self._ep_list)
        self._register_endpoint("/server/hydrakit/set", "POST", self._ep_set)
        self._register_endpoint("/server/hydrakit/status", "GET",
                                self._ep_status)
        self.server.register_event_handler(
            "update_manager:update_response", self._on_update_response)
        if self.umgr is not None:
            self.full_hooked = self._hook_full_update()

    async def _ep_status(self, web_request: Any) -> Dict[str, Any]:
        """For hydrakit.py: is the update manager on, and are Sovol's
        Klipper and Moonraker read-only in it."""
        updaters = getattr(self.umgr, "updaters", {})
        return {
            "update_manager": self.umgr is not None,
            "protected": self.protected and all(
                isinstance(updaters[n], SovolFirmwareApp)
                for n in SOVOL_APPS if n in updaters),
            "system_updates": "system" in updaters,
            "update_all": self.full_hooked,
        }

    # -------------------------------------------------------- update all

    def _hook_full_update(self) -> bool:
        """Route Moonraker's full update (Mainsail's and Fluidd's "Update
        all" button) to _full_update, which installs the plugin updates only."""
        umgr = self.umgr
        needed = (hasattr(umgr, "cmd_request_lock")
                  and hasattr(umgr, "kconn")
                  and hasattr(umgr.cmd_helper, "set_full_complete"))
        if not needed:
            logging.info("hydrakit: this Moonraker's update manager is "
                         "not supported, Update all stays as it is")
            return False
        # /machine/update/upgrade and /client without a name look the
        # method up on the instance at call time.
        umgr._handle_full_update_request = self._full_update
        # /machine/update/full keeps the method it was registered with, in
        # its (frozen) APIDefinition, shared by HTTP and JSON-RPC.
        api = None
        try:
            from ..common import APIDefinition
            api = APIDefinition.get_cache().get("/machine/update/full")
        except (ImportError, AttributeError):
            app = getattr(self.server, "moonraker_app", None)
            api = getattr(app, "api_cache", {}).get("/machine/update/full")
        if api is None:
            logging.info("hydrakit: /machine/update/full not found")
        else:
            object.__setattr__(api, "callback", self._full_update)
        logging.info("hydrakit: Update all installs plugin updates only")
        return True

    def _update_plan(self) -> Tuple[List[str], List[Tuple[str, str]]]:
        """The updaters with an update, in install order, and the ones left
        out with the reason."""
        todo: List[str] = []
        skipped: List[Tuple[str, str]] = []
        for name, updater in list(self.umgr.updaters.items()):
            if name in SKIP_ALL:
                continue
            try:
                info = updater.get_update_status()
            except Exception:
                continue
            if not info.get("configured_type") or not has_update(info):
                continue
            reason = update_problem(info)
            if reason:
                skipped.append((name, reason))
            else:
                todo.append(name)
        todo.sort(key=lambda n: LAST.index(n) if n in LAST else -1)
        return todo, skipped

    async def _full_update(self, web_request: Any) -> str:
        umgr = self.umgr
        ch = umgr.cmd_helper
        if umgr.kconn.is_printing():
            raise self.server.error("Update Refused: Klippy is printing", 503)
        if ch.is_update_busy():
            raise self.server.error("An update is already running", 503)
        async with umgr.cmd_request_lock:
            try:
                ch.set_update_info("full", id(web_request), True)
            except TypeError:
                # Moonraker 0.9 (the M1D's): "full" marks the full update
                ch.set_update_info("full", id(web_request))
            ch.notify_update_response(
                "Preparing full software update (Sovol's firmware, Klipper "
                "and Moonraker are left to Sovol's firmware updates)...")
            done: List[str] = []
            failed: List[str] = []
            try:
                todo, skipped = self._update_plan()
                for name, reason in skipped:
                    ch.notify_update_response(f"Skipping {name}: {reason}")
                for name in todo:
                    if umgr.kconn.is_printing():
                        ch.notify_update_response(
                            f"A print started, stopping before {name}")
                        break
                    try:
                        await self._update_one(name)
                    except Exception as e:
                        logging.exception(f"hydrakit: updating {name}")
                        ch.notify_update_response(
                            f"Error updating {name}: {e}")
                        failed.append(name)
                    else:
                        done.append(name)
                summary = "Full Update Complete"
                if not todo:
                    summary += ", everything was up to date"
                else:
                    summary += f", updated {len(done)}"
                    if done:
                        summary += ": " + ", ".join(done)
                if failed:
                    summary += ". Failed: " + ", ".join(failed)
                ch.set_full_complete(True)
                ch.notify_update_response(summary, is_complete=True)
            except Exception as e:
                ch.set_full_complete(True)
                ch.notify_update_response(
                    f"Full update stopped: {e}", is_complete=True)
                raise
            finally:
                ch.clear_update_info()
        return "ok"

    async def _update_one(self, name: str) -> None:
        """One updater, as Moonraker's own full update does it."""
        umgr = self.umgr
        ch = umgr.cmd_helper
        updater = umgr.updaters[name]
        if name == "klipper":
            umgr.klippy_identified_evt = asyncio.Event()
            try:
                check_restart = await updater.update()
                if ch.needs_service_restart(name):
                    await updater.restart_service()
                    check_restart = True
                if check_restart:
                    ch.notify_update_response(
                        "Waiting for Klippy to reconnect (this may take up "
                        "to 2 minutes)...")
                    try:
                        await asyncio.wait_for(
                            umgr.klippy_identified_evt.wait(), 120.)
                    except asyncio.TimeoutError:
                        ch.notify_update_response(
                            "Klippy reconnect timed out...")
                    else:
                        ch.notify_update_response("Klippy Reconnected")
            finally:
                umgr.klippy_identified_evt = None
        elif name == "moonraker":
            await updater.update()
            if ch.needs_service_restart(name):
                await updater.restart_service()
        else:
            await updater.update()

    async def _refresh_all(self) -> None:
        """Refresh every updater except the OS packages (not listed, and not
        installed here anyway)."""
        umgr = self.umgr
        async with umgr.cmd_request_lock:
            for name, updater in list(umgr.updaters.items()):
                if name in SKIP_ALL:
                    continue
                try:
                    await updater.refresh()
                except Exception as e:
                    logging.info(f"hydrakit: refresh {name}: {e}")
        umgr.cmd_helper.notify_update_refreshed()

    def _after_update(self, app: str) -> None:
        """Starts hydrakit.service when a plugin was updated that needs its
        installer run again (hydrakit_rerun_install). hydrakit.py compares
        the commits, so one start too many does nothing."""
        try:
            parser = configparser.ConfigParser(interpolation=None)
            parser.read_string(REGISTRY.read_text())
            installed = self._installed()
            for section in parser.sections():
                name = section.split(None, 1)[-1]
                if (parser.get(section, "hydrakit_rerun_install",
                               fallback="").strip().lower() in ON_WORDS
                        and installed.get(name.lower())
                        and app in (name, "full")):
                    # Saving the file starts it (hydrakit.path).
                    text = selection().read_text()
                    selection().write_text(text)
                    logging.info(f"hydrakit: {name} was updated, its "
                                 "installer runs again")
                    return
        except Exception as e:
            logging.info(f"hydrakit: after the update of {app}: {e}")

    def _on_update_response(self, notification: Dict[str, Any]) -> None:
        if notification.get("complete"):
            self._after_update(str(notification.get("application", "")))
        # UPDATE_ALL from the console: show the progress there too.
        if not self._console_run:
            return
        msg = str(notification.get("message", "")).strip()
        if not msg or DOWNLOAD_RE.match(msg):
            return
        for line in msg.splitlines()[:5]:
            self._respond(f"UPDATE_ALL: {line}")

    def _remote_update_all(self, check: int = 0) -> None:
        if self.umgr is None or not self.full_hooked:
            self._respond("UPDATE_ALL: this Moonraker is not supported, use "
                          "Update all in Mainsail or Fluidd")
            return
        if self._console_run or self.umgr.cmd_helper.is_update_busy():
            self._respond("UPDATE_ALL: an update is already running")
            return
        self._console_run = True
        self.server.get_event_loop().register_callback(
            self._console_update_all, bool(int(check)))

    async def _console_update_all(self, check: bool) -> None:
        try:
            if self.umgr.kconn.is_printing():
                self._respond("UPDATE_ALL: refused, the printer is printing")
                return
            self._respond("UPDATE_ALL: checking for updates...")
            await self._refresh_all()
            todo, skipped = self._update_plan()
            if check or not todo:
                # Otherwise _full_update reports them.
                for name, reason in skipped:
                    self._respond(f"UPDATE_ALL: skipping {name}: {reason}")
            if not todo:
                self._respond("UPDATE_ALL: every plugin is up to date")
                return
            status = {n: self.umgr.updaters[n].get_update_status()
                      for n in todo}
            self._respond(f"UPDATE_ALL: {len(todo)} update(s): " + ", ".join(
                f"{n} {status[n].get('version')} -> "
                f"{status[n].get('remote_version')}" for n in todo))
            if check:
                self._respond("UPDATE_ALL: check only, run UPDATE_ALL to "
                              "install them")
                return
            if "moonraker" in todo:
                self._respond("UPDATE_ALL: Moonraker goes last and restarts "
                              "itself; the update is done when it is back")
            await self._full_update(object())
        except Exception as e:
            logging.exception("hydrakit: UPDATE_ALL")
            self._respond(f"UPDATE_ALL: stopped: {e}")
        finally:
            self._console_run = False


    # ------------------------------------------------------------ macros

    def _respond(self, msg: str) -> None:
        # Shows in the Mainsail and Fluidd console without Klipper's
        # [respond] section.
        self.server.send_event("server:gcode_response", f"// {msg}")

    def _read_choices(self) -> Tuple[List[str], Dict[str, int]]:
        """The file's lines, and the line index of each plugin's choice."""
        lines = selection().read_text().splitlines() if selection().exists() else []
        found: Dict[str, int] = {}
        in_plugins = False
        for i, line in enumerate(lines):
            if line.startswith("["):
                in_plugins = line.strip() == "[plugins]"
                continue
            m = CHOICE_RE.match(line)
            if in_plugins and m:
                found[m.group(1).lower()] = i
        return lines, found

    def _set_choice(self, name: str, enabled: bool) -> Tuple[bool, str]:
        """Sets the plugin to yes or no in hydrakit_plugins.cfg. Returns
        (changed, message); raises ValueError when it can't."""
        lines, found = self._read_choices()
        if not lines:
            raise ValueError("HydraKit is still setting up; try again "
                             "in a minute")
        if name not in found:
            raise ValueError(f"No plugin named '{name}'. LIST_PLUGINS shows "
                             "the plugins.")
        i = found[name]
        current = CHOICE_RE.match(lines[i]).group(2).lower()
        wanted = "yes" if enabled else "no"
        if (current in ON_WORDS) == enabled:
            return False, f"{name} is already set to {wanted}"
        lines[i] = f"{name}: {wanted}"
        # Saving the file starts hydrakit.service (hydrakit.path).
        selection().write_text("\n".join(lines) + "\n")
        action = "Installing" if enabled else "Removing"
        return True, (f"{action} {name}. It happens after any running "
                      "print finishes; progress is in "
                      f"{LOG}")

    def _remote_set(self, name: str = "", enabled: bool = True) -> None:
        try:
            _, msg = self._set_choice(str(name).strip().lower(), enabled)
        except ValueError as e:
            msg = str(e)
        self._respond(msg)

    # ------------------------------------------------- screen endpoints

    # ------------------------------------------------- screen endpoints

    def _register_endpoint(self, path: str, method: str, cb: Any) -> None:
        try:
            # Moonraker 0.9 and newer (the M1D's)
            from ..common import RequestType
            self.server.register_endpoint(path, RequestType[method], cb)
        except ImportError:
            # older Moonraker
            self.server.register_endpoint(path, [method], cb)

    def _installed(self) -> Dict[str, bool]:
        """Which plugins are installed: HydraKit's state file, or the
        plugin's folder for one installed by hand. Approximate, the same
        signals hydrakit.py's is_installed reads."""
        state = {}
        try:
            state = json.loads(STATE.read_text()).get("installed", {})
        except (OSError, ValueError):
            pass
        paths: Dict[str, Tuple[str, pathlib.Path]] = {}
        state_only = set()
        try:
            parser = configparser.ConfigParser(interpolation=None)
            parser.read_string(REGISTRY.read_text())
            for section in parser.sections():
                m = re.match(r"update_manager\s+(\S+)$", section)
                path = parser.get(section, "path", fallback="")
                if m and parser.get(section, "hydrakit_keep_stock",
                                    fallback="").strip().lower() == "yes":
                    # Sovol's own copy is in that folder on every printer
                    state_only.add(m.group(1).lower())
                if m and path:
                    paths[m.group(1).lower()] = (
                        parser.get(section, "type", fallback=""),
                        pathlib.Path(path).expanduser())
        except Exception as e:
            logging.info(f"hydrakit: reading the registry: {e}")
        result: Dict[str, bool] = {}
        for name, (kind, path) in paths.items():
            marker = ".git" if kind == "git_repo" else "release_info.json"
            result[name] = name in state or (
                name not in state_only and path.joinpath(marker).exists())
        for name in state:
            result[name.lower()] = True
        return result

    def _descriptions(self) -> Dict[str, str]:
        """name: description, from the "# Title: description" line two
        lines above each choice in hydrakit_plugins.cfg."""
        lines = selection().read_text().splitlines() if selection().exists() else []
        found: Dict[str, str] = {}
        in_plugins = False
        for i, line in enumerate(lines):
            if line.startswith("["):
                in_plugins = line.strip() == "[plugins]"
                continue
            m = CHOICE_RE.match(line)
            if in_plugins and m and i >= 2 and lines[i - 2].startswith("# "):
                parts = lines[i - 2][2:].split(": ", 1)
                found[m.group(1).lower()] = parts[1].strip() if len(parts) > 1 else ""
        return found

    async def _ep_list(self, web_request: Any) -> Dict[str, Any]:
        rows = self._menu_rows()
        installed = self._installed()
        descriptions = self._descriptions()
        plugins = []
        for row in rows:
            name = row["name"]
            if name in SCREEN_PROTECTED:
                continue
            plugins.append({
                "name": name,
                "title": row["title"],
                "description": descriptions.get(name, ""),
                "enabled": row["on"],
                "installed": installed.get(name, False),
                "updates": row["updates"],
                "own_updates": row["own_updates"],
            })
        return {"plugins": plugins, "ready": bool(rows)}

    async def _ep_set(self, web_request: Any) -> Dict[str, Any]:
        name = web_request.get_str("name").strip().lower()
        enabled = web_request.get_boolean("enabled")
        if name in SCREEN_PROTECTED:
            raise self.server.error(
                f"{name} can't be switched from the screen: use Mainsail or "
                "Fluidd", 403)
        if name in SCREEN_SELF and not enabled:
            raise self.server.error(
                f"{name} is the screen's plugin manager: turn it off with "
                "PLUGINS in Mainsail or Fluidd", 403)
        try:
            changed, msg = self._set_choice(name, enabled)
        except ValueError as e:
            raise self.server.error(str(e), 400)
        self._respond(msg)
        return {"name": name, "enabled": enabled, "changed": changed,
                "message": msg}

    # ------------------------------------------------------- PLUGINS menu
    #
    # A Mainsail/Fluidd dialog like Z-Mod's PLUGINS: one row per plugin,
    # the plugin's button (installed or not) and its Update button (listed
    # in the update manager or not). Clicks only mark changes; Save writes
    # them to hydrakit_plugins.cfg in one go, which starts HydraKit.
    # The dialog is drawn with "// action:prompt_..." lines, the same as
    # Klipper's RESPOND TYPE=command sends.

    def _prompt(self, *lines: str) -> None:
        for line in lines:
            self.server.send_event("server:gcode_response",
                                   f"// action:{line}")

    def _menu_rows(self) -> List[Dict[str, Any]]:
        lines = selection().read_text().splitlines() if selection().exists() else []
        rows: List[Dict[str, Any]] = []
        updates: Dict[str, bool] = {}
        own_updates = set()
        section = ""
        for i, line in enumerate(lines):
            if line.startswith("["):
                section = line.strip()
                continue
            own = OWN_UPDATES_RE.match(line)
            if own and section == "[updates]":
                own_updates.add(own.group(1).lower())
            m = CHOICE_RE.match(line)
            if not m:
                continue
            name, on = m.group(1).lower(), m.group(2).lower() in ON_WORDS
            if section == "[plugins]":
                # Above each choice: "# Title: description", then its URL
                title = name
                if i >= 2 and lines[i - 2].startswith("# "):
                    title = lines[i - 2][2:].split(": ", 1)[0].strip() or name
                rows.append({"name": name, "title": title, "on": on})
            elif section == "[updates]":
                updates[name] = on
        for row in rows:
            row["updates"] = updates.get(row["name"], True)
            # Not in the update manager: there is nothing to switch.
            row["own_updates"] = row["name"] in own_updates
        return rows

    def _menu_show(self) -> None:
        rows = self._menu_rows()
        if not rows:
            self._respond("HydraKit is still setting up; try again "
                          "in a minute")
            return
        out = ["prompt_begin Plugins (HydraKit)",
               "prompt_text Name: install or remove the plugin. Update: "
               "list it in the update manager or not. Orange: changed; Save "
               "applies it (after any running print)."]
        # Short labels: "lanetag-klipper (LaneTag for Klipper)" would make every
        # row too wide for a phone.
        labels = {r["name"]: r["title"].split(" (", 1)[0] for r in rows}
        target = max(_label_width(t) for t in labels.values())
        for row in rows:
            name = row["name"]
            on = self._pending.get(("plugin", name), row["on"])
            upd = self._pending.get(("updates", name), row["updates"])
            color = ("warning" if ("plugin", name) in self._pending
                     else "success" if on else "secondary")
            ucolor = ("warning" if ("updates", name) in self._pending
                      else "success" if upd else "secondary")
            # Mainsail sizes buttons to their label and centers each
            # group, so pad the names to about the same width to line
            # the rows up.
            out += [
                "prompt_button_group_start",
                f"prompt_button {_pad_label(labels[name], target)}|"
                f"_HYDRAKIT_MENU_TOGGLE NAME={name}|{color}",
            ]
            if not row["own_updates"]:
                out.append(f"prompt_button Update: {'On' if upd else 'Off'}|"
                           f"_HYDRAKIT_MENU_UPDATES NAME={name}|{ucolor}")
            out.append("prompt_button_group_end")
        out += [
            "prompt_footer_button Save|_HYDRAKIT_MENU_SAVE|"
            + ("warning" if self._pending else "success"),
            "prompt_footer_button Close|_HYDRAKIT_MENU_CLOSE|secondary",
            "prompt_show",
        ]
        self._prompt(*out)

    def _remote_menu(self) -> None:
        self._pending = {}
        self._menu_show()

    def _menu_flip(self, kind: str, name: str) -> None:
        name = str(name).strip().lower()
        row = next((r for r in self._menu_rows() if r["name"] == name), None)
        if row is None:
            self._respond(f"No plugin named '{name}'")
            return
        if kind == "updates" and row["own_updates"]:
            self._respond(f"{name} updates itself, not in the update manager")
            return
        saved = row["on"] if kind == "plugin" else row["updates"]
        current = self._pending.get((kind, name), saved)
        if not current == saved:
            # Clicked back to what is saved: no change
            self._pending.pop((kind, name), None)
        else:
            self._pending[(kind, name)] = not saved
        self._menu_show()

    def _remote_menu_toggle(self, name: str = "") -> None:
        self._menu_flip("plugin", name)

    def _remote_menu_updates(self, name: str = "") -> None:
        self._menu_flip("updates", name)

    def _remote_menu_close(self) -> None:
        self._pending = {}
        self._prompt("prompt_end")

    def _remote_menu_save(self) -> None:
        pending, self._pending = self._pending, {}
        self._prompt("prompt_end")
        if not pending:
            self._respond("Plugins: nothing changed")
            return
        lines = selection().read_text().splitlines() if selection().exists() else []
        if not lines:
            self._respond("HydraKit is still setting up; try again "
                          "in a minute")
            return
        found: Dict[Tuple[str, str], int] = {}
        updates_at = -1
        section = ""
        for i, line in enumerate(lines):
            if line.startswith("["):
                section = line.strip()
                if section == "[updates]":
                    updates_at = i
                continue
            m = CHOICE_RE.match(line)
            if m and section in ("[plugins]", "[updates]"):
                kind = "plugin" if section == "[plugins]" else "updates"
                found[(kind, m.group(1).lower())] = i
        added: List[str] = []
        done: List[str] = []
        for (kind, name), value in sorted(pending.items()):
            text = f"{name}: {'yes' if value else 'no'}"
            if (kind, name) in found:
                lines[found[(kind, name)]] = text
            elif kind == "updates":
                added.append(text)
            if kind == "plugin":
                done.append(f"{'installing' if value else 'removing'} {name}")
            else:
                done.append(f"updates {'on' if value else 'off'} for {name}")
        if added:
            if updates_at < 0:
                lines += ["", "[updates]"]
                updates_at = len(lines) - 1
            lines[updates_at + 1:updates_at + 1] = added
        # Saving the file starts hydrakit.service (hydrakit.path).
        selection().write_text("\n".join(lines) + "\n")
        self._respond("Plugins: " + ", ".join(done) + ". It happens after "
                      "any running print; progress is in "
                      f"{LOG}, and Moonraker restarts if "
                      "the update manager changes.")

    def _remote_web(self, default: str = "", confirm: int = 0) -> None:
        """WEB: swaps Mainsail and Fluidd between ports 80 and 81, or puts
        the one named on port 80. A window says what happens and how to
        reload the page; its OK (confirm=1) saves [web] port_80 in
        hydrakit_plugins.cfg, and HydraKit's run moves the nginx sites."""
        uis = ("mainsail", "fluidd")
        wanted = str(default).strip().lower()
        if wanted and wanted not in uis:
            self._respond("Usage: WEB swaps Mainsail and Fluidd; "
                          "WEB DEFAULT=mainsail or WEB DEFAULT=fluidd puts "
                          "that one on port 80")
            return
        if not self._installed().get("fluidd"):
            self._respond("WEB needs the Fluidd plugin. Turn it on with "
                          "PLUGINS; Fluidd is then on port 81")
            return
        lines = selection().read_text().splitlines() if selection().exists() else []
        if not lines:
            self._respond("HydraKit is still setting up; try again "
                          "in a minute")
            return
        section, header, at = "", None, None
        for i, line in enumerate(lines):
            if line.startswith("["):
                section = line.strip()
                if section == "[web]":
                    header = i
                continue
            m = CHOICE_RE.match(line)
            if section == "[web]" and m and m.group(1).lower() == "port_80":
                at = i
        current = uis[0]
        if at is not None:
            value = CHOICE_RE.match(lines[at]).group(2).lower()
            current = value if value in uis else uis[0]
        if not wanted:
            wanted = uis[1] if current == uis[0] else uis[0]
        other = uis[1] if wanted == uis[0] else uis[0]
        new, old = wanted.capitalize(), other.capitalize()
        if wanted == current:
            if confirm:
                self._prompt("prompt_end")
            self._respond(f"{new} is already on port 80, {old} on port 81")
            return
        if not confirm:
            self._prompt(
                "prompt_begin Swap web interfaces",
                f"prompt_text {new} moves to port 80 (http://<printer-ip>) "
                f"and {old} to port 81 (http://<printer-ip>:81).",
                "prompt_text After you press OK, wait a few seconds, then "
                "reload the page with a hard refresh: Ctrl+F5 on Windows "
                "and Linux, Cmd+Shift+R on a Mac. A normal refresh may "
                "still show the old interface from the browser's cache.",
                f"prompt_footer_button OK|_HYDRAKIT_WEB_APPLY DEFAULT={wanted}"
                "|primary",
                "prompt_footer_button Cancel|_HYDRAKIT_MENU_CLOSE|secondary",
                "prompt_show")
            return
        self._prompt("prompt_end")
        entry = f"port_80: {wanted}"
        if at is not None:
            lines[at] = entry
        elif header is not None:
            lines.insert(header + 1, entry)
        else:
            lines += ["", "[web]", entry]
        # Saving the file starts hydrakit.service (hydrakit.path).
        selection().write_text("\n".join(lines) + "\n")
        self._respond(f"{new} moves to port 80 (http://<printer-ip>), "
                      f"{old} to port 81, in a few seconds. Then reload "
                      "with Ctrl+F5 (Mac: Cmd+Shift+R).")

    def _remote_list(self) -> None:
        lines, found = self._read_choices()
        if not found:
            self._respond("No plugins listed yet")
            return
        self._respond("Plugins (ENABLE_PLUGIN NAME=... / "
                      "DISABLE_PLUGIN NAME=...):")
        for name, i in sorted(found.items()):
            value = CHOICE_RE.match(lines[i]).group(2).lower()
            on = value in ("yes", "true", "on", "1")
            self._respond(f"  {name}: {'enabled' if on else 'disabled'}")



def load_component(config: ConfigHelper) -> HydraKit:
    return HydraKit(config)
