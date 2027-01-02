<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/logo/hydrakit-logo-dark.png">
    <img src="docs/logo/hydrakit-logo.png" alt="HydraKit logo: six teal serpents around an orange one, each with a hot end for a snout" width="520">
  </picture>
</p>

# HydraKit for the Sovol M1D

> **EXPERIMENTAL.** HydraKit runs on a real M1D: installing it, adding plugins
> and updating it all worked there. It is also tested on an emulated M1D with
> Sovol's own firmware. A Sovol firmware update passed on the emulated one, but
> has not been tried on a real printer.

HydraKit adds plugins with software updates to the Sovol M1D's own firmware.
You install it once. After that you turn plugins on and off from Mainsail or
with a macro, and Mainsail's update manager keeps HydraKit and the plugins up
to date.

HydraKit is not from Sovol. It leaves Sovol's Klipper, Moonraker and
mainboard firmware as they are. Three plugins change them, and only if you
turn them on: the heater limits fix (two Klipper files), the skip object fix
(one Klipper file) and mainline Moonraker.

## Install

Over SSH, as the `sovol` user:

```
git clone https://github.com/DIEHARDave/hydrakit ~/hydrakit
~/hydrakit/install.sh
```

Nothing is restarted while a print is running.

**HydraKit installs no plugins by itself. Next, run `PLUGINS` to choose
them.**

## Turn plugins on and off: run `PLUGINS`

1. Open Mainsail and type `PLUGINS` in the console, or click the `PLUGINS`
   macro.
2. In the window that opens, click a plugin to turn it on or off.
3. Click **Save**. HydraKit then installs or removes the plugins, after any
   running print.

Run `PLUGINS` again whenever you want to change something. Start with the
[heater limits fix](#heater-limits-fix): we recommend it for every M1D on
firmware 1.8.4 or 1.8.6.

These macros work without the window:

| Macro | What it does |
| --- | --- |
| `LIST_PLUGINS` | Lists the plugins in the console |
| `ENABLE_PLUGIN NAME=...` | Installs a plugin |
| `DISABLE_PLUGIN NAME=...` | Removes it |
| `UPDATE_ALL` | Installs every waiting plugin update |
| `WEB` | Swaps Mainsail and Fluidd between port 80 and port 81 (needs the Fluidd plugin) |

## The plugins

All of them are off until you turn them on with `PLUGINS`.

| Plugin | What it is |
| --- | --- |
| `lanetag-klipper` | LaneTag for Klipper: NFC/RFID filament tags |
| `printwarden-klipper` | The printer side of PrintWarden: bed check before a print, and the M1D's own spaghetti detection as an alert or a pause |
| `sovol-m1d-heater-limits` | **Recommended for every M1D on firmware 1.8.4 or 1.8.6.** [Safety fix](https://github.com/DIEHARDave/sovol-m1d-heater-limits): turns Klipper's temperature range check back on for the bed and all seven nozzles, which Sovol's firmware turns off |
| `sovol-m1d-skip-object` | **Experimental**, for firmware 1.8.4 and 1.8.6. [Skip object fix](https://github.com/DIEHARDave/sovol-m1d-skip-object): **Exclude object** skips one object and the print carries on. Without it, skipping an object stops Klipper and ends the whole print. Passed a two-object print test on an emulated M1D with Sovol's Klipper, and is installed on a real one |
| `sovol-m1d-moonraker` | **Experimental**, for firmware 1.8.4 and 1.8.6. [Mainline Moonraker](https://github.com/DIEHARDave/sovol-m1d-moonraker) 0.11.0 in place of Sovol's 0.9.3. Sovol's one addition, support for SovolSlicer files, is kept. Tested with an emulated M1D, and installed on a real one |
| `mainsail` | The current Mainsail in place of the one in Sovol's firmware (2.13). Turning it off puts Sovol's back. With Fluidd on, [`WEB`](#mainsail-or-fluidd-on-port-80) swaps the two |
| `fluidd` | Fluidd at `http://<printer-ip>:81`, beside Mainsail. [`WEB`](#mainsail-or-fluidd-on-port-80) swaps the two |
| `hydrakit-remotescreen` | The printer's touchscreen in a browser at `http://<printer-ip>:8092`. View only unless you turn on `taps`; there is no password. Turns itself off with HelixScreen, which shares its screen itself |
| `helix-plugin-manager` | [Printer Plugins page](https://github.com/DIEHARDave/helix-plugin-manager#the-page-on-the-printer): turn these plugins on or off and update them in the browser, from a **Printer plugins** entry in Mainsail's and Fluidd's sidebar. With HelixScreen, from the touchscreen too |
| `hydrakit-headheights` | **Experimental.** Evens out the first layer of the seven heads by measuring the heads a print uses at its start. It does nothing until you do its [calibration steps](https://github.com/DIEHARDave/hydrakit-headheights#calibrate-your-printer): one test print and one change in your slicer |
| `hydrakit-toolspeed` | **Experimental.** [Faster tool changes](https://github.com/DIEHARDave/hydrakit-toolspeed): shortens waits in Sovol's macros. Heads are cleaned after 60 instead of 30 unused minutes, T1-T6 unload faster, and picking up a head takes up to 0.75 s less. On firmware 1.8.6 it can also do tool changes without stops (about 7 s instead of 14 s on the emulator at Sovol's speeds, about 5 s with faster settings), off until you turn it on. Passed its tests on an emulated M1D with Sovol's Klipper |
| `hydrakit-usbnic` | **Experimental.** Lets the printer use a [USB network adapter](https://github.com/DIEHARDave/hydrakit-usbnic) beside Wi-Fi, also the RTL8153B ones that Sovol's kernel doesn't know |
| `helixscreen` | BETA: HelixScreen on the touchscreen in place of Sovol's screen (1.2.0-beta.6 or newer, pre-releases too). Turning it off puts Sovol's back |

The choices are kept in `hydrakit_plugins.cfg`, which you can also edit in
Mainsail's config files. Installs and removals wait for a running print to
finish. `logs/hydrakit.log` says what was done.

### Heater limits fix

**We recommend installing this one.** Without it, a failed temperature sensor
or a heater over its maximum temperature may not stop the printer.

It is off until you turn it on. Turn all heaters off first: the installer changes
nothing while a heater is on, and restarts Klipper when it is done. If
Klipper doesn't become ready, it puts Sovol's files back.

After a firmware update from Sovol, HydraKit installs the fix again. If the
new firmware has different files, the installer changes nothing and **the
fix is off** until it has a version for them. `PLUGINS` still shows it as on
then; `logs/hydrakit.log` has the warning.

The skip object fix works the same way: heaters off first, Sovol's file back if
Klipper doesn't become ready, and installed again after a firmware update.

### Mainline Moonraker

The installer puts Moonraker 0.11.0 in place, checks that it works with
Klipper, and puts Sovol's version back by itself if it doesn't. Turn all
heaters off first. It takes a few minutes, and the web page is gone for a
moment when Moonraker restarts. Print history and settings stay.

Sovol's firmware updates replace one Moonraker file with their own older copy.
HydraKit puts the right one back about two minutes after the update. G-code
files uploaded in those two minutes can miss their details (print time,
pictures) until Moonraker restarts.

New Moonraker versions come as updates of this plugin, after a test.

### Mainsail or Fluidd on port 80

With the `fluidd` plugin on, Mainsail is at `http://<printer-ip>` and Fluidd at
`http://<printer-ip>:81`. Run `WEB` to swap them, or `WEB DEFAULT=fluidd` or
`WEB DEFAULT=mainsail` to pick the one without a port number. Click **OK** in
the window, wait a few seconds and reload the page with Ctrl+F5 (Mac:
Cmd+Shift+R).

The choice is `port_80` in `hydrakit_plugins.cfg`. For the swap, HydraKit
changes the port in Sovol's nginx file for Mainsail, and nothing else in it.
Turning the `fluidd` plugin off or removing HydraKit puts Mainsail back on
port 80.

### HelixScreen

HydraKit runs HelixScreen's own installer and, when you turn the plugin off,
its uninstaller. Three things differ from the other plugins:

- It is not in the update manager. Moonraker 0.9.3 would install the build
  for another printer, so HelixScreen updates itself: Settings on its screen.
- Turn it on and off with `PLUGINS` or the macros in Mainsail or Fluidd, not
  from a screen.
- Sovol's firmware updates are started from Sovol's screen. Turn HelixScreen
  off first, update, then turn it on again.

With Remote Screen installed as well, HydraKit turns on HelixScreen's own
screen sharing, with remote control, at
`http://<printer-ip>/helixscreen/screen/`, and Remote Screen turns itself off. It
comes back when you turn HelixScreen off. If you turn the sharing off on
HelixScreen's screen, it stays off.

After an install, HydraKit turns the picture 90 degrees, because the M1D's
panel is mounted on its side. Turning the plugin off starts Sovol's screen
again. HelixScreen's settings stay in `printer_data/config/helixscreen`, and
the few Debian packages its installer added stay installed.

## Klipper and Moonraker stay Sovol's

Sovol's Klipper has the head changer, the feeder and the cameras in it, as
changes that exist only on the printer. Moonraker's update manager would
offer to update or "recover" it, and that would throw those changes away.

With HydraKit, Klipper and Moonraker are listed in the update manager but
can't be updated, recovered or rolled back there, and "Update all" leaves
them alone. That also goes for [mainline Moonraker](#mainline-moonraker), which
only its plugin updates. The operating system's packages are not listed. If HydraKit's
Moonraker component ever fails to load, HydraKit turns the update manager
off until it loads again.

## Sovol's firmware updates

A firmware update from Sovol replaces `printer.cfg` and `moonraker.conf`
with Sovol's own and keeps only the saved calibration. HydraKit needs one
line in each of those files, and it puts that line back, together with the
`[include]` lines of your plugins:

- during the firmware update itself, before Klipper is started again;
- at every boot, after Sovol's own config check;
- when either file changes, for example after a Factory reset.

It then runs each plugin's installer again, so the plugins are whole.

**Your own edits to `printer.cfg` and `moonraker.conf` are still lost in a
firmware update**, as they are without HydraKit. Only `[include]` lines come
back. Put your own settings in a file of your own and include it.

### Recovery stick

If HydraKit is gone altogether, for example after the firmware was installed
from scratch, a USB stick puts it back without SSH or a network:

```
python3 ~/hydrakit/hydrakit.py make-stick /path/to/the/stick
```

Do this once, while HydraKit is installed. Later, put the stick in the
printer and wait a minute: HydraKit installs itself from the stick and then
installs your plugins again. Without a stick, run the two install commands
above.

The recovery stick passed on the emulated M1D, and a stick started the same
way has worked on a real one.

## Uninstall

```
~/hydrakit/uninstall.sh
```

Add `--plugins` to remove the plugins as well. `printer.cfg` and
`moonraker.conf` are left exactly as Sovol's.

## Adding a plugin to the list

`plugins.moonraker.conf` has one Moonraker `[update_manager NAME]` section
per plugin, with a few options of HydraKit's own:

```
[update_manager my-plugin]
type: git_repo
path: ~/my-plugin
origin: https://github.com/me/my-plugin.git
primary_branch: main
managed_services: klipper
hydrakit_title: My plugin
hydrakit_description: One line for the PLUGINS window
hydrakit_install: install.sh
hydrakit_uninstall: uninstall.sh
```

An installer must be safe to run twice: HydraKit runs it again after a
firmware update. It runs as the `sovol` user. With `hydrakit_rerun_install: yes`
it also runs again after every update of the plugin, once no print is running.

A web interface is a `type: web` section instead: a GitHub release zip that
HydraKit unpacks into `path`, and that Moonraker then keeps up to date.

```
[update_manager fluidd]
type: web
channel: stable
repo: fluidd-core/fluidd
path: ~/fluidd
hydrakit_asset: fluidd.zip
hydrakit_hook: fluidd
hydrakit_title: Fluidd
```

`hydrakit_hook` names a file in `hooks/` for what the plugin needs outside
its folder, such as Fluidd's nginx site. `hydrakit_keep_stock: yes` keeps
what was in `path` before and puts it back when the plugin is removed.

A program with an installer of its own in its GitHub releases has
`hydrakit_installer: yes`, and `hydrakit_asset` names that script. HydraKit
runs it with `--yes --version TAG`, and the copy in `path` with
`--uninstall --yes`. It takes the highest version on the plugin's `channel`
and none below `hydrakit_min_version`. Moonraker gets no update entry for it.

## License

GPL-3.0.
