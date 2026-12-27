#!/bin/sh
# HydraKit recovery stick for the Sovol M1D.
#
# Sovol's firmware runs a USB stick's autorun.sh as root when the stick is
# put in (makerbase-automount). This puts HydraKit back on a printer that
# lost it, e.g. after the firmware was installed from scratch, with no SSH
# and no typing. "hydrakit.py make-stick <folder>" writes this file, a copy
# of HydraKit (hydrakit/hydrakit.bundle) and the plugin choices
# (hydrakit/hydrakit_plugins.cfg) to a stick.
#
# The result is written to hydrakit-recovery.log on the stick.
#
# It ends with an error on purpose: after a script that ends without one,
# Sovol's firmware restarts the touchscreen's program.

U=sovol
H=/home/$U/hydrakit
C=/home/$U/printer_data/config
URL=https://github.com/DIEHARDave/hydrakit.git
HERE=$(pwd)
exec >> "$HERE/hydrakit-recovery.log" 2>&1
echo "=== HydraKit recovery: $(date)"

if [ ! -d "$C" ]; then
    echo "This is not a Sovol M1D with its usual folders ($C is missing). Nothing done."
    exit 3
fi
if [ ! -f "$H/hydrakit.py" ]; then
    if [ -e "$H" ]; then
        echo "$H exists but is not HydraKit; moving it to $H.old"
        rm -rf "$H.old"
        mv "$H" "$H.old"
    fi
    if [ -f "$HERE/hydrakit/hydrakit.bundle" ]; then
        echo "Copying HydraKit from the stick"
        runuser -u $U -- git clone -q "$HERE/hydrakit/hydrakit.bundle" "$H" \
            && runuser -u $U -- git -C "$H" remote set-url origin "$URL"
    else
        echo "Downloading HydraKit"
        runuser -u $U -- git clone -q "$URL" "$H"
    fi
    if [ ! -f "$H/hydrakit.py" ]; then
        echo "Could not get HydraKit. Nothing done."
        exit 3
    fi
else
    echo "HydraKit is still on the printer; repairing it"
fi
if [ ! -f "$C/hydrakit_plugins.cfg" ] && [ -f "$HERE/hydrakit/hydrakit_plugins.cfg" ]; then
    echo "Putting the plugin choices back"
    install -o $U -g $U -m 644 "$HERE/hydrakit/hydrakit_plugins.cfg" "$C/hydrakit_plugins.cfg"
fi
# Installs the services and puts HydraKit's lines back; the service then
# installs the chosen plugins, after any running print.
/usr/bin/python3 "$H/hydrakit.py" repair
systemctl start --no-block hydrakit.service
echo "Done. The plugins install in the background: see logs/hydrakit.log in Mainsail."
echo "(The 'failed' that Sovol's log shows for this script is expected.)"
exit 3
