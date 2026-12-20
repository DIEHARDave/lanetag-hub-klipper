"""Tests of AFC_LaneTagHub.py against small fakes of AFC and the hub
(no Klipper, no AFC needed): python3 -m unittest discover tests"""
import os
import sys
import types
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, ROOT)

# ---- fakes of the AFC modules the unit imports ----------------------------
extras = types.ModuleType("extras")
extras.__path__ = []
sys.modules["extras"] = extras

utils = types.ModuleType("extras.AFC_utils")
utils.ERROR_STR = "{import_lib}: {trace}"
sys.modules["extras.AFC_utils"] = utils


class AFCLaneState:
    NONE = "None"
    LOADED = "Loaded"
    TOOLED = "Tooled"
    TOOL_LOADED = "Tool Loaded"
    TOOL_UNLOADING = "Tool Unloading"
    EJECTING = "Ejecting"
    CALIBRATING = "Calibrating"


lane_mod = types.ModuleType("extras.AFC_lane")
lane_mod.AFCLaneState = AFCLaneState
lane_mod.ONLY_LOAD_TYPES = []
lane_mod.EXCLUDE_TYPES = []
sys.modules["extras.AFC_lane"] = lane_mod


class afcUnit:
    def __init__(self, config):
        self.printer = config.printer
        self.reactor = config.printer.reactor
        self.afc = config.printer.afc
        self.gcode = config.printer.gcode
        self.logger = config.printer.logger
        self.name = config.name
        self.lanes = {}
        self.events = []
        self.hub = config.get("hub", None)       # AFC's hub name, as AFC_unit reads it
        self.hub_obj = None

    def handle_connect(self):
        # As AFC_unit: the lanes take hub_obj from here; a lost name breaks them
        if self.hub is not None:
            self.hub_obj = self.printer.lookup_object("AFC_hub {}".format(self.hub))

    def handle_ready(self):
        pass

    def get_status(self, eventtime=None):
        return {}

    def lane_loaded(self, lane, force=False, *, gcmd=None):
        self.events.append(("lane_loaded", lane.name))

    def lane_not_ready(self, lane, gcmd=None):
        self.events.append(("lane_not_ready", lane.name))

    def lane_tool_loaded(self, lane, gcmd=None):
        self.events.append(("lane_tool_loaded", lane.name))


unit_mod = types.ModuleType("extras.AFC_unit")
unit_mod.afcUnit = afcUnit
unit_mod.SENSORLESS_UNITS = []
sys.modules["extras.AFC_unit"] = unit_mod

import lanetag_hub  # noqa: E402
sys.modules["extras.lanetag_hub"] = lanetag_hub
import AFC_LaneTagHub as unitmod  # noqa: E402


# ---- the simulated hub, filament path and AFC ------------------------------
class Path:
    """One lane's strand: position in mm past the lane's rest point; the
    toolhead sensor sits at `sensor_at`."""

    def __init__(self, sensor_at=800., gears_at=None):
        self.sensor_at = sensor_at
        self.gears_at = gears_at        # a lane's feed stops here (a BMCU)
        self.pos = {}
        self.dead = False               # the sensor never sees filament (T1)
        self.inlet_at = -1e9            # a lane's unit inlet sensor, as a position
        self.slips = False              # the extruder's gears don't grip

    def sensor(self):
        return not self.dead and any(p >= self.sensor_at for p in self.pos.values())


class FakeHub:
    def __init__(self, path):
        self.path = path
        self.connected = True
        self.present = {5: True, 6: False}
        self.log = []
        self.moves = {}
        self.next_id = 1
        self.refuse = None
        self.measures = False           # the unit reports lane positions (BMCU)
        self.jumps = []                 # counter jumps, one per read

    def prepull(self, n):
        self.log.append(("prepull", n))
        return True

    def lane_present_now(self, n):
        return self.path.pos.get(n, 0.) > self.path.inlet_at

    def lane_pos(self, n):
        if not self.measures:
            return None
        self.offset = getattr(self, "offset", 0.) + (self.jumps.pop(0) if self.jumps else 0.)
        return self.path.pos.get(n, 0.) + self.offset

    def lane_present(self, n):
        return self.present.get(n)

    def move(self, n, d, v=None, timeout_s=None):
        if self.refuse:
            raise lanetag_hub.HubError(self.refuse)
        self.log.append(("move", n, d))
        mid = self.next_id
        self.next_id += 1
        self.moves[mid] = [n, d, 0.]
        return mid

    def wait_move(self, mid, stop_when=None, timeout_s=None, poll_s=0.05):
        n, d, done = self.moves[mid]
        step = 5. if d > 0 else -5.
        while abs(done) < abs(d):
            if stop_when is not None and stop_when():
                self.log.append(("stopped", n, round(done)))
                return "sensor"
            if (step > 0 and self.path.gears_at is not None
                    and self.path.pos.get(n, 0.) >= self.path.gears_at):
                break                   # stopped on pressure at the gears
            done += step
            self.path.pos[n] = self.path.pos.get(n, 0.) + step
        return "dist"

    def stop(self, n=None):
        self.log.append(("stop", n))

    def release(self, n):
        self.log.append(("release", n))


class Lane:
    def __init__(self, name, index, path):
        self.name = name
        self.fullname = "AFC_lane " + name
        self.index = index
        self.path = path
        self.tool_loaded = False
        self.status = AFCLaneState.NONE
        self.prep_state = False
        self._load_state = False
        self.loaded_to_hub = False
        self.map = ("T0",)
        self.remember_spool = True
        self.spool_id = None
        self.runouts = []

    def get_toolhead_pre_sensor_state(self):
        return self.path.sensor()

    def set_tool_unloaded(self, normal_toolchange=False, gcmd=None):
        self.tool_loaded = False

    def handle_load_runout(self, eventtime, present):
        self.runouts.append(present)

    def map_to_string(self):
        return "T0"

    def do_enable(self, on):
        pass

    def set_afc_prep_done(self):
        self._afc_prep_done = True

    def send_lane_data(self):
        pass


class Extruder:
    tool_stn = 40.
    tool_stn_unload = 30.
    tool_load_speed = 25.
    tool_unload_speed = 25.


class AFC:
    def __init__(self, path, lane_no=5):
        self.path = path
        self.lane_no = lane_no
        self.e = []
        self.speeds = []
        self.failures = []
        self.post_unload_macro = None
        self.current_state = "Idle"
        afc = self

        class Err:
            def handle_lane_failure(self, lane, msg, pause=False, gcmd=None):
                afc.failures.append(msg)

            def AFC_error(self, msg, pause=False, gcmd=None):
                afc.failures.append(msg)

        class Fn:
            def in_print(self):
                return False

            def TcmdAssign(self, lane):
                pass

        class Toolhead:
            def wait_moves(self):
                pass

        self.error = Err()
        self.function = Fn()
        self.toolhead = Toolhead()

    def move_e_pos(self, amount, speed, log="", wait_tool=False):
        self.e.append(amount)
        self.speeds.append(speed)
        # the extruder moves the strand of the lane that is in it
        if not self.path.slips:
            self.path.pos[self.lane_no] = self.path.pos.get(self.lane_no, 0.) + amount

    def do_tool_cut_tip_form(self, lane, extruder, gcmd=None):
        self.e.append("cut")

    def save_vars(self):
        pass


class Printer:
    def __init__(self, afc, hub):
        self.afc = afc
        self.scripts = []
        self.objs = {"lanetag_hub": hub, "AFC_hub Hub": types.SimpleNamespace(name="Hub")}
        self.commands = {}
        self.gcode = types.SimpleNamespace(
            respond_info=lambda s: None,
            run_script_from_command=self.scripts.append,
            register_command=lambda name, fn, desc=None: self.commands.__setitem__(name, fn))
        self.logger = types.SimpleNamespace(info=lambda s: None, error=lambda s: None)
        self.pauses = []
        self.reactor = types.SimpleNamespace(monotonic=lambda: 0.,
                                             pause=self.pauses.append,
                                             register_timer=lambda f, t: None)

    def lookup_object(self, name, default=None):
        return self.objs.get(name, default)


class Config:
    def __init__(self, printer, opts=None):
        self.printer = printer
        self.name = "Hub"
        self.opts = opts or {}

    def get(self, k, default=None):
        return self.opts.get(k, default)

    def getfloat(self, k, default=None, **kw):
        v = self.opts.get(k, default)
        return None if v is None else float(v)

    def getchoice(self, k, choices, default=None):
        return choices[self.opts.get(k, default)]

    def getint(self, k, default=None, **kw):
        return int(self.opts.get(k, default))

    def getboolean(self, k, default=None):
        return self.opts.get(k, default)

    def getsection(self, name):
        raise KeyError(name)


def rig(sensor_at=800., opts=None, gears_at=None):
    path = Path(sensor_at, gears_at)
    hub = FakeHub(path)
    afc = AFC(path)
    unit = unitmod.afcLaneTagHub(Config(Printer(afc, hub), dict({"hub": "Hub"}, **(opts or {}))))
    lane = Lane("lane5", 5, path)
    unit.lanes = {"lane5": lane}
    unit.handle_connect()
    return unit, hub, afc, lane, path


class Unit(unittest.TestCase):
    def test_lane_of_offline_unit_leaves_lane_data(self):
        unit, hub, afc, lane, path = rig()
        units = {1: {"lanes": "1-4", "online": 1}, 2: {"lanes": "5-8", "online": 0}}
        hub.proto = types.SimpleNamespace(units=units)
        hub.unit_of = lambda n: next((u for u in units.values()
                                      if int(u["lanes"][0]) <= n <= int(u["lanes"][-1])), None)
        removed = []
        afc.lanes = unit.lanes
        afc.moonraker = types.SimpleNamespace(
            remove_database_entry=lambda ns, key: removed.append(key))
        lane.map = ["T4"]
        self.assertIsNotNone(unit.hub_lanes)
        unit.update_hub_lanes(0.)
        self.assertEqual(removed, ["T4"])
        self.assertEqual(unit.get_status()["lanes_not_on_hub"], ["lane5"])
        sent = []
        lane.send_lane_data = lambda: sent.append(1)
        unit.send_lane_data(lane)                   # detached: not written
        self.assertEqual(sent, [])
        units[2]["online"] = 1
        unit.update_hub_lanes(0.)
        self.assertEqual(sent, [1])
        self.assertEqual(unit.get_status()["lanes_not_on_hub"], [])

    def test_types_registered(self):
        self.assertIn("LaneTagHub", lane_mod.ONLY_LOAD_TYPES)
        self.assertIn("LaneTagHub", unit_mod.SENSORLESS_UNITS)

    def test_bad_lane_number(self):
        path = Path()
        unit = unitmod.afcLaneTagHub(Config(Printer(AFC(path), FakeHub(path))))
        unit.lanes = {"x": Lane("x", 0, path)}
        with self.assertRaises(Exception):
            unit.handle_connect()

    def test_load_to_sensor_then_stn_then_release(self):
        unit, hub, afc, lane, path = rig(sensor_at=800.)
        self.assertTrue(unit.unit_load_lane(lane, Extruder()))
        self.assertEqual(hub.log[0], ("move", 5, 1500.))
        self.assertEqual(hub.log[1], ("stopped", 5, 800))
        self.assertIn(("move", 5, 40.), hub.log)            # lane feeds with tool_stn
        self.assertEqual(afc.e, [40.])
        self.assertEqual(hub.log[-1], ("release", 5))
        self.assertEqual(lane.status, AFCLaneState.TOOL_LOADED)
        self.assertEqual(afc.failures, [])

    def test_load_without_sensor_fails(self):
        unit, hub, afc, lane, path = rig(sensor_at=5000.)
        self.assertFalse(unit.unit_load_lane(lane, Extruder()))
        self.assertIn("no filament at the toolhead", afc.failures[0])
        self.assertEqual(afc.e, [5.] * 10)                  # reach_length, then gives up
        self.assertNotIn(("release", 5), hub.log)

    def test_load_extruder_reaches_sensor(self):
        # The T1 with a BMCU: the feed stops at the gears, 18 mm short of
        # the switch; the extruder pulls it on in 5 mm steps.
        unit, hub, afc, lane, path = rig(sensor_at=818., gears_at=800.)
        self.assertTrue(unit.unit_load_lane(lane, Extruder()))
        self.assertEqual(afc.e[:4], [5., 5., 5., 5.])
        self.assertEqual(afc.e[4:], [40.])                  # then tool_stn
        self.assertNotIn(("move", 5, 40.), hub.log)         # the unit assists, no feed
        self.assertEqual(hub.log[-1], ("release", 5))
        self.assertEqual(afc.failures, [])

    def dead_sensor_rig(self, measures=True, opts=None):
        unit, hub, afc, lane, path = rig(sensor_at=818., gears_at=800., opts=opts)
        path.dead = True
        hub.measures = measures
        return unit, hub, afc, lane, path

    def test_unit_backs_up_a_dead_sensor(self):
        # T1: the switch reads empty with the strand in it; the BMCU's
        # counter followed the extruder, so the strand is in the gears
        unit, hub, afc, lane, path = self.dead_sensor_rig()
        self.assertTrue(unit.unit_load_lane(lane, Extruder()))
        self.assertEqual(afc.e, [5.] * 10 + [40.])
        self.assertEqual(hub.log[-1], ("release", 5))
        self.assertEqual(afc.failures, [])

    def test_backup_needs_the_lane_to_follow(self):
        unit, hub, afc, lane, path = self.dead_sensor_rig()
        path.slips = True                   # the gears never bite
        self.assertFalse(unit.unit_load_lane(lane, Extruder()))
        self.assertIn("followed 0 mm", afc.failures[0])
        self.assertNotIn(40., afc.e)        # no tool_stn

    def test_counter_jump_is_no_grip(self):
        # T1: the strand stuck in a combiner short of the gears; the BMCU's
        # counter jumped 357 mm once
        unit, hub, afc, lane, path = self.dead_sensor_rig()
        path.slips = True
        hub.jumps = [0., 357.]
        self.assertFalse(unit.unit_load_lane(lane, Extruder()))
        self.assertIn("followed 0 mm", afc.failures[0])

    def test_one_jump_among_followed_steps(self):
        unit, hub, afc, lane, path = self.dead_sensor_rig()
        hub.jumps = [0., 0., 0., 357.]
        self.assertTrue(unit.unit_load_lane(lane, Extruder()))

    def test_backup_needs_a_measuring_unit(self):
        unit, hub, afc, lane, path = self.dead_sensor_rig(measures=False)
        self.assertFalse(unit.unit_load_lane(lane, Extruder()))
        self.assertNotIn("followed", afc.failures[0])

    def test_backup_off(self):
        unit, hub, afc, lane, path = self.dead_sensor_rig(opts={"grip_follow": 0.})
        self.assertFalse(unit.unit_load_lane(lane, Extruder()))

    def test_extruder_held_before_the_feed(self):
        unit, hub, afc, lane, path = rig()
        hub.log.append("start")
        printer = unit.printer
        orig = hub.move

        def move(n, d, v=None, timeout_s=None):
            hub.log.append(("scripts", list(printer.scripts)))
            return orig(n, d, v, timeout_s)
        hub.move = move
        self.assertTrue(unit.unit_load_lane(lane, Extruder()))
        first = [e for e in hub.log if e and e[0] == "scripts"][0]
        self.assertEqual(first[1], ["SET_STEPPER_ENABLE STEPPER=extruder ENABLE=1"])

    def test_hold_extruder_off(self):
        unit, hub, afc, lane, path = rig(opts={"hold_extruder": False})
        self.assertTrue(unit.unit_load_lane(lane, Extruder()))
        self.assertEqual(unit.printer.scripts, [])

    def test_reach_is_slow(self):
        unit, hub, afc, lane, path = rig(sensor_at=818., gears_at=800.)
        self.assertTrue(unit.unit_load_lane(lane, Extruder()))
        self.assertEqual(afc.speeds[:4], [3.] * 4)          # the reach
        self.assertEqual(afc.speeds[4:], [25.])             # tool_stn

    def test_reach_off(self):
        unit, hub, afc, lane, path = rig(sensor_at=818., gears_at=800.,
                                         opts={"reach_length": 0.})
        self.assertFalse(unit.unit_load_lane(lane, Extruder()))
        self.assertEqual(afc.e, [])

    def test_load_refused_when_toolhead_full(self):
        unit, hub, afc, lane, path = rig()
        path.pos[6] = 900.                                  # another strand in it
        self.assertFalse(unit.unit_load_lane(lane, Extruder()))
        self.assertEqual(hub.log, [])

    def test_load_to_gears_skips_stn(self):
        unit, hub, afc, lane, path = rig()
        self.assertTrue(unit.unit_load_lane(lane, Extruder(), load_to_gears=True))
        self.assertEqual(afc.e, [])

    def test_keeps_afc_hub(self):
        # The unit's own `hub:` (AFC's hub) must survive: AFC's lanes read hub_obj
        unit, hub, afc, lane, path = rig()
        self.assertEqual(unit.hub, "Hub")
        self.assertIsNotNone(unit.hub_obj)
        self.assertEqual(unit.hub_obj.name, "Hub")

    def test_hub_error_is_a_lane_failure(self):
        unit, hub, afc, lane, path = rig()
        hub.refuse = "MOVE: empty no filament in lane 5"
        self.assertFalse(unit.unit_load_lane(lane, Extruder()))
        self.assertIn("empty", afc.failures[0])
        self.assertFalse(unit.busy)

    def test_unload_pulls_late_then_frees_the_extruder(self):
        unit, hub, afc, lane, path = rig(opts={"unload_length": 120})
        unit.unit_load_lane(lane, Extruder())
        hub.log.clear()
        afc.e.clear()
        unit.printer.scripts.clear()
        lane.tool_loaded = True
        seen = []
        orig = afc.move_e_pos

        def move_e_pos(amount, speed, log="", wait_tool=False):
            seen.append((amount, len([e for e in hub.log if e[0] == "move"])))
            orig(amount, speed, log, wait_tool)
        afc.move_e_pos = move_e_pos
        self.assertTrue(unit.unit_unload_lane(lane, Extruder()))
        self.assertEqual(seen[0], (-2, 0))                  # quick pull: no lane move yet
        self.assertEqual(seen[1:], [(-15., 0), (-30., 1)])  # its own retract, then with the lane
        self.assertEqual(hub.log[1], ("move", 5, -1500.))
        self.assertEqual(unit.printer.scripts,
                         ["SET_STEPPER_ENABLE STEPPER=extruder ENABLE=0"])

    def test_unload_with_a_dead_sensor_pulls_unload_length(self):
        # T1: the sensor reads empty with the strand in it; a stop on it
        # would catch the BMCU as its pull starts, and load_length would
        # pull the strand out of the unit
        unit, hub, afc, lane, path = rig(opts={"unload_length": 120})
        unit.unit_load_lane(lane, Extruder())
        path.dead = True
        hub.log.clear()
        lane.tool_loaded = True
        lane.prep_state = True
        self.assertTrue(unit.unit_unload_lane(lane, Extruder()))
        moves = [e for e in hub.log if e[0] == "move"]
        self.assertEqual(moves, [("move", 5, -120.)])
        self.assertNotIn("stopped", [e[0] for e in hub.log])
        self.assertFalse(lane.tool_loaded)

    def unloaded(self, opts=None):
        unit, hub, afc, lane, path = rig(opts=dict({"unload_length": 120}, **(opts or {})))
        unit.unit_load_lane(lane, Extruder())
        hub.log.clear()
        afc.e.clear()
        lane.tool_loaded = True
        seen = []
        orig = afc.move_e_pos

        def move_e_pos(amount, speed, log="", wait_tool=False):
            seen.append((amount, len([e for e in hub.log if e[0] == "move"])))
            orig(amount, speed, log, wait_tool)
        afc.move_e_pos = move_e_pos
        self.assertTrue(unit.unit_unload_lane(lane, Extruder()))
        return unit, hub, afc, seen

    def test_prepull_before_the_tip_forming(self):
        unit, hub, afc, seen = self.unloaded()
        self.assertEqual(hub.log[0], ("prepull", 5))
        unit, hub, afc, seen = self.unloaded({"unload_prepull": False})
        self.assertNotIn(("prepull", 5), hub.log)

    def test_pull_start_choices(self):
        # (amount, lane moves started before it)
        self.assertEqual(self.unloaded({"unload_pull_start": "start"})[3][1:],
                         [(-15., 1), (-30., 1)])
        self.assertEqual(self.unloaded({"unload_pull_start": "half"})[3][1:],
                         [(-15., 0), (-30., 1)])
        self.assertEqual(self.unloaded({"unload_pull_start": "end"})[3][1:],
                         [(-15., 0), (-30., 0)])

    def test_cool_time(self):
        unit, hub, afc, seen = self.unloaded({"unload_cool_time": 4.})
        self.assertEqual(unit.printer.pauses, [4.])
        unit, hub, afc, seen = self.unloaded()
        self.assertEqual(unit.printer.pauses, [])

    def test_lane_lengths(self):
        unit, hub, afc, lane, path = rig(opts={"load_length_5": 900, "unload_length_5": 70,
                                               "unload_length": 120})
        unit.unit_load_lane(lane, Extruder())
        self.assertEqual(hub.log[0], ("move", 5, 900.))
        hub.log.clear()
        lane.tool_loaded = True
        unit.unit_unload_lane(lane, Extruder())
        self.assertEqual([e for e in hub.log if e[0] == "move"][-1], ("move", 5, -70.))

    def test_calibrate_lane(self):
        unit, hub, afc, lane, path = rig()
        unit.unit_load_lane(lane, Extruder())
        lane.tool_loaded = True
        at = path.pos[5]
        path.inlet_at = at - 1300.          # the unit's inlet sensor
        printer = unit.printer
        printer.gcode.run_script_from_command = (
            lambda s: unit.unit_unload_lane(lane, Extruder()) if s == "TOOL_UNLOAD LANE=lane5"
            else None)
        out = []
        gcmd = types.SimpleNamespace(get=lambda k, d=None: "lane5", respond_info=out.append,
                                     error=Exception)
        printer.commands["HUB_CALIBRATE_LANE"](gcmd)
        # 45 mm of extruder retract (tool_stn_unload 30 * 1.5), then 25 mm steps
        # until the inlet clears: 1255 + 45 = 1300 + a part step
        self.assertIn("about 1320 mm", out[0])
        self.assertIn("unload_length_5: 1230", out[0])    # 1320 - tool_stn 40 - keep 50
        self.assertIn("load_length_5: 1330", out[0])
        self.assertIsNone(unit.calibrating)
        moves = [e for e in hub.log if e[0] == "move" and e[2] < 0]
        self.assertTrue(moves and all(m[2] == -25. for m in moves))

    def test_calibrate_needs_a_loaded_lane(self):
        unit, hub, afc, lane, path = rig()
        lane.tool_loaded = False
        gcmd = types.SimpleNamespace(get=lambda k, d=None: "lane5", respond_info=print,
                                     error=Exception)
        with self.assertRaises(Exception):
            unit.printer.commands["HUB_CALIBRATE_LANE"](gcmd)

    def test_unload_pulls_until_clear_then_unload_length(self):
        unit, hub, afc, lane, path = rig(opts={"unload_length": 120})
        unit.unit_load_lane(lane, Extruder())
        hub.log.clear()
        afc.e.clear()
        lane.tool_loaded = True
        lane.prep_state = True
        self.assertTrue(unit.unit_unload_lane(lane, Extruder()))
        self.assertEqual(afc.e[:3], [-2, "cut", -15.])     # quick pull, cut, stn/2
        self.assertEqual(hub.log[0], ("prepull", 5))
        self.assertEqual(hub.log[1], ("move", 5, -1500.))
        self.assertEqual(hub.log[2][0], "stopped")         # sensor cleared
        self.assertEqual(hub.log[3], ("move", 5, -120.))
        self.assertFalse(path.sensor())
        self.assertFalse(lane.tool_loaded)
        self.assertEqual(lane.status, AFCLaneState.LOADED)

    def test_eject(self):
        unit, hub, afc, lane, path = rig(opts={"eject_length": 250})
        unit.eject_lane(lane)
        self.assertEqual(hub.log, [("move", 5, -250.), ("release", 5)])
        hub.log.clear()
        hub.present[5] = False
        unit.eject_lane(lane)
        self.assertEqual(hub.log, [])                       # empty: nothing to do

    def test_presence_debounced_to_afc(self):
        unit, hub, afc, lane, path = rig()
        lane._afc_prep_done = True
        unit.poll(0.)                                       # first reading: no event
        self.assertEqual(lane.runouts, [])
        self.assertTrue(lane.prep_state)
        hub.present[5] = False
        unit.poll(0.)
        self.assertEqual(lane.runouts, [])                  # one reading: not yet
        unit.poll(0.)
        self.assertEqual(lane.runouts, [False])             # stable_polls 2
        self.assertFalse(lane.prep_state)

    def test_poll_waits_while_busy_or_disconnected(self):
        unit, hub, afc, lane, path = rig()
        lane._afc_prep_done = True
        unit.poll(0.)
        hub.present[5] = False
        unit.busy = True
        unit.poll(0.)
        unit.poll(0.)
        self.assertEqual(lane.runouts, [])
        unit.busy = False
        hub.connected = False
        unit.poll(0.)
        unit.poll(0.)
        self.assertEqual(lane.runouts, [])

    def test_prep(self):
        unit, hub, afc, lane, path = rig()
        self.assertTrue(unit.system_Test(lane, 0, False, False))
        self.assertIn(("lane_loaded", "lane5"), unit.events)
        self.assertEqual(lane.status, AFCLaneState.LOADED)
        hub.present[5] = False
        lane2 = Lane("lane5", 5, path)
        unit.lanes = {"lane5": lane2}
        unit.system_Test(lane2, 0, False, False)
        self.assertIn(("lane_not_ready", "lane5"), unit.events)


if __name__ == "__main__":
    unittest.main()
