"""Unit tests for KeyStore 0600 atomic persistence, JSON import, and secret redaction."""
from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path

from xiaomi_mesh.key_store import KeyStore, parse_import_bundle


class TestKeyStore(unittest.TestCase):
    def test_atomic_0600_and_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            ks = KeyStore(cfg_path)
            ks.upsert_proxy("192.168.1.50", 6053, noise_psk="secret_psk_value", name="Living Room")
            ks.generate_offline_mesh()
            ks.upsert_mesh_device({"name": "Ceiling Lamp", "pri_address": "0x0012", "category": "cct_light"})
            ks.upsert_mibeacon_device("a4:c1:38:01:02:03", name="Temp Sensor", beaconkey="00112233445566778899aabbccddeeff")

            mode = stat.S_IMODE(os.stat(cfg_path).st_mode)
            self.assertEqual(mode, 0o600)

            red = ks.redacted_config()
            self.assertTrue(red["proxies"][0]["has_noise_psk"])
            self.assertNotIn("noise_psk", red["proxies"][0])
            self.assertTrue(red["mesh"]["has_net_key"])
            self.assertNotIn("net_key", red["mesh"])
            self.assertTrue(red["mibeacon"]["devices"][0]["has_beaconkey"])
            self.assertNotIn("beaconkey", red["mibeacon"]["devices"][0])

            # Reload from disk
            ks2 = KeyStore(cfg_path)
            self.assertEqual(ks2.mesh_devices()[0].pri_address, 0x0012)
            self.assertEqual(ks2.mesh_devices()[0].category, "cct_light")

    def test_import_xiaomihub_ctl_info_format(self) -> None:
        bundle = {
            "primary_netkey": {"key": "00112233445566778899aabbccddeeff"},
            "ctl_appkey": {"key": "ffeeddccbbaa99887766554433221100"},
            "iv_index": "00000010",
            "uni_address": 1,
            "devices": [
                {"did": "12345", "name": "Hall Light", "pri_address": 16, "ele_num": 2, "category": "switch"}
            ],
            "mibeacon": [
                {"mac": "AA-BB-CC-DD-EE-FF", "beaconkey": "0123456789abcdef0123456789abcdef", "name": "Door"}
            ],
        }
        parsed = parse_import_bundle(bundle)
        self.assertEqual(parsed["mesh"]["iv_index"], 16)
        self.assertEqual(parsed["mesh"]["devices"][0]["pri_address"], 16)
        self.assertEqual(parsed["mibeacon"]["devices"][0]["mac"], "AA:BB:CC:DD:EE:FF")


if __name__ == "__main__":
    unittest.main()
