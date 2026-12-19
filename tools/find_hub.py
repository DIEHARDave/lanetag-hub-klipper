#!/usr/bin/env python3
"""Find LaneTag Hubs on USB.

Without arguments it only asks USB serial ports whose USB product name is
"LaneTag Hub" (hub firmware on an RP2040, RP2350, XIAO SAMD21 or ESP32-S3):
a USB-serial chip says which chip it is, not what is wired to it, and on a
printer that can be a probe, a filament unit or a display, so nothing else
gets a byte. A hub whose port has another name (ESP32-C3, older firmware)
is found by naming its port: find_hub.py /dev/ttyACM0.

Each port asked gets Z2; ports some process has open (Klipper, Moonraker,
a reader) are skipped. Prints one line per hub found:
"<port>\t<channel_count>\t<Z2 reply>", the port as its /dev/serial/by-id/
name when it has one. Standard library only (termios), Python 3.

Usage: find_hub.py [port ...]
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


# Keep in step with HUB_PRODUCT in lanetag-klipper
# python/lanetag/readers/detect.py: its reader search skips this name.
HUB_PRODUCT = "lanetag hub"


def usb_product(port, sys_tty="/sys/class/tty"):
    """The USB product name of a /dev tty ("" when not a USB device)."""
    device = os.path.realpath(os.path.join(sys_tty, os.path.basename(port), "device"))
    for _ in range(4):
        if os.path.exists(os.path.join(device, "idVendor")):
            try:
                with open(os.path.join(device, "product")) as handle:
                    return handle.read().strip()
            except (IOError, OSError):
                return ""
        device = os.path.dirname(device)
    return ""


def named_hub_ports():
    """/dev ttys whose USB product name says LaneTag Hub."""
    return [port for port in sorted(glob.glob("/dev/ttyACM*") + glob.glob("/dev/ttyUSB*"))
            if usb_product(port).lower().startswith(HUB_PRODUCT)]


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
    ports = argv[1:] or named_hub_ports()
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
