# LaneTag Hub, native protocol: the hub's lanes in Klipper.
#
# Talks the hub's native protocol (lanetag-hub docs/native-protocol.md) on
# the hub's USB port: a session with a watchdog, the hub's units and lanes
# with their capabilities, moves, stops and events. Gives Klipper:
#   HUB_STATUS, HUB_MOVE, HUB_STOP, HUB_SELECT, HUB_RESET, HUB_SEND
#   a filament sensor object per lane ("filament_switch_sensor hub_lane5")
#   printer.lanetag_hub status for Moonraker and screens
# The IFS command set keeps working on the same port (ifs.py may share it
# only if it isn't open at the same time: use one or the other).
#
# Copyright (C) 2026 DIEHARDave
# This file may be distributed under the terms of the GNU GPLv3 license.

import logging
import os
import re
import termios

PROTO = 1
# The speeds this system's termios has (USB CDC ignores the speed anyway).
BAUDS = {b: getattr(termios, "B%d" % b) for b in (115200, 230400, 460800, 921600)
         if hasattr(termios, "B%d" % b)}
RECONNECT_S = 3.0


class HubError(Exception):
    pass


def _value(text):
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.fullmatch(r"-?\d+\.\d*", text):
        return float(text)
    return text


def parse_fields(text):
    """'a=1 b="x y" c=feed' -> {'a': 1, 'b': 'x y', 'c': 'feed'}"""
    out = {}
    for m in re.finditer(r'(\w+)=("([^"]*)"|\S*)', text):
        out[m.group(1)] = m.group(3) if m.group(3) is not None else _value(m.group(2))
    return out


def crc8(text):
    c = 0
    for b in text.encode("ascii", "replace"):
        c ^= b
        for _ in range(8):
            c = ((c << 1) ^ 0x07) & 0xFF if c & 0x80 else (c << 1) & 0xFF
    return c


class HubProtocol:
    """The native protocol without Klipper: build requests, take lines in,
    keep the hub's units and lanes. `write(line)` sends one line."""

    def __init__(self, write, use_crc=False):
        self.write = write
        self.use_crc = use_crc
        self.seq = 0
        self.replies = {}           # seq -> ('ok'|'err', fields)
        self.units = {}             # n -> fields of @UNIT
        self.lanes = {}             # n -> merged fields of @LANE
        self.moves = {}             # move id -> fields of its last @MOVE
        self.faults = []            # recent @FAULT fields
        self.hello = {}
        self.listeners = []         # f(kind, fields) per event
        self.raw = None             # a list: other lines (IFS, Z replies) kept

    def request(self, line):
        """Send '!<seq> <line>' and return the seq to wait for."""
        self.seq = (self.seq + 1) % 65536
        text = "!%d %s" % (self.seq, line)
        if self.use_crc:
            text += "*%02X" % crc8(text)
        self.replies.pop(self.seq, None)
        self.write(text)
        return self.seq

    def feed(self, line):
        line = line.strip()
        if not line:
            return
        star = line.rfind("*")
        if star > 0 and len(line) - star == 3:
            try:
                want = int(line[star + 1:], 16)
            except ValueError:
                want = None
            if want is not None:
                if crc8(line[:star]) != want:
                    logging.warning("lanetag_hub: bad CRC: %s", line)
                    return
                line = line[:star]
        if line.startswith("!"):
            m = re.match(r"!(\d+|-) (ok|err)\s*(.*)", line)
            if not m or m.group(1) == "-":
                logging.warning("lanetag_hub: %s", line)
                return
            self.replies[int(m.group(1))] = (m.group(2), parse_fields(m.group(3)))
        elif line.startswith("@"):
            kind, _, rest = line[1:].partition(" ")
            self._event(kind, parse_fields(rest))
        elif self.raw is not None:  # an IFS / Z reply (HUB_RAW)
            self.raw.append(line)
        # else: IFS / Z replies to someone else, ignored

    def _event(self, kind, f):
        if kind == "UNIT" and "n" in f:
            self.units[f["n"]] = f
        elif kind == "LANE" and "n" in f:
            self.lanes.setdefault(f["n"], {}).update(f)
        elif kind == "MOVE" and "id" in f:
            self.moves[f["id"]] = f
        elif kind == "FAULT":
            self.faults = (self.faults + [f])[-10:]
        for listener in self.listeners:
            listener(kind, f)

    def take_reply(self, seq):
        return self.replies.pop(seq, None)


class LaneSensor:
    """A lane's presence as a filament sensor (get_status like Klipper's
    filament_switch_sensor)."""

    def __init__(self, hub, lane):
        self.hub = hub
        self.lane = lane

    def get_status(self, eventtime=None):
        f = self.hub.proto.lanes.get(self.lane, {})
        return {"filament_detected": bool(f.get("present", 0)),
                "enabled": True}


class LaneTagHub:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.name = config.get_name()
        self.serial_port = config.get("serial")
        self.baud = config.getint("baud", 115200)
        if self.baud not in BAUDS:
            raise config.error("lanetag_hub: baud %d not supported" % self.baud)
        self.watchdog_ms = config.getint("watchdog_ms", 2000, minval=200,
                                         maxval=10000)
        self.reply_timeout = config.getfloat("reply_timeout", 2.0, above=0.)
        self.make_sensors = config.getboolean("lane_sensors", True)
        self.use_crc = config.getboolean("crc", False)

        self.fd = None
        self.fd_handle = None
        self.rx_buf = b""
        self.rx_event = None
        self.connected = False
        self.ping_timer = None
        self.retry_timer = None
        self.sensors = {}
        self.move_lanes = {}        # move id -> lane
        self.proto = HubProtocol(self._write, self.use_crc)
        self.proto.listeners.append(self._on_event)

        self.printer.register_event_handler("klippy:connect", self._connect)
        self.printer.register_event_handler("klippy:shutdown", self._shutdown)
        self.printer.register_event_handler("klippy:disconnect", self._disconnect)

        gcode = self.printer.lookup_object("gcode")
        gcode.register_command("HUB_STATUS", self.cmd_HUB_STATUS,
                               desc="LaneTag Hub: units and lanes")
        gcode.register_command("HUB_MOVE", self.cmd_HUB_MOVE,
                               desc="LaneTag Hub: move a lane (D>0 feed, D<0 pull)")
        gcode.register_command("HUB_STOP", self.cmd_HUB_STOP,
                               desc="LaneTag Hub: stop a lane's unit, or all")
        gcode.register_command("HUB_SELECT", self.cmd_HUB_SELECT,
                               desc="LaneTag Hub: select a lane")
        gcode.register_command("HUB_RELEASE", self.cmd_HUB_RELEASE,
                               desc="LaneTag Hub: unclamp a lane (IFS)")
        gcode.register_command("HUB_RESET", self.cmd_HUB_RESET,
                               desc="LaneTag Hub: clear unit faults")
        gcode.register_command("HUB_SEND", self.cmd_HUB_SEND,
                               desc="LaneTag Hub: send one native request")
        gcode.register_command("HUB_RAW", self.cmd_HUB_RAW,
                               desc="LaneTag Hub: send one IFS or Z line (Z92, Z94...) "
                                    "and show the reply")

    # ---- link ----

    def _open(self):
        fd = os.open(self.serial_port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            attrs = termios.tcgetattr(fd)
            attrs[0] = 0
            attrs[1] = 0
            attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            attrs[3] = 0
            attrs[4] = attrs[5] = BAUDS[self.baud]
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
            termios.tcflush(fd, termios.TCIOFLUSH)
        except termios.error:
            pass
        self.fd = fd
        self.fd_handle = self.reactor.register_fd(fd, self._handle_read)

    def _close(self):
        if self.ping_timer is not None:
            self.reactor.unregister_timer(self.ping_timer)
            self.ping_timer = None
        if self.fd_handle is not None:
            self.reactor.unregister_fd(self.fd_handle)
            self.fd_handle = None
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        self.connected = False

    def _handle_read(self, eventtime):
        try:
            data = os.read(self.fd, 4096)
        except BlockingIOError:
            return
        except OSError as e:
            self._drop("read: %s" % (e,))
            return
        if not data:
            self._drop("end of file")
            return
        self.rx_buf += data
        *lines, self.rx_buf = self.rx_buf.split(b"\n")
        for line in lines:
            self.proto.feed(line.decode("ascii", "replace"))
        if self.rx_event is not None:
            ev, self.rx_event = self.rx_event, None
            ev.complete(True)

    def _write(self, line):
        if self.fd is None:
            raise HubError("hub not connected")
        logging.debug("lanetag_hub: -> %s", line)
        try:
            os.write(self.fd, (line + "\n").encode("ascii"))
        except OSError as e:
            self._drop("write: %s" % (e,))
            raise HubError("write failed: %s" % (e,))

    def _wait_reply(self, seq, timeout=None):
        end = self.reactor.monotonic() + (timeout or self.reply_timeout)
        while True:
            r = self.proto.take_reply(seq)
            if r is not None:
                return r
            if self.reactor.monotonic() >= end:
                raise HubError("no reply to request %d" % seq)
            self.rx_event = self.reactor.completion()
            self.rx_event.wait(end)
            self.rx_event = None

    def request(self, line, timeout=None):
        """One native request; returns the ok fields, raises on err."""
        seq = self.proto.request(line)
        kind, fields = self._wait_reply(seq, timeout)
        if kind != "ok":
            raise HubError("%s: %s %s" % (line.split()[0], fields.get("code", "?"),
                                          fields.get("msg", "")))
        return fields

    # ---- API for other modules (AFC_LaneTagHub) ----

    def lane_present(self, lane):
        """True/False from the hub, None if the hub doesn't know the lane."""
        f = self.proto.lanes.get(lane)
        return None if f is None or "present" not in f else bool(f["present"])

    def lane_state(self, lane):
        return self.proto.lanes.get(lane, {}).get("state")

    def lane_pos(self, lane):
        """The lane's live position in mm from its unit (a BMCU's distance
        counter), read now; None if the unit doesn't measure it."""
        f = self.proto.lanes.get(lane)
        if f is not None:
            f.pop("pos", None)
        self.request("STATUS lane=%d" % lane)
        pos = self.proto.lanes.get(lane, {}).get("pos")
        return float(pos) if isinstance(pos, (int, float)) else None

    def move(self, lane, d, v=None, timeout_s=None):
        """Start a lane move (d > 0 feeds, d < 0 pulls); returns its id.
        Raises HubError when the hub refuses it."""
        if not self.connected:
            raise HubError("LaneTag Hub not connected")
        line = "MOVE lane=%d d=%.1f" % (lane, d)
        if v:
            line += " v=%.1f" % v
        if timeout_s:
            line += " timeout=%d" % int(timeout_s * 1000)
        before = self.proto.moves.copy()
        mid = self.request(line).get("id")
        # The hub numbers moves again from 1 (after a reset or a new
        # session): an old move's "done" under this id must not end this one.
        if mid is not None and self.proto.moves.get(mid) is before.get(mid):
            self.proto.moves[mid] = {"lane": lane, "id": mid, "state": "run"}
        self.move_lanes[mid] = lane
        return mid

    def wait_move(self, mid, stop_when=None, timeout_s=None, poll_s=0.05):
        """Wait for a move's end; returns why it ended ('dist', 'stop',
        'fault', 'timeout'...). stop_when(): checked every poll_s, stops the
        move when it returns True ('sensor')."""
        lane = self.move_lanes.get(mid)
        end = self.reactor.monotonic() + (timeout_s or 600.)
        stopped = False
        while True:
            m = self.proto.moves.get(mid, {})
            if m.get("state") == "done":
                return "sensor" if stopped else m.get("why")
            now = self.reactor.monotonic()
            if not stopped and stop_when is not None and stop_when():
                self.stop(lane)
                stopped = True
                end = min(end, now + 5.)
            elif now >= end:
                self.stop(lane)
                raise HubError("move %s on lane %s: no end in time" % (mid, lane))
            self.reactor.pause(now + poll_s)

    def stop(self, lane=None):
        self.request("STOP" + (" lane=%d" % lane if lane else ""))

    def release(self, lane):
        self.request("RELEASE lane=%d" % lane)

    def unit_of(self, lane):
        """The @UNIT fields of the unit that has hub lane `lane`, or None."""
        for f in self.proto.units.values():
            first, _, last = str(f.get("lanes", "")).partition("-")
            try:
                if int(first) <= lane <= int(last or first):
                    return f
            except ValueError:
                continue
        return None

    def lane_present_now(self, lane):
        """lane_present after a fresh STATUS of the lane."""
        self.request("STATUS lane=%d" % lane)
        return self.lane_present(lane)

    def prepull(self, lane):
        """A BMCU lane to its pre-pull mode (09 3F): it stops pushing and
        only takes up what the extruder retracts. The hub's stop first ends
        its assist (the channel is then held, which pre-pull accepts).
        Returns False for other unit types."""
        u = self.unit_of(lane)
        if not u or u.get("type") != "bmcu":
            return False
        self.stop(lane)
        got = self.raw("Z94 %d S 04 00 09 3F 00 %02X" % (u.get("n", 0), (lane - 1) % 4),
                       wait=0.3)
        if not any("reply" in g and "no reply" not in g for g in got):
            raise HubError("pre-pull: no answer from the BMCU (%s)" % "; ".join(got))
        return True

    # ---- session ----

    def _connect(self):
        try:
            self._open()
            self._start_session()
        except (OSError, HubError) as e:
            logging.warning("lanetag_hub: connect: %s", e)
            self._close()
            self._schedule_reconnect()

    def _start_session(self):
        self.proto.hello = self.request("HELLO proto=%d wd=%d events=push"
                                        % (PROTO, self.watchdog_ms))
        if self.proto.hello.get("last_fault"):
            logging.warning("lanetag_hub: hub reported %s",
                            self.proto.hello["last_fault"])
        self.request("INFO")
        self.request("SUB events=lane,move,fault")
        self.request("STATUS")
        if self.make_sensors:
            for n in sorted(self.proto.lanes):
                name = "filament_switch_sensor hub_lane%d" % n
                if n not in self.sensors and self.printer.lookup_object(name, None) is None:
                    self.sensors[n] = LaneSensor(self, n)
                    self.printer.add_object(name, self.sensors[n])
        self.connected = True
        self.ping_timer = self.reactor.register_timer(
            self._ping, self.reactor.monotonic() + self.watchdog_ms / 3000.)
        logging.info("lanetag_hub: %s, %d units, %d lanes",
                     self.proto.hello.get("board"), len(self.proto.units),
                     len(self.proto.lanes))

    def _ping(self, eventtime):
        try:
            self.proto.request("PING")      # reply not awaited
        except HubError:
            return self.reactor.NEVER
        return eventtime + self.watchdog_ms / 3000.

    def _drop(self, why):
        logging.warning("lanetag_hub: link lost: %s", why)
        self._close()
        self._schedule_reconnect()

    def _schedule_reconnect(self):
        if self.retry_timer is None:
            self.retry_timer = self.reactor.register_timer(
                self._retry, self.reactor.monotonic() + RECONNECT_S)

    def _retry(self, eventtime):
        self.reactor.unregister_timer(self.retry_timer)
        self.retry_timer = None
        self._connect()
        return self.reactor.NEVER

    def _on_event(self, kind, f):
        if kind == "FAULT":
            logging.warning("lanetag_hub: fault %s", f)
            if f.get("code") == "watchdog":
                # The hub closed the session: open a new one.
                self.reactor.register_callback(lambda e: self._reopen())

    def _reopen(self):
        if self.ping_timer is not None:
            self.reactor.unregister_timer(self.ping_timer)
            self.ping_timer = None
        try:
            self._start_session()
        except HubError as e:
            self._drop(str(e))

    def _shutdown(self):
        # Klipper shut down: stop the hub's motors at once.
        try:
            if self.fd is not None:
                self.proto.request("STOP")
                self.proto.request("BYE")
        except HubError:
            pass

    def _disconnect(self):
        self._shutdown()
        self._close()

    # ---- G-code ----

    def _need(self):
        if not self.connected:
            raise self.printer.command_error("LaneTag Hub not connected")

    def _lane_param(self, gcmd, required=True):
        lane = gcmd.get_int("LANE", None, minval=1)
        if lane is None and required:
            raise gcmd.error("LANE= is required")
        if lane is not None and lane not in self.proto.lanes:
            raise gcmd.error("no lane %d on the hub" % lane)
        return lane

    def cmd_HUB_STATUS(self, gcmd):
        self._need()
        self.request("STATUS")
        h = self.proto.hello
        out = ["LaneTag Hub %s on %s, %s units, %s lanes" % (
            h.get("fw"), h.get("board"), h.get("units"), h.get("lanes"))]
        for n, u in sorted(self.proto.units.items()):
            out.append("unit %d: %s%s, lanes %s, %s" % (
                n, u.get("type"), " " + u["fw"] if u.get("fw") else "",
                u.get("lanes"), "online" if u.get("online") else "OFFLINE"))
        for n, l in sorted(self.proto.lanes.items()):
            out.append("lane %d: %s%s%s" % (
                n, l.get("state", "?"), ", filament" if l.get("present") else "",
                ", move %s" % l["move"] if l.get("move") else ""))
        gcmd.respond_info("\n".join(out))

    def cmd_HUB_MOVE(self, gcmd):
        self._need()
        lane = self._lane_param(gcmd)
        d = gcmd.get_float("D")
        v = gcmd.get_float("V", None, above=0.)
        wait = gcmd.get_int("WAIT", 1, minval=0, maxval=1)
        timeout = gcmd.get_float("TIMEOUT", None, above=1.)
        try:
            mid = self.move(lane, d, v, timeout)
            if not wait:
                gcmd.respond_info("lane %d: move %s started" % (lane, mid))
                return
            why = self.wait_move(mid, timeout_s=(timeout or 60. + abs(d) * 0.2) + 5.)
        except HubError as e:
            raise gcmd.error(str(e))
        if why != "dist":
            raise gcmd.error("lane %d: move ended: %s" % (lane, why))
        gcmd.respond_info("lane %d: moved %.1f mm" % (lane, d))

    def cmd_HUB_STOP(self, gcmd):
        self._need()
        lane = self._lane_param(gcmd, required=False)
        try:
            self.request("STOP" + (" lane=%d" % lane if lane else ""))
        except HubError as e:
            raise gcmd.error(str(e))

    def cmd_HUB_SELECT(self, gcmd):
        self._need()
        lane = self._lane_param(gcmd)
        try:
            self.request("SELECT lane=%d" % lane)
        except HubError as e:
            raise gcmd.error(str(e))

    def cmd_HUB_RELEASE(self, gcmd):
        self._need()
        lane = self._lane_param(gcmd)
        try:
            self.release(lane)
        except HubError as e:
            raise gcmd.error(str(e))

    def cmd_HUB_RESET(self, gcmd):
        self._need()
        try:
            self.request("RESET")
        except HubError as e:
            raise gcmd.error(str(e))

    def cmd_HUB_SEND(self, gcmd):
        self._need()
        line = gcmd.get("LINE")
        try:
            fields = self.request(line)
        except HubError as e:
            raise gcmd.error(str(e))
        gcmd.respond_info("ok %s" % (" ".join("%s=%s" % kv for kv in fields.items()),))

    def raw(self, line, wait=0.6):
        """Send one IFS/Z line in the session (the hub answers those too)
        and return the reply lines that came within `wait` seconds."""
        self.proto.raw = []
        try:
            self._write(line)
            self.reactor.pause(self.reactor.monotonic() + wait)
            return list(self.proto.raw)
        finally:
            self.proto.raw = None

    def cmd_HUB_RAW(self, gcmd):
        self._need()
        line = gcmd.get("LINE").strip()
        if not line or line[0].upper() not in "FZ":
            raise gcmd.error("LINE= takes an IFS (F..) or Z line")
        try:
            got = self.raw(line, gcmd.get_float("WAIT", 0.6, minval=0.1, maxval=10.))
        except HubError as e:
            raise gcmd.error(str(e))
        gcmd.respond_info("\n".join(got) if got else "(no reply)")

    # ---- status ----

    def get_status(self, eventtime=None):
        return {
            "connected": self.connected,
            "board": self.proto.hello.get("board"),
            "firmware": self.proto.hello.get("fw"),
            "units": {str(n): dict(u) for n, u in self.proto.units.items()},
            "lanes": {str(n): dict(l) for n, l in self.proto.lanes.items()},
            "last_fault": self.proto.faults[-1] if self.proto.faults else None,
        }


def load_config(config):
    return LaneTagHub(config)
