# Tuning AFC_LaneTagHub

How a load and an unload run with `[AFC_LaneTagHub]`, the settings that
change each step, and what to change when something goes wrong. Every
setting is in `config/AFC_LaneTagHub.cfg`, commented out at its default.
Change it in `[AFC_LaneTagHub <name>]`, then restart Klipper (a firmware
restart is not enough: Klipper keeps the module it loaded).

The hub drives two kinds of units, and they behave differently:

| | IFS | BMCU |
|---|---|---|
| Feeds until | its length runs out | its outlet feels pressure (the extruder's gears) |
| Distance counter | none | yes, read by the hub |
| Gearbox when idle | lets go once released | locks the strand (does not turn by hand) |
| While printing | released, free | assists ("in use", blue light) |
| Takes a strand in by itself | yes | no: push it to the gears, a feed takes it |

## Load

1. `hold_extruder`: the extruder's motor is powered, so its gears hold still.
2. The lane feeds, at most `load_length` (or `load_length_<n>`), until the
   toolhead sensor sees filament.
3. A unit that stopped short at the gears (a BMCU) holds the tip against
   them. The extruder pulls it on: `reach_step` steps at `reach_speed`, at
   most `reach_length`, until the sensor sees it.
4. `grip_follow`: if the sensor still sees nothing, but the lane followed
   the extruder step by step, the strand is in the gears and the load goes
   on (with a warning to check the sensor).
5. The extruder's `tool_stn` to the nozzle, then `release_after_load`.

## Unload

1. `unload_prepull`: a BMCU lane goes to pre-pull: it stops pushing and only
   takes up what the extruder retracts.
2. AFC's cut or tip forming, then `unload_cool_time`.
3. The extruder retracts `tool_stn_unload` in two parts (half, then all);
   the lane's pull starts at `unload_pull_start` (`start`, `half`, `end`).
4. `free_extruder`: the extruder's motor lets go of what is left.
5. The pull goes on until the toolhead sensor clears, then `unload_length`
   (or `unload_length_<n>`) more. A sensor that already read empty can't
   tell, so the pull is `unload_length` in all.

## Calibrating a lane's lengths

Load the lane to the nozzle (its `T` command), then:

```
HUB_CALIBRATE_LANE LANE=lane5
```

It runs the unload, with the lane's pull in `calibrate_step` steps until
the unit's inlet sensor reads empty, and prints the path length and the
suggested `unload_length_<n>` and `load_length_<n>` for that lane. The
suggested unload leaves `calibrate_keep` mm of strand in the unit past its
inlet sensor. The strand ends at the unit's inlet: push it back in (a BMCU:
up to its gears) before the next load.

Do it once per lane after changing tubes or the merge point. A merge point
far from the toolhead (a combiner on a long tube) needs the tip pulled past
it: check that `unload_length_<n>` does that, and if not, the tube from the
merge point to the unit is too short for that lane.

## Symptoms

| What you see | Why | Change |
|---|---|---|
| A load pushes plastic out of the nozzle before the extruder's own purge | the extruder's gears turned freely and the unit pushed through them | `hold_extruder: True` |
| The strand reaches the extruder, the extruder turns, but it never takes the strand | the gears skip over a blunt tip at speed | lower `reach_speed` (2-3 mm/s); cut the tip square |
| The load fails with "no filament at the toolhead sensor", but the strand is in the extruder | the toolhead sensor does not see it (a worn or misplaced switch) | replace or move the sensor; meanwhile `grip_follow` (BMCU lanes) lets the load finish |
| A load reports success with nothing in the extruder | an older version's grip check took a counter jump for movement | update; the check is per step now |
| A load fails at once after the strand stuck at a tube joint | the unit stopped on pressure at the joint, not at the gears | fix the joint (a smooth combiner, tubes cut square and pushed fully in) |
| After an unload the strand is still in the extruder | the extruder's gears held it, or the lane pulled before the extruder had freed the tip | `free_extruder: True`; `unload_pull_start: half` or `end` |
| The lane pulls before the extruder has done its unload | the pull starts too early | `unload_pull_start: end` |
| The tip has a bulge that won't go back through the tube | the unit pushed the soft tip, or the tip forming left a blob | `unload_prepull: True`; `unload_cool_time: 3-5`; tune AFC's tip forming for that filament |
| An unload pulls the strand out of the unit | `unload_length` too long for that lane | `HUB_CALIBRATE_LANE`, then `unload_length_<n>` |
| A load runs out of length short of the toolhead | `load_length` too short for that lane | `HUB_CALIBRATE_LANE`, then `load_length_<n>` |
| The next lane can't load: the last one is still in the combiner | `unload_length` too short to clear the merge point | raise `unload_length_<n>` (staying under the calibrated path) |
| BMCU light red, the lane won't feed and can't be pushed in | the channel is held ("stop in use") or the BMCU's jam lock is on | a hub feed or pull (`HUB_MOVE LANE=<n> D=...`) clears the hold; the jam lock clears when its inlet reads empty; if neither, power-cycle the BMCU |
| BMCU: a pushed-in strand is not taken in | this firmware has no auto-load | push it to the gears; the load's feed takes it |

## Looking at a unit

`HUB_STATUS` shows each lane. For a BMCU, `HUB_RAW LINE=Z92` shows what the
BMCU itself reports (`use 0` idle, `2` feeding or pulling, `4` in use;
`assist 1 load` or `print` when the hub is assisting; `distance_mm`, its
counter). These work while Klipper runs, so the motors stay on.
