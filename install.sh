#!/bin/sh
# lanetag-hub-klipper installer: Flashforge IFS units (behind a LaneTag Hub,
# or one IFS on its own) on a Klipper printer, with AFC on top if you want.
#
#   ./install.sh [-k klipper_dir] [-c config_dir] [-p printer_cfg] [-y]
#
# On Zmod and Kiln OS this plugin isn't needed: their own AFC plugins
# (zmod_afc_full, KILN_AFC) carry the same IFS unit. Run there, it sets
# that plugin up instead (after asking) and says so.
#
# Anywhere else it:
#   1. offers to run AFC's own installer when AFC isn't installed yet,
#   2. links ifs.py (and AFC_IFS.py, with AFC) into Klipper's extras,
#   3. writes lanetag_hub_ifs.cfg (and AFC/AFC_IFS_hub.cfg) unless an
#      [ifs] section exists, with the hub's port when it finds a hub,
#   4. adds the include to printer.cfg and an update entry to moonraker.conf
#      (user.moonraker.conf where there is one).
# Files it wrote are yours: running it again never overwrites them.
#
# -y answers every question with its default (yes).
set -e

REPO_URL="https://github.com/DIEHARDave/lanetag-hub-klipper.git"
AFC_URL="https://github.com/AFCProject/AFC-Klipper-Add-On.git"
ZMOD_AFC_URL="https://github.com/DIEHARDave/zmod_afc_full.git"
KILN_AFC_URL="https://github.com/DIEHARDave/afc-kiln"
HERE=$(cd "$(dirname "$0")" && pwd)
YES=0
KLIPPER=""
CONFIG=""
PRINTER_CFG=""

msg() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
note() { printf '\033[1;36m-->\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mWARNING:\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

# ask "question": yes unless the answer starts with n (or -y given)
ask() {
    [ "$YES" = 1 ] && return 0
    printf '%s [Y/n] ' "$1"
    read -r answer || answer=""
    case "$answer" in [nN]*) return 1 ;; *) return 0 ;; esac
}

while getopts "k:c:p:yh" opt; do
    case "$opt" in
        k) KLIPPER=$OPTARG ;;
        c) CONFIG=$OPTARG ;;
        p) PRINTER_CFG=$OPTARG ;;
        y) YES=1 ;;
        *) sed -n '2,20p' "$0"; exit 0 ;;
    esac
done

# --- Moonraker over HTTP (curl, busybox wget or python3: whatever exists) ---
MOONRAKER="http://127.0.0.1:7125"
http_post() {   # path -> body on stdout
    if command -v curl >/dev/null 2>&1; then
        curl -s -m 60 -X POST "$MOONRAKER$1"
    elif command -v wget >/dev/null 2>&1; then
        wget -q -T 60 -O - --post-data='' "$MOONRAKER$1"
    else
        python3 -c 'import sys, urllib.request
print(urllib.request.urlopen(urllib.request.Request(sys.argv[1], data=b"", method="POST"), timeout=60).read().decode())' "$MOONRAKER$1"
    fi
}
http_get() {
    if command -v curl >/dev/null 2>&1; then
        curl -s -m 10 "$MOONRAKER$1"
    elif command -v wget >/dev/null 2>&1; then
        wget -q -T 10 -O - "$MOONRAKER$1"
    else
        python3 -c 'import sys, urllib.request
print(urllib.request.urlopen(sys.argv[1], timeout=10).read().decode())' "$MOONRAKER$1"
    fi
}
gcode() {       # run one G-code line through Moonraker
    script=$(printf '%s' "$1" | sed 's/ /%20/g; s/=/%3D/g')
    http_post "/printer/gcode/script?script=$script"
}
wait_moonraker() {
    i=0
    while [ $i -lt 60 ]; do
        http_get /server/info >/dev/null 2>&1 && return 0
        sleep 1; i=$((i + 1))
    done
    return 1
}
klipper_has() { # printer object name -> 0 when Klipper has it
    http_get /printer/objects/list 2>/dev/null | grep -q "\"$1\""
}

not_needed() {
    echo
    note "lanetag-hub-klipper is not needed on $1: $2 carries the same"
    note "IFS driver and AFC unit, made for this system."
}

# --- Zmod (Flashforge AD5X / Creator 5 with Zmod) ---
install_zmod() {
    MOD=/opt/config/mod_data
    [ -d "$MOD" ] || MOD=/usr/data/config/mod_data
    [ -d "$MOD" ] || die "Zmod found, but no mod_data folder"
    if grep -q '^\[include plugins/zmod_afc_full/' "$MOD/plugins.cfg" 2>/dev/null; then
        not_needed "Zmod" "zmod_afc_full"
        note "zmod_afc_full is already installed and enabled. Nothing changed."
        hub_hint_zmod
        return 0
    fi
    not_needed "Zmod" "zmod_afc_full"
    echo "zmod_afc_full runs the real AFC with the IFS as its unit. It replaces"
    echo "Zmod's own AFC panel (zmod_afc) and needs the native screen off"
    echo "(HelixScreen or a web UI)."
    ask "Install and enable zmod_afc_full now?" || {
        note "Nothing changed. See https://github.com/DIEHARDave/zmod_afc_full"
        return 0
    }
    CONF="$MOD/user.moonraker.conf"
    if ! grep -q '^\[update_manager zmod_afc_full\]' "$CONF" 2>/dev/null; then
        [ -f "$CONF" ] && cp -p "$CONF" "$CONF.before-zmod_afc_full"
        cat >> "$CONF" <<EOF

[update_manager zmod_afc_full]
type: git_repo
channel: stable
path: /root/printer_data/config/mod_data/plugins/zmod_afc_full
origin: $ZMOD_AFC_URL
is_system_service: False
primary_branch: main
EOF
        msg "Added [update_manager zmod_afc_full] to $CONF"
    fi
    msg "Restarting Moonraker"
    http_post /server/restart >/dev/null 2>&1 || true
    sleep 3
    wait_moonraker || die "Moonraker did not come back; run ENABLE_PLUGIN name=zmod_afc_full in the console"
    msg "ENABLE_PLUGIN name=zmod_afc_full (Zmod clones it; Klipper restarts twice)"
    gcode "ENABLE_PLUGIN name=zmod_afc_full" >/dev/null 2>&1 || \
        warn "Moonraker refused the command; run ENABLE_PLUGIN name=zmod_afc_full in the console"
    echo
    note "Installed: zmod_afc_full. When Klipper is back, the AFC panel lists"
    note "lane1-lane4 (more behind a hub: see below). Reboot the printer before"
    note "the first print: Zmod loads new plugin code at a reboot."
    hub_hint_zmod
}
hub_hint_zmod() {
    echo
    port=$(sed -n '/^\[zmod_afc_full\]/,/^\[/s/^ifs_port:[[:space:]]*//p' \
        "$MOD/user.cfg" 2>/dev/null | head -1)
    if [ -n "$port" ]; then
        note "ifs_port is set to $port in mod_data/user.cfg (a LaneTag Hub's link)."
        return 0
    fi
    note "A LaneTag Hub: in the IFS socket, add to mod_data/user.cfg"
    note "    [zmod_afc_full]"
    note "    ifs_port: /dev/ttyS4"
    note "on USB, ifs_port is its /dev/serial/by-id/... name instead. Then reboot."
}

# --- Kiln OS ---
install_kiln() {
    if [ -d /data/ad5x/plugins/afc ]; then
        not_needed "Kiln OS" "KILN_AFC (plugin afc)"
        if klipper_has AFC; then
            note "KILN_AFC is installed and enabled. Nothing changed."
        else
            note "KILN_AFC is installed but not running: ENABLE_PLUGIN NAME=afc"
        fi
        kiln_channels_note
        return 0
    fi
    not_needed "Kiln OS" "KILN_AFC (plugin afc)"
    echo "KILN_AFC runs the real AFC with Kiln's IFS module as its unit. It"
    echo "replaces Kiln's AFCLite plugin (afclite) if that is installed."
    ask "Install and enable KILN_AFC now?" || {
        note "Nothing changed. See $KILN_AFC_URL"
        return 0
    }
    command -v git >/dev/null 2>&1 || die "no git on this system"
    msg "Cloning KILN_AFC into /data/ad5x/plugins/afc (as user klipper)"
    su -s /bin/sh klipper -c \
        "git clone --recurse-submodules $KILN_AFC_URL /data/ad5x/plugins/afc" \
        || die "clone failed"
    msg "ENABLE_PLUGIN NAME=afc (Klipper restarts)"
    gcode "ENABLE_PLUGIN NAME=afc" >/dev/null 2>&1 || \
        warn "Moonraker refused the command; run ENABLE_PLUGIN NAME=afc in the console"
    echo
    note "Installed: KILN_AFC. When Klipper is back, the AFC panel lists the lanes."
    kiln_channels_note
}
kiln_channels_note() {
    echo
    note "A LaneTag Hub with more than one IFS behind it shows as 4 lanes until"
    note "Kiln's own ifs.py takes more than 4 channels (the change is offered"
    note "to Kiln OS); Kiln's system files are not replaced here."
}

# --- any other Klipper printer ---
find_klipper() {
    # The running Klipper says where it is: "<python> <klipper>/klippy/
    # klippy.py <printer.cfg> ...". A FLSun T1 has a second, idle Klipper.
    RUN_PY="" RUN_CFG=""
    line=$(ps -eo args 2>/dev/null | grep '[k]lippy/klippy\.py' | head -1)
    if [ -n "$line" ]; then
        # shellcheck disable=SC2086
        set -- $line
        case "$1" in *python*) RUN_PY=$1; shift ;; esac
        case "$1" in
            */klippy/klippy.py)
                [ -n "$KLIPPER" ] || KLIPPER=$(dirname "$(dirname "$1")")
                case "$2" in *.cfg) RUN_CFG=$2 ;; esac ;;
        esac
    fi
    if [ -z "$KLIPPER" ]; then
        found=""
        for d in "$HOME/klipper" "$HOME/klipper-upstream"; do
            [ -d "$d/klippy/extras" ] && found="$found $d"
        done
        set -- $found
        [ $# -gt 1 ] && die "Klipper isn't running and there are two Klipper folders ($*): give the one you use with -k"
        KLIPPER=${1:-}
    fi
    [ -n "$KLIPPER" ] && [ -d "$KLIPPER/klippy/extras" ] || \
        die "no Klipper found; give its folder with -k"
    EXTRAS="$KLIPPER/klippy/extras"
    if [ -z "$CONFIG" ]; then
        if [ -n "$RUN_CFG" ]; then CONFIG=$(dirname "$RUN_CFG")
        else CONFIG="$HOME/printer_data/config"; fi
    fi
    [ -d "$CONFIG" ] || die "no config folder $CONFIG; give it with -c"
    [ -z "$PRINTER_CFG" ] && [ -n "$RUN_CFG" ] && PRINTER_CFG=$RUN_CFG
    if [ -z "$PRINTER_CFG" ]; then
        # FLSun T1 with upstream Klipper (FLSUN_klipper): its own file
        if [ "$(basename "$KLIPPER")" = "klipper-upstream" ] && \
                [ -f "$CONFIG/printer_upstream.cfg" ]; then
            PRINTER_CFG="$CONFIG/printer_upstream.cfg"
        else
            PRINTER_CFG="$CONFIG/printer.cfg"
        fi
    fi
    # Klipper's Python: the running one's, else by folder name (FLSUN_klipper's
    # upstream Klipper has its own venv)
    VENV=""
    if [ -n "$RUN_PY" ] && [ -x "$RUN_PY" ]; then
        VENV=$(dirname "$RUN_PY")
        return 0
    fi
    case "$KLIPPER" in
        *upstream*) venvs="$HOME/klippy-env-upstream/bin $HOME/klippy-env/bin" ;;
        *) venvs="$HOME/klippy-env/bin" ;;
    esac
    for v in $venvs; do
        if [ -x "$v/python" ]; then VENV=$v; break; fi
    done
    return 0
}

# link <file>: ours into Klipper's extras, unless a file of that name is
# there that isn't ours (Kiln's ifs.py, one day AFC's own AFC_IFS.py)
link() {
    if [ -e "$EXTRAS/$1" ] && [ ! -L "$EXTRAS/$1" ]; then
        warn "$EXTRAS/$1 exists and is not a link to this plugin; not touching it"
        return 1
    fi
    ln -sfn "$HERE/$1" "$EXTRAS/$1"
    EXCLUDE="$KLIPPER/.git/info/exclude"
    if [ -f "$EXCLUDE" ] && ! grep -qx "klippy/extras/$1" "$EXCLUDE"; then
        echo "klippy/extras/$1" >> "$EXCLUDE"
    fi
    msg "Linked $EXTRAS/$1"
}

offer_afc() {
    [ -e "$EXTRAS/AFC.py" ] && return 0
    echo
    note "AFC (AFC-Klipper-Add-On) is not installed. With AFC, the IFS lanes show"
    note "in AFC's panels and HelixScreen (more than 4 only through AFC), with"
    note "AFC's tool changes, spool tracking and runout handling."
    if [ "$YES" = 1 ]; then
        note "Not starting AFC's installer with -y (it asks questions): run this"
        note "without -y, or install AFC yourself, then run this again."
        return 0
    fi
    ask "Install AFC now with AFC's own installer?" || {
        note "Going on without AFC: [ifs] only. Run this again after installing AFC."
        return 0
    }
    AFC_DIR="$HOME/AFC-Klipper-Add-On"
    if [ ! -d "$AFC_DIR/.git" ]; then
        command -v git >/dev/null 2>&1 || die "no git to clone AFC"
        git clone "$AFC_URL" "$AFC_DIR"
    fi
    note "AFC's installer starts now. Pick any unit type it offers if it asks"
    note "for one and remove that unit's config afterwards, or skip the unit:"
    note "this installer adds the IFS unit."
    set -- -k "$KLIPPER" -p "$CONFIG"
    [ -n "$VENV" ] && set -- "$@" -y "$VENV"
    bash "$AFC_DIR/install-afc.sh" "$@" || warn "AFC's installer ended with an error"
    [ -e "$EXTRAS/AFC.py" ] || warn "AFC is still not linked into $EXTRAS"
}

find_hub_port() {   # -> "port<TAB>channels" of the first hub, or nothing
    py=python3
    [ -n "$VENV" ] && [ -x "$VENV/python" ] && py="$VENV/python"
    "$py" "$HERE/tools/find_hub.py" 2>/dev/null | head -1
}

write_configs() {
    if grep -rqs '^\[ifs\]' "$CONFIG" --include='*.cfg'; then
        note "An [ifs] section exists in $CONFIG: no IFS config written."
        HAVE_IFS_CFG=1
    else
        HAVE_IFS_CFG=0
    fi
    UNITS=""
    SERIAL="/dev/serial/by-id/REPLACE-with-the-hub-port"
    if [ "$HAVE_IFS_CFG" = 0 ]; then
        hub=$(find_hub_port)
        if [ -n "$hub" ]; then
            SERIAL=$(printf '%s' "$hub" | cut -f1)
            ch=$(printf '%s' "$hub" | cut -f2)
            [ -n "$ch" ] && UNITS=$((ch / 4))
            msg "Found a LaneTag Hub on $SERIAL ($ch channels)"
        else
            warn "No free LaneTag Hub found on USB (only ports named LaneTag Hub are asked;"
            warn "  an ESP32-C3 hub or older firmware: tools/find_hub.py /dev/ttyACMx). Set serial: in lanetag_hub_ifs.cfg"
        fi
        sed "s|__SERIAL__|$SERIAL|" "$HERE/config/lanetag_hub_ifs.cfg" \
            > "$CONFIG/lanetag_hub_ifs.cfg"
        msg "Wrote $CONFIG/lanetag_hub_ifs.cfg"
        INCLUDE="[include lanetag_hub_ifs.cfg]"
        if [ -f "$PRINTER_CFG" ] && ! grep -qxF "$INCLUDE" "$PRINTER_CFG"; then
            if ask "Add $INCLUDE to $(basename "$PRINTER_CFG")?"; then
                cp -p "$PRINTER_CFG" "$PRINTER_CFG.before-lanetag-hub-klipper"
                # before SAVE_CONFIG's block, like any include
                awk -v inc="$INCLUDE" '
                    !done && /^#\*# <-+ SAVE_CONFIG/ { print inc; print ""; done = 1 }
                    { print }
                    END { if (!done) { print ""; print inc } }' \
                    "$PRINTER_CFG.before-lanetag-hub-klipper" > "$PRINTER_CFG"
                msg "Added $INCLUDE (backup: $(basename "$PRINTER_CFG").before-lanetag-hub-klipper)"
            fi
        fi
    fi
    if [ -e "$EXTRAS/AFC.py" ] && [ -d "$CONFIG/AFC" ]; then
        if grep -rqs '^\[AFC_IFS ' "$CONFIG" --include='*.cfg'; then
            note "An [AFC_IFS ...] unit exists: no AFC unit config written."
        else
            [ -n "$UNITS" ] || UNITS=2
            if [ "$YES" != 1 ]; then
                printf 'IFS units behind the hub (1-4, one without a hub) [%s] ' "$UNITS"
                read -r n || n=""
                case "$n" in [1-4]) UNITS=$n ;; esac
            fi
            lanes=$(mktemp)
            i=1
            while [ $i -le $((UNITS * 4)) ]; do
                printf '[AFC_lane lane%d]\nunit: IFS:%d\nmap: T%d\n\n' $i $i $((i - 1))
                i=$((i + 1))
            done > "$lanes"
            sed -e "/^__LANES__\$/r $lanes" -e '/^__LANES__$/d' \
                "$HERE/config/AFC_IFS_hub.cfg" > "$CONFIG/AFC/AFC_IFS_hub.cfg.new"
            rm -f "$lanes"
            mv "$CONFIG/AFC/AFC_IFS_hub.cfg.new" "$CONFIG/AFC/AFC_IFS_hub.cfg"
            msg "Wrote $CONFIG/AFC/AFC_IFS_hub.cfg ($((UNITS * 4)) lanes)"
            note "AFC includes its folder: no include line needed. Remove other"
            note "units' configs there (an unfilled BoxTurtle template stops Klipper)."
        fi
    fi
}

moonraker_entry() {
    MR="$CONFIG/moonraker.conf"
    [ -f "$MR" ] || return 0
    # Already in moonraker.conf or a file it includes (DeltaKit moves it to
    # user.moonraker.conf); a second copy in one file stops Moonraker.
    grep -qs '^\[update_manager lanetag-hub-klipper\]' "$CONFIG"/*.conf && return 0
    # The owner's settings file, where there is one (DeltaKit, Zmod's name).
    [ -f "$CONFIG/user.moonraker.conf" ] && MR="$CONFIG/user.moonraker.conf"
    ask "Add lanetag-hub-klipper to Moonraker's update manager?" || return 0
    cp -p "$MR" "$MR.before-lanetag-hub-klipper"
    cat >> "$MR" <<EOF

[update_manager lanetag-hub-klipper]
type: git_repo
channel: stable
path: $HERE
origin: $REPO_URL
primary_branch: main
is_system_service: False
EOF
    msg "Added [update_manager lanetag-hub-klipper] to $MR (restart Moonraker)"
}

install_klipper() {
    find_klipper
    msg "Klipper: $KLIPPER, config: $CONFIG, printer config: $(basename "$PRINTER_CFG")"
    offer_afc
    link ifs.py || die "ifs.py can't be linked"
    # The native-protocol module: linked for whoever wants it, not set up
    # (config/lanetag_hub_native.cfg; not with [ifs] on the same port).
    link lanetag_hub.py || note "lanetag_hub.py not linked."
    if [ -e "$EXTRAS/AFC.py" ]; then
        link AFC_IFS.py || note "AFC's own AFC_IFS.py stays."
        # AFC unit for the native protocol: linked, not set up
        # (config/AFC_LaneTagHub.cfg)
        link AFC_LaneTagHub.py || note "AFC_LaneTagHub.py not linked."
        # Both units' lane-count follow-up (HUB_LANES); they also find it
        # next to themselves without this link
        link hub_lanes.py || note "hub_lanes.py not linked."
    fi
    write_configs
    moonraker_entry
    echo
    note "Done. Check the files above (serial:, head_sensor:), then restart"
    note "Klipper. IFS_STATUS shows the IFS; with AFC, PREP lists the lanes."
}

# --- which system ---
if [ -d /usr/data/zmod ] && { [ -d /opt/config/mod_data ] || [ -d /usr/data/config/mod_data ]; }; then
    install_zmod
elif [ -d /data/ad5x/plugins ]; then
    install_kiln
else
    install_klipper
fi
