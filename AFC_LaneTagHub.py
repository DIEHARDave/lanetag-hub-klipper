# AFC unit for LaneTag Hub (native protocol) - EXPERIMENTAL
#
# Copyright (C) 2026 DIEHARDave
# This file may be distributed under the terms of the GNU GPLv3 license.
#
# The hub's lanes as an AFC unit, through lanetag_hub.py (the hub's native
# protocol): any mix of units behind the hub (Flashforge IFS, BMCU, ...)
# shows up as AFC lanes. The hub moves filament; this unit decides how far:
#   load:   feed until the toolhead sensor sees filament (stopped at once),
#           then the extruder's tool_stn with the lane feeding alongside,
#           then release the lane (an IFS clamps it) so the extruder pulls
#   unload: AFC's quick pull and cut/tip forming, then the lane pulls back
#           (with the extruder's tool_stn_unload) until the toolhead sensor
#           clears, then unload_length more: past the point where the lanes
#           merge
#   eject:  LANE_UNLOAD pulls eject_length back and releases the lane
# Lane presence comes from the hub; inserts and runouts go to AFC.
#
#   [lanetag_hub]                   # the hub (lanetag_hub.py)
#   serial: /dev/serial/by-id/...
#
#   [AFC_LaneTagHub Hub]
#   hub: Hub                        # AFC's (virtual) hub, as for an IFS
#   lanetag_hub: lanetag_hub        # optional
#   load_length: 1500               # longest feed to the toolhead sensor
#   unload_length: 100              # after the sensor clears: past the merge
#   eject_length: 300
#
#   [AFC_lane lane5]
#   unit: Hub:5                     # hub lane 5

from __future__ import annotations

import os
import traceback
from configparser import Error as error
from typing import Any, Dict, Optional, Tuple, TYPE_CHECKING

if TYPE_CHECKING:
    from configfile import ConfigWrapper
    from extras.AFC_lane import AFCLane

try: from extras.AFC_utils import ERROR_STR
except:
    raise error(f"Error when trying to import AFC_utils.ERROR_STR\n{traceback.format_exc()}")

try: from extras.AFC_lane import AFCLaneState
except:
    raise error(ERROR_STR.format(import_lib="AFC_lane", trace=traceback.format_exc()))

try: from extras.AFC_unit import afcUnit
except:
    raise error(ERROR_STR.format(import_lib="AFC_unit", trace=traceback.format_exc()))

try: import extras.AFC_lane as afc_lane_module
except:
    raise error(ERROR_STR.format(import_lib="AFC_lane", trace=traceback.format_exc()))

try: import extras.AFC_unit as afc_unit_module
except:
    raise error(ERROR_STR.format(import_lib="AFC_unit", trace=traceback.format_exc()))

try: from extras.lanetag_hub import HubError
except:
    raise error(ERROR_STR.format(import_lib="lanetag_hub", trace=traceback.format_exc()))



def load_hub_lanes() -> Any:
    """HubLanes from hub_lanes.py: linked into extras, or next to the real
    AFC_LaneTagHub.py (this file is a link into the plugin)."""
    try:
        from extras.hub_lanes import HubLanes
        return HubLanes
    except Exception:
        pass
    path = os.path.join(os.path.dirname(os.path.realpath(__file__)), "hub_lanes.py")
    if not os.path.exists(path):
        return None
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("hub_lanes", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.HubLanes
    except Exception:
        return None


HUB_TYPE = "LaneTagHub"
MAX_LANES = 16
CONNECT_WAIT = 30.0     # seconds PREP waits for the hub
GRIP_SETTLE = 0.5       # seconds before a lane position after a reach step

# One presence sensor per lane and no AFC lane motor, like the IFS
for _type_list in (afc_lane_module.ONLY_LOAD_TYPES, afc_lane_module.EXCLUDE_TYPES,
                   afc_unit_module.SENSORLESS_UNITS):
    if HUB_TYPE not in _type_list:
        _type_list.append(HUB_TYPE)


class afcLaneTagHub(afcUnit):
    def __init__(self, config: ConfigWrapper):
        super().__init__(config)
        self.type = config.get("type", HUB_TYPE)
        self.stepperless_drive = True
        # The [lanetag_hub] object (the unit's own `hub:` is AFC's hub)
        self.hub_name = config.get("lanetag_hub", "lanetag_hub")
        self.load_length = config.getfloat("load_length", 1500., above=10.)
        self.unload_length = config.getfloat("unload_length", 100., minval=0.)
        self.eject_length = config.getfloat("eject_length", 300., minval=0.)
        self.release_after_load = config.getboolean("release_after_load", True)
        # A unit that stops at the extruder's gears (a BMCU stops on its
        # outlet's pressure): the extruder pulls the strand on to the
        # toolhead sensor, in steps, at most this far.
        self.reach_length = config.getfloat("reach_length", 50., minval=0.)
        self.reach_step = config.getfloat("reach_step", 5., above=0.)
        # mm/s: slow, so the gears bite a blunt tip the unit only pushes
        # lightly (T1: at 25 mm/s they skipped over it, at 2.5 they bit)
        self.reach_speed = config.getfloat("reach_speed", 3., above=0.)
        # The unit as the toolhead sensor's backup: after the reach, a lane
        # whose unit measures it (a BMCU's distance counter) and that
        # followed the extruder at least this share of the reach is in the
        # gears, sensor or not (the load goes on, with a warning). 0 = off.
        self.grip_follow = config.getfloat("grip_follow", 0.6, minval=0., maxval=1.)
        # Power the extruder motor before the lane feed, so its gears hold
        # still: a unit that feeds until it feels pressure (a BMCU) stops at
        # them instead of pushing through free gears and out a hot nozzle.
        self.hold_extruder = config.getboolean("hold_extruder", True)
        # Turn the extruder's motor off after the unload's retracts, so its
        # gears don't hold the rest of the strand against the lane's pull
        self.free_extruder = config.getboolean("free_extruder", True)
        # Unload: put a BMCU lane in its pre-pull mode before the tip forming
        # (it then never pushes the soft tip, it only takes up what the
        # extruder retracts). An IFS lane doesn't push once released.
        self.unload_prepull = config.getboolean("unload_prepull", True)
        # Unload: seconds to wait after the tip forming, before the
        # retracts and the pull (lets the tip set)
        self.unload_cool_time = config.getfloat("unload_cool_time", 0., minval=0.)
        # Unload: when the lane's pull starts: with the extruder's first
        # retract (start), after it (half), or after all retracts (end)
        self.unload_pull_start = config.getchoice(
            "unload_pull_start", {"start": "start", "half": "half", "end": "end"}, "half")
        # HUB_CALIBRATE_LANE: pull step (mm), most it pulls, and how much of
        # the strand to leave in the unit after an unload
        self.calibrate_step = config.getfloat("calibrate_step", 25., above=0.)
        self.calibrate_max = config.getfloat("calibrate_max", 4000., above=0.)
        self.calibrate_keep = config.getfloat("calibrate_keep", 50., minval=0.)
        # Per hub lane: load_length_<n>, unload_length_<n> (from
        # HUB_CALIBRATE_LANE) override the values above for that lane
        self.lane_lengths: Dict[str, float] = {}
        for i in range(1, MAX_LANES + 1):
            for key in ("load_length", "unload_length"):
                v = config.getfloat(f"{key}_{i}", None, minval=0.)
                if v is not None:
                    self.lane_lengths[f"{key}_{i}"] = v
        self.calibrating: Optional[Dict[str, Any]] = None
        self.poll_interval = config.getfloat("poll_interval", 0.5, minval=0.1)
        # Readings a lane must hold before AFC hears of a change
        self.stable_polls = config.getint("stable_polls", 2, minval=1)
        # AFC's runout on an empty lane while printing (the hub's lane sensor)
        self.afc_runout = config.getboolean("afc_runout", True)

        self.link: Any = None             # the [lanetag_hub] object (self.hub is AFC's hub name)
        self.lane_of: Dict[str, int] = {}
        self.seen: Dict[str, bool] = {}
        self.pending: Dict[str, Tuple[bool, int]] = {}
        self.busy = False
        self.logo = "<span class=success--text>LaneTag Hub ready</span>\n"
        self.logo_error = "<span class=error--text>LaneTag Hub not ready</span>\n"
        self.gcode.register_command(
            "HUB_CALIBRATE_LANE", self.cmd_HUB_CALIBRATE_LANE,
            desc="LaneTag Hub: unload a loaded lane and measure its path "
                 "(suggests load_length_<n> / unload_length_<n>)")
        # Lanes of units that are offline or gone (hub_lanes.py): lane_data
        # dropped live, HUB_LANES prompt (lanes_prompt_delay)
        hub_lanes = load_hub_lanes()
        self.hub_lanes: Any = hub_lanes(self, config, "AFC_LaneTagHub") if hub_lanes else None
        self.prepare_varfile(config)

    def prepare_varfile(self, config: ConfigWrapper) -> None:
        """AFC.var.unit, which PREP needs (install-afc.sh normally makes it)."""
        try:
            var = config.getsection("AFC").get("VarFile", None, note_valid=False)
        except Exception:
            var = None
        if not var:
            return
        var = os.path.expanduser(var)
        try:
            os.makedirs(os.path.dirname(var), exist_ok=True)
            if not os.path.exists(f"{var}.unit"):
                with open(f"{var}.unit", "w") as f:
                    f.write("{}")
        except OSError as e:
            self.logger.info(f"AFC_LaneTagHub: {var}: {e}")

    # ---- setup ----

    def handle_connect(self) -> None:
        super().handle_connect()
        self.link = self.printer.lookup_object(self.hub_name, None)
        if self.link is None:
            raise error(f"[AFC_LaneTagHub {self.name}]: no [{self.hub_name}] section "
                        "(lanetag_hub.py) for the hub; set lanetag_hub: if it has another name")
        for lane in self.lanes.values():
            n = getattr(lane, "index", 0)
            if not 1 <= n <= MAX_LANES:
                raise error(f"[{lane.fullname}]: unit must be {self.name}:<hub lane 1-"
                            f"{MAX_LANES}>, e.g. unit: {self.name}:5")
            self.lane_of[lane.name] = n
            # The poll drives the lane sensor; there is no AFC hub sensor
            lane.prep_state = False
            lane._load_state = False
            lane.loaded_to_hub = False

    def handle_ready(self) -> None:
        super().handle_ready()
        self.reactor.register_timer(self.poll_safe,
                                    self.reactor.monotonic() + self.poll_interval)

    def hub_lane(self, lane: AFCLane) -> int:
        return self.lane_of.get(lane.name, getattr(lane, "index", 0))

    def length(self, key: str, n: int) -> float:
        """load_length / unload_length for hub lane n (its own if set)."""
        return self.lane_lengths.get(f"{key}_{n}", getattr(self, key))

    def connected(self) -> bool:
        return bool(self.link is not None and self.link.connected)

    def prepped(self) -> bool:
        return (bool(self.lanes)
                and all(getattr(lane, "_afc_prep_done", False) for lane in self.lanes.values()))

    # ---- presence ----

    def set_presence(self, lane: AFCLane, present: bool) -> None:
        lane.prep_state = present
        lane.loaded_to_hub = present
        lane._load_state = False

    def send_lane_data(self, lane: AFCLane) -> None:
        if self.hub_lanes is not None and self.hub_lanes.is_detached(lane):
            return
        if getattr(self.afc, "moonraker", None) is not None:
            lane.send_lane_data()

    def poll_safe(self, eventtime: float) -> float:
        try:
            return self.poll(eventtime)
        except Exception:
            self.logger.error(f"AFC_LaneTagHub: poll failed\n{traceback.format_exc()}")
            return eventtime + max(self.poll_interval, 5.0)

    def poll(self, eventtime: float) -> float:
        wake = eventtime + self.poll_interval
        if (self.busy
            or not self.connected()
            or not self.prepped()
            or self.afc.current_state not in ("Idle", None)):
            return wake
        for lane in self.lanes.values():
            present = self.link.lane_present(self.hub_lane(lane))
            if present is not None:
                self.poll_lane(lane, present, eventtime)
        if self.hub_lanes is not None:
            self.update_hub_lanes(eventtime)
        return wake

    def online_lanes(self) -> Optional[int]:
        """Highest hub lane of a unit that is online now, None before the
        hub has reported its units."""
        units = getattr(getattr(self.link, "proto", None), "units", None)
        if not units:
            return None
        top = 0
        for f in units.values():
            if not f.get("online"):
                continue
            first, _, last = str(f.get("lanes", "")).partition("-")
            try:
                top = max(top, int(last or first))
            except ValueError:
                continue
        return top

    def update_hub_lanes(self, eventtime: float) -> None:
        count = self.online_lanes()
        if count is None:
            return
        attached = {}
        for lane in self.lanes.values():
            u = self.link.unit_of(self.hub_lane(lane))
            attached[lane.name] = bool(u and u.get("online"))
        self.hub_lanes.update(attached, count or None, eventtime)

    def poll_lane(self, lane: AFCLane, present: bool, eventtime: float) -> None:
        """Debounce a lane reading and hand a change to AFC."""
        seen = self.seen.get(lane.name)
        if seen is None:
            self.seen[lane.name] = present
            self.set_presence(lane, present)
            return
        if present == seen:
            self.pending.pop(lane.name, None)
            return
        value, count = self.pending.get(lane.name, (present, 0))
        count = count + 1 if value == present else 1
        if count < self.stable_polls:
            self.pending[lane.name] = (present, count)
            return
        self.pending.pop(lane.name, None)
        self.seen[lane.name] = present
        self.set_presence(lane, present)
        if (lane.status == AFCLaneState.EJECTING
            and not present):
            lane.status = AFCLaneState.NONE
        try:
            lane.handle_load_runout(eventtime, present)
        except Exception:
            self.logger.error(f"AFC_LaneTagHub: {lane.name} sensor change failed\n"
                              f"{traceback.format_exc()}")

    # ---- PREP ----

    def system_Test(self, cur_lane: AFCLane, delay: float, assignTcmd: bool,
                    enable_movement: bool, gcmd: Any = "callback") -> bool:
        until = self.reactor.monotonic() + CONNECT_WAIT
        while (not self.connected()
               and self.reactor.monotonic() < until):
            self.reactor.pause(self.reactor.monotonic() + 0.5)
        succeeded = self.connected()
        if succeeded:
            msg = self.prep_lane(cur_lane, gcmd)
        else:
            msg = "<span class=error--text>HUB NOT CONNECTED</span>"
        if assignTcmd:
            self.afc.function.TcmdAssign(cur_lane)
        if isinstance(cur_lane.map, tuple):
            cur_lane.map = list(cur_lane.map)
        self.send_lane_data(cur_lane)
        cur_lane.do_enable(False)
        self.logger.info(f"{cur_lane.name} tool cmd: {cur_lane.map_to_string():3} {msg}")
        cur_lane.set_afc_prep_done()
        return succeeded

    def prep_lane(self, cur_lane: AFCLane, gcmd: Any = "callback") -> str:
        present = bool(self.link.lane_present(self.hub_lane(cur_lane)))
        self.seen[cur_lane.name] = present
        self.set_presence(cur_lane, present)
        # In the toolhead: what AFC saved, if the toolhead sensor agrees
        in_head = bool(cur_lane.tool_loaded and cur_lane.get_toolhead_pre_sensor_state())
        if cur_lane.tool_loaded and not in_head:
            cur_lane.set_tool_unloaded(gcmd=gcmd)
        if not (present or in_head):
            if not cur_lane.remember_spool:
                self.afc.spool.clear_values(cur_lane)
            self.lane_not_ready(cur_lane, gcmd=gcmd)
            return "EMPTY READY FOR SPOOL"
        self.lane_loaded(cur_lane, gcmd=gcmd)
        cur_lane.status = AFCLaneState.LOADED
        msg = "<span class=success--text>LOCKED AND LOADED</span>"
        if in_head:
            cur_lane.loaded_to_hub = True
            cur_lane.status = AFCLaneState.TOOLED
            self.afc.spool.set_active_spool(cur_lane.spool_id)
            self.lane_tool_loaded(cur_lane, gcmd=gcmd)
            msg += "<span class=primary--text> in ToolHead</span>"
            self.printer.send_event("afc:tool_loaded", cur_lane)
        return msg

    # ---- moves ----

    def fail(self, lane: AFCLane, msg: str, gcmd: Any) -> bool:
        self.afc.error.handle_lane_failure(lane, msg, pause=self.afc.function.in_print(),
                                           gcmd=gcmd)
        return False

    def unit_load_lane(self, cur_lane: AFCLane, cur_extruder: Any,
                       load_to_gears: bool = False, gcmd: Any = "callback") -> bool:
        """Load a lane into the toolhead (AFC load_sequence's hook)."""
        n = self.hub_lane(cur_lane)
        if not self.connected():
            return self.fail(cur_lane, "LaneTag Hub not connected", gcmd)
        if cur_lane.get_toolhead_pre_sensor_state():
            return self.fail(cur_lane, f"{cur_lane.name}: the toolhead sensor already sees "
                             "filament; unload it first", gcmd)
        self.busy = True
        try:
            if self.hold_extruder:
                self.hold_gears(cur_extruder)
            load_length = self.length("load_length", n)
            mid = self.link.move(n, load_length)
            why = self.link.wait_move(mid, stop_when=cur_lane.get_toolhead_pre_sensor_state,
                                     timeout_s=60. + load_length * 0.2)
            # Stopped short (at the gears): the unit assists from here (a
            # BMCU pushes as the extruder pulls), so no lane feed alongside
            # tool_stn either: a feed that ran out its length would stop
            # the assist and leave the extruder pulling a locked strand.
            assisted = why == "dist" and self.reach_length > 0
            if assisted:
                why = self.reach_sensor(cur_lane, cur_extruder)
            if why not in ("sensor", "grip"):
                return self.fail(cur_lane, f"{cur_lane.name}: no filament at the toolhead "
                                 f"sensor after {load_length:.0f} mm (move ended: "
                                 f"{why}). Check the path, or raise load_length.", gcmd)
            if not load_to_gears:
                # Into the gears and to the nozzle: the extruder's tool_stn,
                # with the lane feeding alongside so it isn't pulled dry.
                stn = getattr(cur_extruder, "tool_stn", 0) or 0
                if stn > 0 and assisted:
                    self.afc.move_e_pos(stn, cur_extruder.tool_load_speed, "tool stn",
                                        wait_tool=True)
                elif stn > 0:
                    mid = self.link.move(n, stn)
                    self.afc.move_e_pos(stn, cur_extruder.tool_load_speed, "tool stn",
                                        wait_tool=True)
                    self.link.wait_move(mid, timeout_s=30. + stn * 0.2)
            if self.release_after_load:
                self.link.release(n)
        except HubError as e:
            return self.fail(cur_lane, f"{cur_lane.name}: load failed: {e}", gcmd)
        finally:
            self.busy = False
        cur_lane.loaded_to_hub = True
        cur_lane.status = AFCLaneState.TOOL_LOADED
        self.afc.save_vars()
        return True

    def reach_sensor(self, cur_lane: AFCLane, cur_extruder: Any) -> str:
        """The lane stopped short of the toolhead sensor (at the gears):
        pull it on with the extruder until the sensor sees it. The unit
        assists (a BMCU feeds as the extruder pulls)."""
        speed = self.reach_speed
        n = self.hub_lane(cur_lane)
        # The unit's position, read after each step: a step counts as
        # followed only if the lane moved about as far (a BMCU's counter can
        # jump when its mode changes; a strand stuck short of the gears,
        # e.g. in a combiner, doesn't move at all)
        prev = self.lane_pos(n) if self.grip_follow > 0 else None
        reads = [prev]
        followed = 0.
        done = 0.
        while done < self.reach_length:
            if cur_lane.get_toolhead_pre_sensor_state():
                return "sensor"
            step = min(self.reach_step, self.reach_length - done)
            self.afc.move_e_pos(step, speed, "reach sensor", wait_tool=True)
            done += step
            if prev is not None:
                self.reactor.pause(self.reactor.monotonic() + GRIP_SETTLE)
                cur = self.lane_pos(n)
                reads.append(cur)
                if cur is not None and 0.5 * step <= abs(cur - prev) <= 2. * step:
                    followed += step
                prev = cur
        if cur_lane.get_toolhead_pre_sensor_state():
            return "sensor"
        why = f"dist, then {done:.0f} mm of extruder"
        if self.grip_follow <= 0 or (prev is None and followed == 0):
            return why
        if followed >= self.grip_follow * done:
            msg = (f"AFC_LaneTagHub: {cur_lane.name}: the toolhead sensor did not see the "
                   f"filament, but the lane followed {followed:.0f} of {done:.0f} mm of "
                   f"extruder: it is in the gears, loading on. Check the toolhead sensor.")
            self.logger.info(msg)
            self.gcode.respond_info(msg)
            return "grip"
        seen = " ".join("-" if r is None else f"{r:.1f}" for r in reads)
        return why + f" (the lane followed {followed:.0f} mm; positions {seen})"

    def hold_gears(self, cur_extruder: Any, on: bool = True) -> None:
        """Enable the extruder's motor (it holds its position), or turn it
        off (its gears turn freely)."""
        name = getattr(cur_extruder, "name", None) or "extruder"
        try:
            self.gcode.run_script_from_command(
                f"SET_STEPPER_ENABLE STEPPER={name} ENABLE={1 if on else 0}")
        except Exception as e:     # a missing stepper name: go on
            self.logger.info(f"AFC_LaneTagHub: could not set {name}: {e}")

    def prepull(self, n: int) -> None:
        """A BMCU lane to its pre-pull mode (see unload_prepull)."""
        try:
            if self.link.prepull(n):
                self.logger.debug(f"AFC_LaneTagHub: hub lane {n}: pre-pull")
        except (HubError, AttributeError) as e:
            self.logger.info(f"AFC_LaneTagHub: hub lane {n}: no pre-pull ({e})")

    def pull_to_inlet(self, n: int) -> float:
        """Pull hub lane n back in calibrate_step steps until its unit's
        inlet sensor reads empty; returns how far (mm)."""
        pulled = 0.
        while pulled < self.calibrate_max:
            if self.link.lane_present_now(n) is False:
                break
            mid = self.link.move(n, -self.calibrate_step)
            self.link.wait_move(mid, timeout_s=30. + self.calibrate_step * 0.2)
            pulled += self.calibrate_step
        return pulled

    cmd_HUB_CALIBRATE_LANE_help = "LaneTag Hub: unload a loaded lane and measure its path"

    def cmd_HUB_CALIBRATE_LANE(self, gcmd: Any) -> None:
        """HUB_CALIBRATE_LANE LANE=<AFC lane>: with the lane loaded to the
        nozzle, run the unload with the lane's pull in calibrate_step steps
        until the unit's inlet sensor clears, then suggest this lane's
        unload_length_<n> and load_length_<n>."""
        name = gcmd.get("LANE")
        lane = self.lanes.get(name)
        if lane is None:
            raise gcmd.error(f"{name} is not a lane of {self.name}")
        if not getattr(lane, "tool_loaded", False):
            raise gcmd.error(f"{name} is not loaded to the toolhead: load it first "
                             f"(its T command), then run this again")
        n = self.hub_lane(lane)
        self.calibrating = {}
        try:
            self.gcode.run_script_from_command(f"TOOL_UNLOAD LANE={name}")
            got = dict(self.calibrating)
        finally:
            self.calibrating = None
        if "pulled" not in got:
            raise gcmd.error(f"{name}: the unload did not finish; nothing measured")
        path = got["retracted"] + got["pulled"]
        stn = got.get("stn", 0.)
        unload = max(0., path - stn - self.calibrate_keep)
        load = unload + 100.
        gcmd.respond_info(
            f"{name} (hub lane {n}): from the nozzle to the unit's inlet sensor about "
            f"{path:.0f} mm ({got['retracted']:.0f} mm of extruder retract, "
            f"{got['pulled']:.0f} mm of lane pull in {self.calibrate_step:.0f} mm steps).\n"
            f"Suggested, in [AFC_LaneTagHub {self.name}]:\n"
            f"  unload_length_{n}: {unload:.0f}   (leaves {self.calibrate_keep:.0f} mm "
            f"past the inlet sensor, after tool_stn {stn:.0f})\n"
            f"  load_length_{n}: {load:.0f}\n"
            f"The end is now at the unit's inlet: push it back in until the unit "
            f"has it (a BMCU: up to its gears; a load feed takes it from there).")

    def lane_pos(self, n: int) -> Optional[float]:
        """The lane's position from its unit (mm), None if it has none."""
        try:
            return self.link.lane_pos(n)
        except (HubError, AttributeError):
            return None

    def unit_unload_lane(self, cur_lane: AFCLane, cur_extruder: Any,
                         gcmd: Any = "callback") -> bool:
        """Unload a lane from the toolhead (AFC unload_sequence's hook).

        1. unload_prepull: a BMCU lane goes to its pre-pull mode (it no longer
           pushes the soft tip, it only takes up what the extruder retracts)
        2. AFC's cut / tip forming, then unload_cool_time
        3. the extruder retracts tool_stn_unload in two parts; the lane's pull
           starts at unload_pull_start (start, half or end)
        4. free_extruder: the extruder's motor lets go of what is left
        5. the pull goes on until the toolhead sensor clears, then
           unload_length more; with a sensor that read empty from the start
           (it can't tell), unload_length in all
        HUB_CALIBRATE_LANE runs this with the pull in steps, to the unit's inlet.
        """
        afc = self.afc
        n = self.hub_lane(cur_lane)
        if not self.connected():
            return self.fail(cur_lane, "LaneTag Hub not connected", gcmd)
        cur_lane.status = AFCLaneState.TOOL_UNLOADING
        load_length = self.length("load_length", n)
        unload_length = self.length("unload_length", n)
        calib = self.calibrating
        self.busy = True
        try:
            if self.unload_prepull:
                self.prepull(n)
            afc.move_e_pos(-2, cur_extruder.tool_unload_speed, "Quick Pull", wait_tool=False)
            afc.do_tool_cut_tip_form(cur_lane, cur_extruder, gcmd=gcmd)
            afc.toolhead.wait_moves()
            if self.unload_cool_time > 0:
                self.reactor.pause(self.reactor.monotonic() + self.unload_cool_time)
            stn = getattr(cur_extruder, "tool_stn_unload", 0) or 0
            sensed = cur_lane.get_toolhead_pre_sensor_state()
            first = stn * 0.5 if stn > 0 else 0.
            # A sensor that reads empty already can't tell when the strand
            # is out (T1: it does with the strand in it): pull unload_length
            # only, never load_length (that would pull it out of the unit).
            pull = load_length if sensed else unload_length
            mid = None
            if calib is None and self.unload_pull_start == "start":
                mid = self.link.move(n, -pull)
            if first:
                afc.move_e_pos(-first, cur_extruder.tool_unload_speed, "STN unload",
                               wait_tool=True)
            if calib is None and self.unload_pull_start == "half":
                mid = self.link.move(n, -pull)
            if stn > 0:
                afc.move_e_pos(-stn, cur_extruder.tool_unload_speed, "STN unload",
                               wait_tool=True)
            if self.free_extruder:
                self.hold_gears(cur_extruder, on=False)
            if calib is not None:
                calib["stn"] = float(getattr(cur_extruder, "tool_stn", 0) or 0)
                calib["retracted"] = first + stn
                calib["pulled"] = self.pull_to_inlet(n)
            else:
                if mid is None:
                    mid = self.link.move(n, -pull)
                why = self.link.wait_move(
                    mid, stop_when=(lambda: not cur_lane.get_toolhead_pre_sensor_state())
                    if sensed else None,
                    timeout_s=60. + pull * 0.2)
                if why != "sensor" and cur_lane.get_toolhead_pre_sensor_state():
                    return self.fail(cur_lane, f"{cur_lane.name}: the toolhead sensor still "
                                     f"sees filament after the pull-back (move ended: {why})",
                                     gcmd)
                if not sensed:
                    self.logger.info(f"AFC_LaneTagHub: {cur_lane.name}: the toolhead sensor "
                                     f"read empty before the pull; pulled unload_length "
                                     f"({unload_length:.0f} mm, move ended: {why}). Check "
                                     f"the toolhead sensor.")
                elif unload_length > 0:
                    mid = self.link.move(n, -unload_length)
                    self.link.wait_move(mid, timeout_s=60. + unload_length * 0.2)
        except HubError as e:
            return self.fail(cur_lane, f"{cur_lane.name}: unload failed: {e}", gcmd)
        finally:
            self.busy = False
        if afc.post_unload_macro is not None:
            self.gcode.run_script_from_command(afc.post_unload_macro)
        cur_lane.set_tool_unloaded(normal_toolchange=True, gcmd=gcmd)
        cur_lane.status = AFCLaneState.LOADED if cur_lane.prep_state else AFCLaneState.NONE
        afc.save_vars()
        return True

    def eject_lane(self, lane: AFCLane, gcmd: Any = "callback") -> None:
        """Pull a lane back eject_length and let go of it."""
        n = self.hub_lane(lane)
        if not self.connected():
            self.afc.error.AFC_error("LaneTag Hub not connected", pause=False, gcmd=gcmd)
            return
        if not self.link.lane_present(n):
            self.logger.info(f"AFC_LaneTagHub: {lane.name} is empty, nothing to eject")
            return
        self.busy = True
        try:
            if self.eject_length > 0:
                mid = self.link.move(n, -self.eject_length)
                self.link.wait_move(mid, timeout_s=60. + self.eject_length * 0.2)
            self.link.release(n)
        except HubError as e:
            self.afc.error.AFC_error(f"{lane.name}: eject failed: {e}", pause=False, gcmd=gcmd)
            return
        finally:
            self.busy = False
        self.gcode.respond_info(f"AFC_LaneTagHub: {lane.name} - pull the filament out of "
                                f"hub lane {n}")

    def lane_unload(self, cur_lane: AFCLane, gcmd: Any = "callback") -> bool:
        self.eject_lane(cur_lane, gcmd=gcmd)
        return True

    def lane_move(self, cur_lane: AFCLane, distance: float, speed_mode: Any) -> None:
        """LANE_MOVE: the hub moves the lane (its own speed)."""
        if not self.connected():
            self.logger.info("LANE_MOVE: LaneTag Hub not connected")
            return
        self.busy = True
        try:
            mid = self.link.move(self.hub_lane(cur_lane), distance)
            why = self.link.wait_move(mid, timeout_s=60. + abs(distance) * 0.2)
            if why != "dist":
                self.logger.info(f"LANE_MOVE {cur_lane.name}: move ended: {why}")
        except HubError as e:
            self.logger.info(f"LANE_MOVE {cur_lane.name}: {e}")
        finally:
            self.busy = False

    def prep_load(self, lane: AFCLane, gcmd: Any = "callback") -> None:
        """The hub loads from its lane itself."""

    def prep_post_load(self, lane: AFCLane, gcmd: Any = "callback") -> None:
        """The hub loads from its lane itself."""

    def get_lane_reset_command(self, lane: AFCLane, dis: float) -> None:
        return None

    # ---- calibration: lengths are set in the unit's config ----

    def calibration_lane_message(self) -> str:
        return ("LaneTag Hub lanes need no AFC calibration: set load_length, "
                "unload_length and eject_length in [AFC_LaneTagHub]")

    def calibrate_lane(self, cur_lane: AFCLane, tol: float,
                       gcmd: Any = "callback") -> Tuple[bool, str, int]:
        return False, self.calibration_lane_message(), 0

    def calibrate_bowden(self, cur_lane: AFCLane, dis: float, tol: float,
                         gcmd: Any = "callback") -> Tuple[bool, str, int]:
        return False, self.calibration_lane_message(), 0

    def calibrate_hub(self, cur_lane: AFCLane, tol: float,
                      gcmd: Any = "callback") -> Tuple[bool, str, int]:
        return False, self.calibration_lane_message(), 0

    def calibrate_td1(self, cur_lane: AFCLane, dis: float, tol: float,
                      gcmd: Any = "callback") -> Tuple[bool, str, int]:
        return False, "TD-1 is not supported on LaneTag Hub lanes", 0

    def select_lane(self, lane: AFCLane, sel_dir: bool = False,
                    disable_selector: bool = False, *,
                    gcmd: Any = "callback") -> Tuple[bool, int]:
        return True, 0

    def return_to_home(self, prep: bool = False, *, gcmd: Any = "callback") -> bool:
        return True

    def check_runout(self, cur_lane: AFCLane) -> bool:
        return (bool(self.afc_runout)
                and cur_lane.name == self.afc.function.get_current_lane()
                and self.afc.function.is_printing()
                and cur_lane.status not in (AFCLaneState.EJECTING, AFCLaneState.CALIBRATING))

    def get_status(self, eventtime: Optional[float] = None) -> Dict[str, Any]:
        st = super().get_status(eventtime)
        st["hub_connected"] = self.connected()
        if self.hub_lanes is not None:
            st["lanes_not_on_hub"] = sorted(self.hub_lanes.detached)
        return st


def load_config_prefix(config: ConfigWrapper) -> afcLaneTagHub:
    return afcLaneTagHub(config)
