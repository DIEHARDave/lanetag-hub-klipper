"""Tests of hub_lanes.py (lanes the hub doesn't have now, HUB_LANES) with
small fakes of AFC and Klipper: python3 -m unittest discover tests"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import hub_lanes  # noqa: E402
from hub_lanes import LANES_BEGIN, LANES_END, HubLanes  # noqa: E402


def block_text(n, unit="IFS", extra=None):
    out = [LANES_BEGIN + "\n"]
    for i in range(1, n + 1):
        out.append("[AFC_lane lane%d]\nunit: %s:%d\nmap: T%d\n" % (i, unit, i, i - 1))
        if extra and i in extra:
            out.append(extra[i])
        out.append("\n")
    out.append(LANES_END + "\n")
    return "".join(out)


class Config:
    def __init__(self, **opts):
        self.opts = opts

    def getfloat(self, name, default, **kw):
        return self.opts.get(name, default)


class GCode:
    def __init__(self):
        self.raw = []
        self.mux = {}

    def register_mux_command(self, cmd, key, value, func, desc=None):
        self.mux[(cmd, value)] = func

    def respond_raw(self, msg):
        self.raw.append(msg)


class GCmd:
    def __init__(self, **params):
        self.params = params
        self.info = []

    def get_int(self, name, default=None, **kw):
        return int(self.params[name]) if name in self.params else default

    def respond_info(self, msg):
        self.info.append(msg)

    def error(self, msg):
        return RuntimeError(msg)


class Moonraker:
    def __init__(self):
        self.removed = []

    def remove_database_entry(self, ns, key):
        self.removed.append((ns, key))


class Lane:
    def __init__(self, name, slot, maps):
        self.name = name
        self.index = slot
        self.map = list(maps)
        self._sent_lane_data_keys = list(maps)
        self.sent = 0

    def _mapped_keys(self):
        return [m for m in self.map if m != "NONE"]


class Function:
    def in_print(self):
        return False


class AFC:
    def __init__(self, lanes):
        self.lanes = lanes
        self.moonraker = Moonraker()
        self.function = Function()
        self.current_state = "Idle"


class Logger:
    def __init__(self):
        self.lines = []

    def info(self, msg):
        self.lines.append(msg)


class Reactor:
    def __init__(self):
        self.callbacks = []

    def monotonic(self):
        return 0.

    def register_callback(self, cb, when=None):
        self.callbacks.append(cb)


class Printer:
    def __init__(self, config_file):
        self.config_file = config_file
        self.exits = []

    def get_start_args(self):
        return {"config_file": self.config_file}

    def lookup_object(self, name, default=None):
        raise KeyError(name)

    def request_exit(self, what):
        self.exits.append(what)


class Unit:
    def __init__(self, n, config_file="/nonexistent/printer.cfg"):
        self.name = "IFS"
        self.lanes = {"lane%d" % i: Lane("lane%d" % i, i, ["T%d" % (i - 1)])
                      for i in range(1, n + 1)}
        self.afc = AFC(dict(self.lanes))
        self.gcode = GCode()
        self.logger = Logger()
        self.reactor = Reactor()
        self.printer = Printer(config_file)

    def slot_of(self, lane):
        return lane.index

    def send_lane_data(self, lane):
        lane.sent += 1


def attached(unit, count):
    return {name: lane.index <= count for name, lane in unit.lanes.items()}


class RewriteTest(unittest.TestCase):
    def block(self, text):
        return hub_lanes.split_block(text)[1]

    def test_shrink_keeps_own_text(self):
        text = block_text(8, extra={2: "# my lane 2\nspeed: 10\n"})
        new, removed, added = hub_lanes.rewrite_block(self.block(text), "IFS", 4)
        out = "".join(new)
        self.assertEqual(removed, [5, 6, 7, 8])
        self.assertEqual(added, [])
        self.assertIn("# my lane 2\nspeed: 10\n", out)
        self.assertIn("[AFC_lane lane4]", out)
        self.assertNotIn("lane5", out)

    def test_grow_adds_free_maps(self):
        text = block_text(4).replace("map: T3", "map: T4")
        new, removed, added = hub_lanes.rewrite_block(self.block(text), "IFS", 6)
        out = "".join(new)
        self.assertEqual(added, [5, 6])
        # T4 is lane4's now: lane5 gets the next free tool
        self.assertIn("[AFC_lane lane5]\nunit: IFS:5\nmap: T5\n", out)
        self.assertIn("[AFC_lane lane6]\nunit: IFS:6\nmap: T6\n", out)

    def test_other_units_stay(self):
        text = block_text(2, unit="Hub").replace(LANES_END + "\n", "") + \
            "[AFC_lane lane9]\nunit: Box:1\nmap: T8\n\n" + LANES_END + "\n"
        new, removed, added = hub_lanes.rewrite_block(self.block(text), "Hub", 1)
        out = "".join(new)
        self.assertEqual(removed, [2])
        self.assertIn("unit: Box:1", out)

    def test_no_markers(self):
        self.assertIsNone(hub_lanes.split_block("[AFC_lane lane1]\nunit: IFS:1\n"))

    def test_lane_names(self):
        self.assertEqual(hub_lanes.lane_names([7, 5, 6, 8]), "lane5-lane8")
        self.assertEqual(hub_lanes.lane_names([3]), "lane3")


class LiveTest(unittest.TestCase):
    def test_detach_removes_lane_data_and_back(self):
        unit = Unit(8)
        hl = HubLanes(unit, Config(lanes_prompt_delay=0), "AFC_IFS")
        hl.update(attached(unit, 4), 4, 0)
        self.assertEqual(sorted(hl.detached), ["lane5", "lane6", "lane7", "lane8"])
        self.assertEqual([k for _, k in unit.afc.moonraker.removed], ["T4", "T5", "T6", "T7"])
        self.assertEqual(unit.lanes["lane5"]._sent_lane_data_keys, [])
        # Nothing more on the next poll
        hl.update(attached(unit, 4), 4, 1)
        self.assertEqual(len(unit.afc.moonraker.removed), 4)
        hl.update(attached(unit, 8), 8, 2)
        self.assertEqual(hl.detached, set())
        self.assertEqual(unit.lanes["lane5"].sent, 1)
        self.assertEqual(unit.lanes["lane1"].sent, 0)

    def test_tool_claimed_by_attached_lane_stays(self):
        unit = Unit(8)
        unit.lanes["lane2"].map.append("T6")
        hl = HubLanes(unit, Config(lanes_prompt_delay=0), "AFC_IFS")
        hl.update(attached(unit, 4), 4, 0)
        self.assertNotIn("T6", [k for _, k in unit.afc.moonraker.removed])

    def test_unknown_left_alone(self):
        unit = Unit(4)
        hl = HubLanes(unit, Config(), "AFC_IFS")
        hl.update({"lane1": None}, None, 0)
        self.assertEqual(hl.detached, set())


class PromptTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.dir, "AFC"))
        self.cfg = os.path.join(self.dir, "AFC", "AFC_IFS_hub.cfg")
        with open(self.cfg, "w") as f:
            f.write("[AFC_IFS IFS]\nhub: IFS\n\n" + block_text(8) + "# after\n")
        self.now = [1000.]
        self._mono = hub_lanes.time.monotonic
        hub_lanes.time.monotonic = lambda: self.now[0]

    def tearDown(self):
        hub_lanes.time.monotonic = self._mono

    def unit(self):
        unit = Unit(8, os.path.join(self.dir, "printer.cfg"))
        return unit, HubLanes(unit, Config(lanes_prompt_delay=300), "AFC_IFS")

    def test_prompt_after_delay_then_update(self):
        unit, hl = self.unit()
        hl.update(attached(unit, 4), 4, 0)
        self.assertFalse(any("prompt_begin" in m for m in unit.gcode.raw))
        self.now[0] += 301
        hl.update(attached(unit, 4), 4, 0)
        raw = "\n".join(unit.gcode.raw)
        self.assertIn("// action:prompt_begin LaneTag Hub lanes", raw)
        self.assertIn("lane5-lane8 are not on the hub", raw)
        self.assertIn("HUB_LANES UNIT=IFS COUNT=4", raw)
        # Shown once
        n = len(unit.gcode.raw)
        self.now[0] += 10
        hl.update(attached(unit, 4), 4, 0)
        self.assertEqual(len(unit.gcode.raw), n)

        gcmd = GCmd(COUNT=4)
        unit.gcode.mux[("HUB_LANES", "IFS")](gcmd)
        with open(self.cfg) as f:
            text = f.read()
        self.assertIn("[AFC_lane lane4]", text)
        self.assertNotIn("lane5", text)
        self.assertTrue(text.startswith("[AFC_IFS IFS]\nhub: IFS\n\n" + LANES_BEGIN))
        self.assertTrue(text.endswith(LANES_END + "\n# after\n"))
        self.assertTrue(os.path.exists(self.cfg + ".before-hub-lanes"))
        self.assertIn("removed lane5-lane8", gcmd.info[0])
        unit.reactor.callbacks[0](0)
        self.assertEqual(unit.printer.exits, ["restart"])

    def test_dismiss(self):
        unit, hl = self.unit()
        hl.update(attached(unit, 4), 4, 0)
        self.now[0] += 301
        hl.update(attached(unit, 4), 4, 0)
        unit.gcode.mux[("HUB_LANES", "IFS")](GCmd(DISMISS=1))
        self.assertIn("// action:prompt_end", unit.gcode.raw)
        n = len(unit.gcode.raw)
        self.now[0] += 1000
        hl.update(attached(unit, 4), 4, 0)
        self.assertEqual(len(unit.gcode.raw), n)

    def test_count_back_closes_prompt(self):
        unit, hl = self.unit()
        hl.update(attached(unit, 4), 4, 0)
        self.now[0] += 301
        hl.update(attached(unit, 4), 4, 0)
        hl.update(attached(unit, 8), 8, 0)
        self.assertEqual(unit.gcode.raw[-1], "// action:prompt_end")

    def test_no_prompt_while_printing(self):
        unit, hl = self.unit()
        unit.afc.current_state = "Loading"
        hl.update(attached(unit, 4), 4, 0)
        self.now[0] += 301
        hl.update(attached(unit, 4), 4, 0)
        self.assertFalse(any("prompt_begin" in m for m in unit.gcode.raw))

    def test_status_without_count(self):
        unit, hl = self.unit()
        gcmd = GCmd()
        unit.gcode.mux[("HUB_LANES", "IFS")](gcmd)
        self.assertIn("AFC has 8 lanes", gcmd.info[0])
        self.assertIn("AFC_IFS_hub.cfg", gcmd.info[0])



class ZmodApplierTest(PromptTest):
    """Zmod: the backend saves afc_lanes and restarts; no file is touched."""

    def unit(self):
        unit, hl = super().unit()
        applied = self.applied = []

        class Backend:
            def apply_lane_count(self, count):
                applied.append(count)
                return "afc_lanes = %d" % count
        unit.backend = Backend()
        return unit, hl

    def test_prompt_after_delay_then_update(self):
        unit, hl = self.unit()
        hl.update(attached(unit, 4), 4, 0)
        self.now[0] += 301
        hl.update(attached(unit, 4), 4, 0)
        raw = "\n".join(unit.gcode.raw)
        self.assertIn("Update AFC's lane list to 4 lanes and restart Klipper?", raw)
        self.assertIn("HUB_LANES UNIT=IFS COUNT=4", raw)
        with open(self.cfg) as f:
            before = f.read()
        gcmd = GCmd(COUNT=4)
        unit.gcode.mux[("HUB_LANES", "IFS")](gcmd)
        self.assertEqual(self.applied, [4])
        self.assertIn("afc_lanes = 4", gcmd.info[0])
        with open(self.cfg) as f:
            self.assertEqual(f.read(), before)

    def test_status_without_count(self):
        unit, hl = self.unit()
        gcmd = GCmd()
        unit.gcode.mux[("HUB_LANES", "IFS")](gcmd)
        self.assertIn("saves afc_lanes", gcmd.info[0])


def load_afc_ifs():
    """AFC_IFS.py with fakes of the AFC modules it imports."""
    import types
    extras = types.ModuleType("extras")
    extras.__path__ = []
    fakes = {"extras": extras}
    utils = types.ModuleType("extras.AFC_utils")
    utils.ERROR_STR = "{import_lib}: {trace}"
    lane = types.ModuleType("extras.AFC_lane")
    lane.AFCLaneState = type("AFCLaneState", (), {})
    lane.ONLY_LOAD_TYPES, lane.EXCLUDE_TYPES = [], []
    unit = types.ModuleType("extras.AFC_unit")
    unit.afcUnit = type("afcUnit", (), {})
    unit.SENSORLESS_UNITS = []
    fakes.update({"extras.AFC_utils": utils, "extras.AFC_lane": lane,
                  "extras.AFC_unit": unit})
    saved = {k: sys.modules.get(k) for k in fakes}
    sys.modules.update(fakes)
    try:
        import importlib.util
        path = os.path.join(os.path.dirname(__file__), "..", "AFC_IFS.py")
        spec = importlib.util.spec_from_file_location("AFC_IFS_under_test", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


class ZmodSaveSlotCountTest(unittest.TestCase):
    def backend(self, reply, saved, hub_lanes=True):
        mod = load_afc_ifs()
        b = mod.ZmodBackend.__new__(mod.ZmodBackend)
        b.saw_channel_count = False
        b.slot_count = 0
        runs = self.runs = []
        b.zifs = type("Z", (), {"ifs_data": type("D", (), {"lastResponseRaw": reply})()})()
        b.save_variables = type("V", (), {"allVariables": {"afc_lanes": saved}})()

        class Unit:
            def run_later(self, script):
                runs.append(script)

            def lane_for_slot(self, slot):
                return object()
        b.unit = Unit()
        b.unit.hub_lanes = object() if hub_lanes else None
        b.unit.logger = Logger()
        return b

    def test_drop_is_not_saved_with_hub_lanes(self):
        b = self.backend("ok channel_count: 4", 8)
        b.save_slot_count({})
        self.assertEqual(self.runs, [])
        self.assertEqual(b.slot_count, 4)

    def test_drop_saved_without_hub_lanes(self):
        b = self.backend("ok channel_count: 4", 8, hub_lanes=False)
        b.save_slot_count({})
        self.assertEqual(self.runs, ["SAVE_VARIABLE VARIABLE=afc_lanes VALUE=4"])

    def test_rise_is_saved(self):
        b = self.backend("ok channel_count: 12", 8)
        b.save_slot_count({})
        self.assertEqual(self.runs, ["SAVE_VARIABLE VARIABLE=afc_lanes VALUE=12"])

    def test_reported_slots_and_min_lanes(self):
        b = self.backend("ok channel_count: 8", 8)
        self.assertEqual(b.reported_slots(), 8)
        self.assertEqual(b.min_lanes, 4)
        self.assertIsNone(self.backend("ok", 4).reported_slots())


if __name__ == "__main__":
    unittest.main()
