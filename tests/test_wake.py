"""Wake-on-LAN packet construction.

Nothing acknowledges a magic packet, so the only thing testable without a
sleeping machine is that the bytes are right and that a bad MAC is refused
before anything is sent. Whether a wake actually happens is a property of the
target — BIOS, NIC power state, and Windows Fast Startup — and has to be
verified against real hardware.
"""

import unittest

from jarvis import wake


class MagicPacketTest(unittest.TestCase):
    MAC = "aa:bb:cc:dd:ee:ff"

    def test_shape(self):
        packet = wake.magic_packet(self.MAC)
        # Six 0xFF, then the MAC sixteen times: 6 + 6*16.
        self.assertEqual(len(packet), 102)
        self.assertEqual(packet[:6], b"\xff" * 6)

    def test_mac_repeats_sixteen_times(self):
        packet = wake.magic_packet(self.MAC)
        raw = bytes.fromhex("aabbccddeeff")
        self.assertEqual(packet[6:], raw * 16)

    def test_accepts_the_usual_separators(self):
        canonical = wake.magic_packet(self.MAC)
        for variant in ("aa-bb-cc-dd-ee-ff", "aabbccddeeff", "aabb.ccdd.eeff",
                        "AA:BB:CC:DD:EE:FF", "  aa:bb:cc:dd:ee:ff  "):
            self.assertEqual(wake.magic_packet(variant), canonical, variant)

    def test_rejects_anything_that_is_not_a_mac(self):
        for bad in ("", "nonsense", "aa:bb:cc:dd:ee", "aa:bb:cc:dd:ee:ff:99",
                    "zz:bb:cc:dd:ee:ff", None):
            with self.assertRaises((ValueError, AttributeError, TypeError), msg=bad):
                wake.magic_packet(bad)

    def test_global_broadcast_is_always_available(self):
        """Subnet discovery is best-effort — it shells out to ifconfig, which
        the Pi may not have. The packet must still go somewhere."""
        self.assertIn("255.255.255.255", wake.local_broadcasts())

    def test_discovered_broadcasts_are_addresses(self):
        import ipaddress
        for address in wake.local_broadcasts():
            ipaddress.ip_address(address)  # raises if malformed


if __name__ == "__main__":
    unittest.main()
