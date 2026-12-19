"""find_hub.py only asks ports whose USB product name says LaneTag Hub."""

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import find_hub  # noqa: E402


class UsbProductTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = self.tmp.name
        self.sys_tty = os.path.join(root, "tty")
        for tty, product in (("ttyACM0", "LaneTag Hub"), ("ttyACM1", "USB JTAG/serial debug unit"),
                             ("ttyUSB0", "USB Serial")):
            dev = os.path.join(root, "devices", tty, "1-1")
            intf = os.path.join(dev, "1-1:1.0")
            os.makedirs(intf)
            with open(os.path.join(dev, "idVendor"), "w") as f:
                f.write("2886")
            with open(os.path.join(dev, "product"), "w") as f:
                f.write(product + "\n")
            os.makedirs(os.path.join(self.sys_tty, tty))
            os.symlink(intf, os.path.join(self.sys_tty, tty, "device"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_product(self):
        self.assertEqual(find_hub.usb_product("/dev/ttyACM0", self.sys_tty), "LaneTag Hub")
        self.assertEqual(find_hub.usb_product("/dev/ttyS4", self.sys_tty), "")

    def test_only_named_hubs_are_asked(self):
        real = find_hub.usb_product
        with mock.patch("glob.glob", lambda pat: {"/dev/ttyACM*": ["/dev/ttyACM0", "/dev/ttyACM1"],
                                                  "/dev/ttyUSB*": ["/dev/ttyUSB0"]}[pat]), \
                mock.patch.object(find_hub, "usb_product", lambda p: real(p, self.sys_tty)):
            self.assertEqual(find_hub.named_hub_ports(), ["/dev/ttyACM0"])


if __name__ == "__main__":
    unittest.main()
