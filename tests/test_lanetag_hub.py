"""Tests of lanetag_hub.py's protocol core (no Klipper needed):
python3 -m unittest discover tests"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import lanetag_hub as lh  # noqa: E402


class Proto(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.p = lh.HubProtocol(self.sent.append)

    def test_request_numbers(self):
        s1 = self.p.request("PING")
        s2 = self.p.request("STATUS")
        self.assertEqual(self.sent, ["!1 PING", "!2 STATUS"])
        self.assertEqual((s1, s2), (1, 2))

    def test_replies_matched_by_seq(self):
        self.p.request("PING")
        self.p.request("MOVE lane=5 d=50")
        self.p.feed("!2 ok id=7 speed=fixed\r\n")
        self.p.feed("!1 ok t=123")
        self.assertEqual(self.p.take_reply(2), ("ok", {"id": 7, "speed": "fixed"}))
        self.assertEqual(self.p.take_reply(1), ("ok", {"t": 123}))
        self.assertIsNone(self.p.take_reply(1))

    def test_error_reply(self):
        self.p.feed('!4 err code=busy msg="unit 2 is moving lane 6"')
        self.assertEqual(self.p.take_reply(4),
                         ("err", {"code": "busy", "msg": "unit 2 is moving lane 6"}))

    def test_events(self):
        seen = []
        self.p.listeners.append(lambda k, f: seen.append(k))
        self.p.feed('@UNIT n=2 type=bmcu lanes=5-8 online=1 caps=feed,pull fw="AMS08 10.50.0.0"')
        self.p.feed("@LANE n=5 unit=2 local=1 caps=feed,pull speed=fixed sensors=present")
        self.p.feed("@LANE n=5 unit=2 state=feed present=1 move=3")
        self.p.feed("@MOVE lane=5 id=3 state=done why=dist")
        self.p.feed("@FAULT code=watchdog")
        self.assertEqual(self.p.units[2]["fw"], "AMS08 10.50.0.0")
        self.assertEqual(self.p.units[2]["lanes"], "5-8")
        lane = self.p.lanes[5]
        self.assertEqual((lane["caps"], lane["state"], lane["present"]),
                         ("feed,pull", "feed", 1))
        self.assertEqual(self.p.moves[3]["why"], "dist")
        self.assertEqual(self.p.faults[-1]["code"], "watchdog")
        self.assertEqual(seen, ["UNIT", "LANE", "LANE", "MOVE", "FAULT"])

    def test_other_lines_ignored(self):
        self.p.feed("F13 ok. FFS_state: 5 silk_state: 27")
        self.p.feed("Z2 ok. software: \"LaneTag Hub\"")
        self.assertEqual((self.p.replies, self.p.lanes), ({}, {}))

    def test_crc(self):
        p = lh.HubProtocol(self.sent.append, use_crc=True)
        p.request("PING")
        line = self.sent[-1]
        body, crc = line.rsplit("*", 1)
        self.assertEqual(int(crc, 16), lh.crc8(body))
        good = "!1 ok t=5"
        p.feed("%s*%02X" % (good, lh.crc8(good)))
        self.assertEqual(p.take_reply(1), ("ok", {"t": 5}))
        p.feed("!2 ok t=5*00")                  # wrong CRC: dropped
        self.assertIsNone(p.take_reply(2))

    def test_crc8_matches_hub(self):
        # The hub's native_test uses the same CRC-8 (poly 0x07, init 0);
        # check value of "123456789" for CRC-8/SMBUS is 0xF4.
        self.assertEqual(lh.crc8("123456789"), 0xF4)

    def test_lane_sensor(self):
        class Hub:
            proto = self.p
        self.p.feed("@LANE n=5 unit=2 state=idle present=1 move=0")
        self.assertTrue(lh.LaneSensor(Hub, 5).get_status()["filament_detected"])
        self.p.feed("@LANE n=5 unit=2 state=idle present=0 move=0")
        self.assertFalse(lh.LaneSensor(Hub, 5).get_status()["filament_detected"])
        self.assertFalse(lh.LaneSensor(Hub, 9).get_status()["filament_detected"])


class LanePos(unittest.TestCase):
    def rig(self, line):
        hub = lh.LaneTagHub.__new__(lh.LaneTagHub)
        hub.proto = lh.HubProtocol(lambda s: None)
        hub.proto.feed("@LANE n=5 unit=2 state=idle present=1 move=0 pos=3000.0")

        def request(req):
            self.assertEqual(req, "STATUS lane=5")
            if line:
                hub.proto.feed(line)
            return {}
        hub.request = request
        return hub

    def test_fresh_pos(self):
        hub = self.rig("@LANE n=5 unit=2 state=idle present=1 move=0 pos=3041.5")
        self.assertEqual(hub.lane_pos(5), 3041.5)

    def test_no_pos_is_none_not_stale(self):
        hub = self.rig("@LANE n=5 unit=2 state=idle present=1 move=0")
        self.assertIsNone(hub.lane_pos(5))



class ReusedMoveId(unittest.TestCase):
    """The hub numbers moves from 1 again after a reset or a new session
    (seen on the T1): an old move's "done" must not end the new one."""

    def rig(self):
        hub = lh.LaneTagHub.__new__(lh.LaneTagHub)
        hub.proto = lh.HubProtocol(lambda s: None)
        hub.connected = True
        hub.move_lanes = {}
        hub.request = lambda line: {"id": 1}
        hub.proto.feed("@MOVE lane=5 id=1 state=done why=fault")
        return hub

    def test_new_move_starts_running(self):
        hub = self.rig()
        mid = hub.move(5, -50)
        self.assertEqual(mid, 1)
        self.assertEqual(hub.proto.moves[1]["state"], "run")

    def test_event_during_request_kept(self):
        hub = self.rig()

        def request(line):        # the move's own event lands before its reply
            hub.proto.feed("@MOVE lane=5 id=1 state=done why=dist")
            return {"id": 1}
        hub.request = request
        hub.move(5, -50)
        self.assertEqual(hub.proto.moves[1]["why"], "dist")


class RawLines(unittest.TestCase):
    def test_kept_only_while_asked(self):
        p = lh.HubProtocol(lambda s: None)
        p.feed("Z92 ok. [unit 2: online 1]")
        self.assertIsNone(p.raw)
        p.raw = []
        p.feed("@LANE n=5 present=1")
        p.feed("Z92 ok. [unit 2: online 1]")
        self.assertEqual(p.raw, ["Z92 ok. [unit 2: online 1]"])
        self.assertEqual(p.lanes[5]["present"], 1)

class PrePull(unittest.TestCase):
    def rig(self, reply="Z94 ok. reply: ff 3d"):
        hub = lh.LaneTagHub.__new__(lh.LaneTagHub)
        hub.proto = lh.HubProtocol(lambda s: None)
        hub.proto.feed("@UNIT n=1 type=ifs lanes=1-4 online=1")
        hub.proto.feed("@UNIT n=2 type=bmcu lanes=5-8 online=1")
        hub.sent = []
        hub.request = lambda line: hub.sent.append(line) or {}
        hub.raw = lambda line, wait=0.6: hub.sent.append(line) or [reply]
        return hub

    def test_bmcu_lane(self):
        hub = self.rig()
        self.assertTrue(hub.prepull(6))
        self.assertEqual(hub.sent, ["STOP lane=6", "Z94 2 S 04 00 09 3F 00 01"])

    def test_ifs_lane_untouched(self):
        hub = self.rig()
        self.assertFalse(hub.prepull(2))
        self.assertEqual(hub.sent, [])

    def test_no_answer_is_an_error(self):
        hub = self.rig(reply="Z94 ok. no reply; raw:")
        with self.assertRaises(lh.HubError):
            hub.prepull(5)

    def test_unit_of(self):
        hub = self.rig()
        self.assertEqual(hub.unit_of(4)["type"], "ifs")
        self.assertEqual(hub.unit_of(8)["type"], "bmcu")
        self.assertIsNone(hub.unit_of(9))



if __name__ == "__main__":
    unittest.main()
