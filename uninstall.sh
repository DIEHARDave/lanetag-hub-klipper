#!/bin/sh
# Remove lanetag-hub-klipper's links from Klipper's extras. Config files it
# wrote (lanetag_hub_ifs.cfg, AFC/AFC_IFS_hub.cfg), the include line and the
# Moonraker update entry stay: remove them by hand (backups *.before-
# lanetag-hub-klipper sit next to the files it changed).
#
#   ./uninstall.sh [-k klipper_dir]
set -e
HERE=$(cd "$(dirname "$0")" && pwd)
KLIPPER=""
while getopts "k:h" opt; do
    case "$opt" in k) KLIPPER=$OPTARG ;; *) sed -n '2,7p' "$0"; exit 0 ;; esac
done
if [ -z "$KLIPPER" ]; then
    for d in "$HOME/klipper" "$HOME/klipper-upstream"; do
        [ -d "$d/klippy/extras" ] && { KLIPPER=$d; break; }
    done
fi
[ -n "$KLIPPER" ] && [ -d "$KLIPPER/klippy/extras" ] || {
    echo "no Klipper found; give its folder with -k" >&2; exit 1; }
for f in ifs.py AFC_IFS.py lanetag_hub.py AFC_LaneTagHub.py hub_lanes.py; do
    dst="$KLIPPER/klippy/extras/$f"
    if [ -L "$dst" ] && [ "$(readlink "$dst")" = "$HERE/$f" ]; then
        rm -f "$dst"
        echo "Removed $dst"
    fi
done
echo "Remove [include lanetag_hub_ifs.cfg] and the IFS sections from your"
echo "config before restarting Klipper, or it stops on the unknown sections."
