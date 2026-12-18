#!/usr/bin/env python3
"""Find LaneTag Hubs on USB: asks each free USB serial port for Z2.

Prints one line per hub found: "<port>\t<channel_count>\t<Z2 reply>", the
port as its /dev/serial/by-id/ name when it has one. Ports some process
has open (Klipper, Moonraker, a reader) are skipped, so a printer's own
MCU links are never touched. Standard library only (termios), Python 3.

Usage: find_hub.py [port ...]   (default: every /dev/ttyACM*, /dev/ttyUSB*)
"""
import glob
import os
import re
import select
import sys
import termios
import time


def open_devices(proc="/proc"):
    """Real paths of devices some process has open (those we may read)."""
    found = set()
    try:
        pids = [d for d in os.listdir(proc) if d.isdigit()]
    except OSError:
        return found
    for pid in pids:
        fd_dir = os.path.join(proc, pid, "fd")
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue
        for fd in fds:
            try:
                target = os.readlink(os.path.join(fd_dir, fd))
            except OSError:
                continue
            if target.startswith("/dev/"):
                found.add(os.path.realpath(target))
    return found


def by_id_names():
    """Real path -> /dev/serial/by-id/ name."""
    names = {}
    for link in glob.glob("/dev/serial/by-id/*"):
        names.setdefault(os.path.realpath(link), link)
    return names


def ask_z2(port, timeout=1.0):
    """The port's reply to Z2 at 115200 8N1, or "" (no answer, or not a
    serial port we can open)."""
    try:
        fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    except OSError:
        return ""
    try:
        attrs = termios.tcgetattr(fd)
        attrs[0] = 0                                    # iflag: raw
        attrs[1] = 0                                    # oflag
        attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        attrs[3] = 0                                    # lflag: no echo
        attrs[4] = attrs[5] = termios.B115200
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        termios.tcflush(fd, termios.TCIOFLUSH)
        os.write(fd, b"Z2\n")
        reply = b""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            ready, _, _ = select.select([fd], [], [], 0.05)
            if ready:
                try:
                    chunk = os.read(fd, 512)
                except OSError:
                    break
                if not chunk:
                    break
                reply += chunk
                if b"\n" in reply:
                    break
        return reply.decode("ascii", "replace").strip()
    except (OSError, termios.error):
        return ""
    finally:
        os.close(fd)


def main(argv):
    ports = argv[1:] or sorted(glob.glob("/dev/ttyACM*")
                               + glob.glob("/dev/ttyUSB*"))
    busy = open_devices()
    names = by_id_names()
    for port in ports:
        real = os.path.realpath(port)
        if real in busy:
            continue
        reply = ask_z2(real)
        if "LaneTag Hub" not in reply:
            continue
        m = re.search(r"channel_count:\s*(\d+)", reply)
        print("%s\t%s\t%s" % (names.get(real, port), m.group(1) if m else "",
                              reply))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
