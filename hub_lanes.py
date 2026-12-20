# LaneTag Hub: keep AFC's lanes in step with the lanes the hub has.
#
# A hub's lane count changes when an IFS unit (or a BMCU) is plugged in,
# unplugged or switched off. AFC's lanes are config: they stay. This module,
# used by AFC_IFS.py and AFC_LaneTagHub.py, does two things:
#
# - Live: a lane the hub doesn't have now is "detached". Its records in
#   Moonraker's lane_data (one per mapped tool, T0..) are removed, so
#   screens, slicers and PrintWarden stop offering it, and nothing writes
#   them again until the lane is back. When it is back, its record returns.
# - Prompt: when the count stays different from AFC's lanes for a while
#   (lanes_prompt_delay, default 5 min) and the printer is idle, a prompt
#   offers HUB_LANES: rewrite the lane block in AFC's config to match and
#   restart Klipper. Only the block between the two LANES_BEGIN / LANES_END
#   marker lines (install.sh writes them) is rewritten; kept lanes keep
#   their text. Without the markers the prompt only says what to change.
#   A unit whose firmware writes the lanes itself (Zmod: zmod_afc_full
#   from afc_lanes) has a backend with apply_lane_count(count), used
#   instead of the rewrite.
#
# Copyright (C) 2026 DIEHARDave
# This file may be distributed under the terms of the GNU GPLv3 license.

import glob
import logging
import os
import re
import time

LANES_BEGIN = "# --- LaneTag Hub lanes: HUB_LANES rewrites this block to match the hub ---"
LANES_END = "# --- end of LaneTag Hub lanes ---"

SECTION_RE = re.compile(r"^\[AFC_lane\s+([^\]\s]+)\s*\]\s*$")
UNIT_RE = re.compile(r"^unit\s*[:=]\s*([^:\s]+)\s*:\s*(\d+)\s*(?:#.*)?$")
MAP_RE = re.compile(r"^map\s*[:=]\s*(\S+)")


def lane_names(slots):
    """[5, 6, 7, 8] -> 'lane5-lane8'; [3] -> 'lane3'."""
    slots = sorted(slots)
    if not slots:
        return ""
    if len(slots) == 1:
        return "lane%d" % slots[0]
    return "lane%d-lane%d" % (slots[0], slots[-1])


def split_block(text):
    """Text of a config file -> (before, block lines, after), None without
    both marker lines in that order."""
    lines = text.splitlines(True)
    begin = end = None
    for i, line in enumerate(lines):
        if line.strip() == LANES_BEGIN and begin is None:
            begin = i
        elif line.strip() == LANES_END and begin is not None:
            end = i
            break
    if begin is None or end is None:
        return None
    return lines[:begin + 1], lines[begin + 1:end], lines[end:]


def parse_lanes(block):
    """Block lines -> (head lines, [(name, unit, slot or None, lines)])."""
    head, lanes, cur = [], [], None
    for line in block:
        m = SECTION_RE.match(line.strip())
        if m:
            cur = [m.group(1), None, None, [line]]
            lanes.append(cur)
            continue
        if cur is None:
            head.append(line)
            continue
        cur[3].append(line)
        u = UNIT_RE.match(line.strip())
        if u:
            cur[1], cur[2] = u.group(1), int(u.group(2))
    return head, [tuple(x) for x in lanes]


def rewrite_block(block, unit_name, count):
    """The lane block for `count` lanes of unit `unit_name`: its lanes with a
    slot up to count keep their text, lanes past it go, missing slots get
    a new [AFC_lane laneN] (unit: <unit>:N, the first free T map).
    Lanes of other units stay. Returns (new lines, removed, added) with
    removed/added as slot lists."""
    head, lanes = parse_lanes(block)
    kept, removed = [], []
    for name, unit, slot, lines in lanes:
        if unit == unit_name and slot is not None and slot > count:
            removed.append(slot)
        else:
            kept.append((name, unit, slot, lines))
    have = {slot for _, unit, slot, _ in kept if unit == unit_name}
    names = {name for name, _, _, _ in kept}
    maps = set()
    for _, _, _, lines in kept:
        for line in lines:
            m = MAP_RE.match(line.strip())
            if m:
                maps.add(m.group(1))
    added = []
    for slot in range(1, count + 1):
        if slot in have:
            continue
        name = "lane%d" % slot
        n = slot
        while name in names:
            n += 1
            name = "lane%d" % n
        t = slot - 1
        while "T%d" % t in maps:
            t += 1
        names.add(name)
        maps.add("T%d" % t)
        added.append(slot)
        kept.append((name, unit_name, slot,
                     ["[AFC_lane %s]\n" % name, "unit: %s:%d\n" % (unit_name, slot),
                      "map: T%d\n" % t, "\n"]))
    # Lanes in slot order (other units' lanes keep their place at the end)
    ours = sorted((x for x in kept if x[1] == unit_name and x[2] is not None),
                  key=lambda x: x[2])
    others = [x for x in kept if not (x[1] == unit_name and x[2] is not None)]
    out = list(head)
    for _, _, _, lines in ours + others:
        if lines and not lines[-1].endswith("\n"):
            lines = list(lines[:-1]) + [lines[-1] + "\n"]
        out.extend(lines)
        if lines and lines[-1].strip():
            out.append("\n")
    return out, removed, added


def find_block_file(config_dir, unit_name):
    """The .cfg under config_dir (AFC/ first) whose lane block has a lane of
    unit_name, else the first one with a lane block; None without one."""
    files = sorted(glob.glob(os.path.join(config_dir, "AFC", "*.cfg")))
    files += sorted(glob.glob(os.path.join(config_dir, "*.cfg")))
    first = None
    for path in files:
        try:
            with open(path) as f:
                parts = split_block(f.read())
        except OSError:
            continue
        if parts is None:
            continue
        if any(unit == unit_name for _, unit, _, _ in parse_lanes(parts[1])[1]):
            return path
        if first is None:
            first = path
    return first


class HubLanes:
    """Detached lanes and the lane-count prompt of one AFC unit."""

    def __init__(self, unit, config, kind):
        self.unit = unit
        self.kind = kind        # "AFC_IFS" / "AFC_LaneTagHub", for messages
        self.prompt_delay = config.getfloat("lanes_prompt_delay", 300., minval=0.)
        self.detached = set()   # lane names the hub doesn't have now
        self.count = None       # the hub's lane count at the last update
        self.since = None       # when the count last changed
        self.dismissed = None   # count whose prompt was closed with "Not now"
        self.prompted = None    # count the prompt is showing for
        gcode = unit.gcode
        mux = getattr(gcode, "register_mux_command", None)
        if mux is not None:
            mux("HUB_LANES", "UNIT", unit.name, self.cmd_HUB_LANES,
                desc="LaneTag Hub: show the hub's lanes against AFC's, or "
                     "COUNT=<n> to rewrite AFC's lane list to n lanes and "
                     "restart Klipper")

    # ---- live ----

    def is_detached(self, lane):
        return lane.name in self.detached

    def update(self, attached, count, eventtime):
        """attached: lane name -> True/False (None = unknown, left as is);
        count: the hub's lane count now, None when unknown."""
        for name, ok in attached.items():
            lane = self.unit.lanes.get(name)
            if lane is None or ok is None:
                continue
            if not ok and name not in self.detached:
                self.detached.add(name)
                self._drop_lane_data(lane)
            elif ok and name in self.detached:
                self.detached.discard(name)
                self.unit.logger.info("%s: %s is on the hub again" % (self.kind, name))
                self.unit.send_lane_data(lane)
        if count is None:
            return
        now = time.monotonic()
        if count != self.count:
            self.count, self.since = count, now
            if self.prompted is not None and self.prompted != count:
                self._close_prompt()
        self._maybe_prompt(now)

    def _mapped_keys(self, lane):
        keys = getattr(lane, "_mapped_keys", None)
        if callable(keys):
            return list(keys())
        return [m for m in (getattr(lane, "map", None) or []) if m and m != "NONE"]

    def _drop_lane_data(self, lane):
        """Remove the detached lane's lane_data records (its mapped tools
        that no attached lane claims)."""
        mr = getattr(self.unit.afc, "moonraker", None)
        keys = self._mapped_keys(lane)
        claimed = set()
        for other in self.unit.afc.lanes.values():
            if other is lane or other.name in self.detached:
                continue
            claimed.update(self._mapped_keys(other))
        gone = [k for k in keys if k not in claimed]
        if mr is not None:
            for key in gone:
                try:
                    mr.remove_database_entry("lane_data", key)
                except Exception as e:
                    logging.info("%s: lane_data %s: %s", self.kind, key, e)
            # send_lane_data's bookkeeping: these keys are no longer posted
            if hasattr(lane, "_sent_lane_data_keys"):
                lane._sent_lane_data_keys = []
        self.unit.logger.info("%s: %s is not on the hub now%s" % (
            self.kind, lane.name,
            " (lane_data %s removed)" % ", ".join(gone) if gone and mr is not None else ""))

    # ---- prompt ----

    def configured(self):
        """Highest hub slot AFC has a lane for in this unit."""
        slots = [self.unit_slot(lane) for lane in self.unit.lanes.values()]
        slots = [s for s in slots if s]
        return max(slots) if slots else 0

    def unit_slot(self, lane):
        slot_of = getattr(self.unit, "slot_of", None) or getattr(self.unit, "hub_lane", None)
        try:
            return int(slot_of(lane)) if slot_of else int(getattr(lane, "index", 0))
        except (TypeError, ValueError):
            return 0

    def idle(self):
        unit = self.unit
        try:
            if unit.afc.function.in_print():
                return False
        except Exception:
            pass
        try:
            st = unit.printer.lookup_object("print_stats").get_status(
                unit.reactor.monotonic())["state"]
            if st in ("printing", "paused"):
                return False
        except Exception:
            pass
        return unit.afc.current_state in ("Idle", None)

    def _maybe_prompt(self, now):
        count = self.count
        if (not self.prompt_delay
                or count is None
                or count < 1
                or count == self.configured()
                or count == self.dismissed
                or count == self.prompted
                or now - self.since < self.prompt_delay
                or not self.idle()):
            return
        self.prompted = count
        self._show_prompt(count)

    def describe(self, count):
        have = self.configured()
        if count < have:
            gone = lane_names(range(count + 1, have + 1))
            return ("The hub has %d lanes now; AFC has %d (%s are not on the hub)."
                    % (count, have, gone))
        return ("The hub has %d lanes now; AFC has %d (no lane for %s yet)."
                % (count, have, lane_names(range(have + 1, count + 1))))

    def _applier(self):
        """The backend's apply_lane_count (Zmod), None for the block rewrite."""
        fn = getattr(getattr(self.unit, "backend", None), "apply_lane_count", None)
        return fn if callable(fn) else None

    def _respond(self, msg):
        self.unit.gcode.respond_raw("// action:" + msg)

    def _show_prompt(self, count):
        unit = self.unit.name
        path = None if self._applier() else self._config_file()
        self._respond("prompt_begin LaneTag Hub lanes")
        self._respond("prompt_text " + self.describe(count))
        if path or self._applier():
            self._respond("prompt_text Update AFC's lane list to %d lanes%s and "
                          "restart Klipper?" % (count, " (%s)" % os.path.basename(path)
                                                if path else ""))
            self._respond("prompt_footer_button Not now|HUB_LANES UNIT=%s DISMISS=1|secondary"
                          % unit)
            self._respond("prompt_footer_button Update and restart|HUB_LANES UNIT=%s COUNT=%d|primary"
                          % (unit, count))
        else:
            self._respond("prompt_text Change the [AFC_lane ...] sections of unit %s in "
                          "your AFC config, then restart Klipper." % unit)
            self._respond("prompt_footer_button OK|HUB_LANES UNIT=%s DISMISS=1|primary" % unit)
        self._respond("prompt_show")
        self.unit.logger.info("%s: %s" % (self.kind, self.describe(count)))

    def _close_prompt(self):
        self.prompted = None
        self._respond("prompt_end")

    def _config_dir(self):
        try:
            cfg = self.unit.printer.get_start_args()["config_file"]
        except Exception:
            return None
        return os.path.dirname(os.path.expanduser(cfg))

    def _config_file(self):
        d = self._config_dir()
        return find_block_file(d, self.unit.name) if d else None

    def cmd_HUB_LANES(self, gcmd):
        if gcmd.get_int("DISMISS", 0):
            self.dismissed = self.prompted if self.prompted is not None else self.count
            self._close_prompt()
            return
        count = gcmd.get_int("COUNT", None, minval=1, maxval=64)
        if count is None:
            have = self.configured()
            msg = ["%s %s: AFC has %d lanes" % (self.kind, self.unit.name, have)]
            if self.count is not None:
                msg.append(self.describe(self.count) if self.count != have
                           else "The hub has %d lanes too." % self.count)
            if self.detached:
                msg.append("Not on the hub now: " + ", ".join(sorted(self.detached)))
            path = self._config_file()
            if self._applier():
                msg.append("COUNT= saves afc_lanes and restarts Klipper")
            else:
                msg.append("Lane block: %s" % path if path else
                           "No lane block (%s ... %s) in the config: HUB_LANES COUNT= "
                           "can't rewrite the lanes." % (LANES_BEGIN, LANES_END))
            gcmd.respond_info("\n".join(msg))
            return
        if not self.idle():
            raise gcmd.error("HUB_LANES: not while printing or while AFC is busy")
        apply = self._applier()
        if apply:
            self._close_prompt()
            gcmd.respond_info("HUB_LANES: " + apply(count))
            return
        path = self._config_file()
        if not path:
            raise gcmd.error("HUB_LANES: no lane block (%s) in the config: change the "
                             "[AFC_lane ...] sections by hand" % LANES_BEGIN)
        with open(path) as f:
            text = f.read()
        before, block, after = split_block(text)
        new, removed, added = rewrite_block(block, self.unit.name, count)
        if not removed and not added:
            self._close_prompt()
            gcmd.respond_info("HUB_LANES: %s already has %d lanes" % (os.path.basename(path), count))
            return
        backup = "%s.before-hub-lanes" % path
        with open(backup, "w") as f:
            f.write(text)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            f.write("".join(before + new + after))
        os.replace(tmp, path)
        self._close_prompt()
        parts = []
        if removed:
            parts.append("removed " + lane_names(removed))
        if added:
            parts.append("added " + lane_names(added))
        gcmd.respond_info("HUB_LANES: %s: %s (backup %s). Restarting Klipper."
                          % (os.path.basename(path), ", ".join(parts), os.path.basename(backup)))
        reactor = self.unit.reactor
        reactor.register_callback(lambda e: self.unit.printer.request_exit("restart"),
                                  reactor.monotonic() + 1.)
