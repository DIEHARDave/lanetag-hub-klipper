<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/logo/lanetag-hub-klipper-logo-dark.svg">
  <img alt="LaneTag Hub for Klipper" src="docs/logo/lanetag-hub-klipper-logo.svg" width="540">
</picture>

# LaneTag Hub for Klipper

> **Parts:** the printers, boards, readers and other gear that go with this project are listed at [projects.die-hard.net/gear](https://projects.die-hard.net/gear) (Amazon affiliate links).

> **Part of the LaneTag family:** see how the readers, plugins, hub and OrcaSlicer plugin work together at [projects.die-hard.net/lanetag](https://projects.die-hard.net/lanetag).

The Klipper side of [LaneTag Hub](https://github.com/DIEHARDave/lanetag-hub):
two to four Flashforge IFS units (AD5X filament systems) as one IFS with 8,
12 or 16 lanes, on any Klipper printer. It also works for **one IFS without a
hub**.

- **`ifs.py`**, the IFS driver: Kiln OS's IFS module (`IFS_LOAD`, `IFS_SWAP`,
  `IFS_TUNE`, `T0`-`T15`, ...), from the fork branch that takes more than four
  channels and a Klipper filament sensor as its toolhead sensor.
- **`AFC_IFS.py`**, the IFS as a unit of
  [AFC](https://github.com/AFCProject/AFC-Klipper-Add-On), for AFC's panels,
  tool changes, spool tracking and runout. AFC has no IFS unit of its own
  yet; the same file is in zmod_afc_full and afc-kiln.
- **`install.sh`**, which sets it up, runs AFC's own installer when you want
  AFC, and finds the hub on USB by itself.

> **Status:** tried on a FLSun T1 (upstream Klipper, Python 3.13) with a hub
> on USB and two IFS units, AFC on top: 8 lanes in AFC and HelixScreen, the
> toolhead sensor read through `ifs.py`, a lane's load distance measured
> (`IFS_TUNE_LOAD`). No print yet. Installed by hand there; the installer
> itself is tested on fake Klipper trees.

## Native protocol (experimental)

**`lanetag_hub.py`** talks the hub's native protocol
([docs/native-protocol.md](https://github.com/DIEHARDave/lanetag-hub/blob/main/docs/native-protocol.md))
instead of IFS commands: the hub's units and lanes with what each can do
(IFS, BMCU), `HUB_MOVE` / `HUB_STOP` / `HUB_STATUS`, a filament sensor per
lane, and a watchdog that stops the units if Klipper goes away. It needs
hub firmware newer than v0.1.0 and replaces `[ifs]` on the hub's port (they
can't share it); config: [config/lanetag_hub_native.cfg](config/lanetag_hub_native.cfg).
Tried with Klipper's reactor against a hub with an IFS and a BMCU, not yet
on a printer.

**`AFC_LaneTagHub.py`** is the AFC unit on top of it: every hub lane (IFS,
BMCU, ...) as an AFC lane. Loads feed until AFC's toolhead sensor sees
filament (a BMCU stops at the extruder's gears; the extruder then pulls it
on slowly), then the extruder's `tool_stn`, then release the lane; unloads
retract with the lane pulling, then pull until the sensor clears and
`unload_length` past the merge point; `LANE_UNLOAD` pulls `eject_length`
back. Lane presence, inserts and runouts come from the hub.
`HUB_CALIBRATE_LANE` measures a lane's path and suggests its lengths. Config:
[config/AFC_LaneTagHub.cfg](config/AFC_LaneTagHub.cfg), instead of `[ifs]`
+ `[AFC_IFS]` on the same hub; every setting and what to change for which
symptom: [docs/tuning.md](docs/tuning.md). Loads and unloads tested on an
FLSun T1 with a BMCU lane; IFS lanes through it not yet.

## Zmod and Kiln OS

Not needed there: their own plugins carry the same driver and AFC unit,
made for each system. Run `install.sh` on one of them anyway and it offers
to set that plugin up instead, then says what it did:

| System | Plugin it sets up |
|---|---|
| Zmod (AD5X, Creator 5) | [zmod_afc_full](https://github.com/DIEHARDave/zmod_afc_full) (update entry, `ENABLE_PLUGIN`; reboot afterwards) |
| Kiln OS | [afc-kiln](https://github.com/DIEHARDave/afc-kiln) (clone into `/data/ad5x/plugins/afc`, `ENABLE_PLUGIN`) |

On Kiln, a hub with more than one IFS shows as 4 lanes until Kiln's own
`ifs.py` takes more than 4 channels.

## Install

```sh
cd ~ && git clone https://github.com/DIEHARDave/lanetag-hub-klipper
~/lanetag-hub-klipper/install.sh
```

Options: `-k <klipper folder>` (default `~/klipper`, else
`~/klipper-upstream`), `-c <config folder>` (default
`~/printer_data/config`), `-p <printer config>` (default `printer.cfg`;
`printer_upstream.cfg` on a FLSun T1 with upstream Klipper), `-y` (yes to
every question).

What it does, asking first where it changes your files:

1. **AFC** not installed? It offers to run **AFC's own installer**
   (`install-afc.sh`). AFC has no IFS unit type: skip the unit there, or pick
   any and delete that unit's config afterwards. This installer adds the IFS
   unit. Without AFC you get the IFS driver alone (HelixScreen then shows at
   most 4 IFS lanes).
2. Links `ifs.py` (and `AFC_IFS.py` with AFC) into Klipper's `klippy/extras`,
   so `git pull` here updates them. A file of that name that isn't a link to
   this folder (Kiln's own `ifs.py`) is left alone.
3. Writes **`lanetag_hub_ifs.cfg`** (the `[ifs]` section) with the hub's port,
   which it finds among the free USB serial ports whose USB name is
   "LaneTag Hub" (hub firmware on an RP2040, RP2350, XIAO SAMD21 or
   ESP32-S3; nothing else is sent a byte; for an ESP32-C3 hub run
   `tools/find_hub.py /dev/ttyACM0` or set `serial:` yourself), and adds
   `[include lanetag_hub_ifs.cfg]` to your printer config. With AFC, also
   **`AFC/AFC_IFS_hub.cfg`**: the IFS unit and 4 lanes per IFS unit (it asks
   how many). Nothing is written when an `[ifs]` or `[AFC_IFS ...]` section
   exists already. Files it wrote are yours; it never overwrites them.
4. Adds `[update_manager lanetag-hub-klipper]` to `user.moonraker.conf` where there is one (DeltaKit), else to `moonraker.conf`, unless one of them has it.

Then set `head_sensor:` in `[ifs]` (and in `[AFC_IFS IFS]`) to your toolhead
filament sensor and restart Klipper. `IFS_STATUS` shows the IFS; with AFC,
PREP lists the lanes.

`uninstall.sh` removes the links; your config files stay.

## Toolhead sensor

`head_sensor` is your toolhead (or runout) filament sensor by its full name,
e.g. `filament_switch_sensor toolhead`. Loads stop when it sees filament,
unloads end when it clears, and `IFS_TUNE` needs it. It must sit after the
point where the lanes merge. (On the AD5X it is the analog sensor's
`query_adc` name instead.)

## Calibration

**Merge point near the toolhead** (a 4-to-1 or 8-to-1 just above the
extruder, as on the AD5X): the tuning commands measure everything.
`IFS_TUNE_LOAD` measures each slot's distance to `head_sensor`, and
`IFS_TUNE TUBE=1` (two slots with filament) finds the shortest pull-back
that lets another lane past the merge.

**Merge point far from the toolhead** (a splitter or union somewhere along
a long tube): measure the path once with a tape and enter it. The tube test
only shortens the pull-back from its current value, it never finds a
longer one, and with no sensor at the splitter an automatic search would
take a full reload per try.

```ini
[ifs]
# after the head sensor clears, pull the strand back past the splitter:
# switch-to-splitter distance plus a margin (default 70)
retract_length: 1700
# the IFS feeds/pulls at most this far (default 1000): longer than the
# longest lane path from the IFS to the head sensor
load_length: 2000
eject_length: 2000
# a pull-back of 1.7 m at 1200 mm/min takes ~85 s (default 60 s)
unload_timeout: 180
```

Then run `IFS_TUNE_LOAD`: each slot's load distance is measured from where
that pull-back parks it. The pull-back is one value for every lane; with
lanes merging at different points, enter the longest. Every swap moves the
strand that far both ways, so a splitter near the toolhead makes swaps much
faster.

## When the number of lanes changes

AFC's lanes are config, so they stay when an IFS unit behind the hub is
unplugged, switched off or added. `hub_lanes.py` keeps AFC in step:

- At once: a lane the hub doesn't have now is taken out of Moonraker's
  `lane_data` (screens, slicers and PrintWarden stop offering it) and is not
  written there again until it is back. The AFC panel still lists it, empty.
- When the hub's count stays different from AFC's lanes for 5 minutes while
  the printer is idle, a prompt offers to update AFC's lane list and restart
  Klipper. "Not now" hides it until the count changes again.

`HUB_LANES UNIT=IFS` shows the hub's lanes against AFC's;
`HUB_LANES UNIT=IFS COUNT=8` rewrites the lane list to 8 lanes and restarts
Klipper (native protocol: `UNIT=Hub`). It rewrites only the block between
the `# --- LaneTag Hub lanes ...` and `# --- end of LaneTag Hub lanes ---`
lines that install.sh writes (kept lanes keep their own options; the old
file is saved as `<file>.before-hub-lanes`). A config written before those
lines existed has no block: add them around your `[AFC_lane ...]` sections,
or change the lanes by hand. `lanes_prompt_delay: 0` in the unit's section
turns the prompt off.

## Updates

Through Moonraker's update manager (Mainsail/Fluidd), on the `stable`
channel: tagged releases only. After an update that
changes `ifs.py` or `AFC_IFS.py`, restart the Klipper service (not only
`RESTART`: Klipper keeps modules it already loaded).

## Files and license

`ifs.py` is Kiln OS's `klipper/extras/ifs.py` from the fork
DIEHARDave/kiln-os, branch `ifs-switch-sensor`: Kiln OS v1.2.1's module with
more than four channels and `head_sensor` taking a Klipper filament sensor
(both offered to Kiln OS). `AFC_IFS.py` is AFC's IFS unit, the same file as
in zmod_afc_full and afc-kiln (it follows AFC v1.3.0); this repo is its home
until AFC takes it. Everything here is under the GNU GPLv3 (`LICENSE`). The logo
(`docs/logo/make_logo.py`, from LaneTag Hub's) uses Poppins Bold (SIL OFL),
converted to outlines.
