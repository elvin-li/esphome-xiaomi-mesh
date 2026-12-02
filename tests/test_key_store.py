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

    def test_unicast_allocator_conflicts_seq_stride_and_export(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            ks = KeyStore(cfg_path)
            ks.generate_offline_mesh()

            # First suggested free address defaults to 0x0010
            self.assertEqual(ks.next_free_unicast_address(), 0x0010)
            ks.upsert_mesh_device(
                {
                    "name": "Double Switch",
                    "pri_address": "0x0010",
                    "ele_num": 2,
                    "category": "switch",
                    "dev_key": "aa" * 16,
                }
            )
            # 0x0010 and 0x0011 are occupied -> next free is 0x0012
            self.assertEqual(ks.next_free_unicast_address(), 0x0012)

            # Conflict with gateway (0x0001) or overlapping element (0x0011) rejected
            with self.assertRaises(ValueError):
                ks.upsert_mesh_device({"name": "Bad GW", "pri_address": 1})
            with self.assertRaises(ValueError):
                ks.upsert_mesh_device({"name": "Overlap", "pri_address": "0x0011"})

            # Editing same did preserves dev_key and does not self-conflict
            ks.upsert_mesh_device({"did": "mesh_0010", "name": "Hall Switch", "pri_address": "0x0010", "ele_num": 2})
            self.assertEqual(ks.mesh_devices()[0].name, "Hall Switch")
            self.assertEqual(ks.mesh_devices()[0].dev_key, "aa" * 16)

            # Redacted config never leaks dev_key
            red = ks.redacted_config()
            self.assertNotIn("dev_key", red["mesh"]["devices"][0])
            self.assertTrue(red["mesh"]["devices"][0]["has_dev_key"])

            # Export bundle without vs with secrets
            safe_exp = ks.export_bundle(include_secrets=False)
            self.assertNotIn("net_key", safe_exp["mesh"])
            self.assertNotIn("dev_key", safe_exp["mesh"]["devices"][0])
            full_exp = ks.export_bundle(include_secrets=True)
            self.assertEqual(len(full_exp["mesh"]["net_key"]), 32)
            self.assertEqual(full_exp["mesh"]["devices"][0]["dev_key"], "aa" * 16)

            # SEQ stride bump protects against crash replay drops
            bumped = ks.advance_seq_stride(64)
            self.assertEqual(bumped, 65)
            ks_reload = KeyStore(cfg_path)
            self.assertEqual(ks_reload.config["mesh"]["seq"], 65)

            # MiBeacon delete works
            ks.upsert_mibeacon_device("11:22:33:44:55:66", name="Door")
            self.assertTrue(ks.remove_mibeacon_device("11:22:33:44:55:66"))
            self.assertEqual(ks.mibeacon_keys_by_mac(), {})

            # Controller address rotation avoids RPL conflict with 0x0001 and resets SEQ=1
            new_ctl = ks.rotate_controller_address()
            self.assertEqual(new_ctl, 0x7E88)
            self.assertEqual(ks.config["mesh"]["unicast_address"], 0x7E88)
            self.assertEqual(ks.config["mesh"]["seq"], 1)
            new_ctl2 = ks.rotate_controller_address()
            self.assertNotEqual(new_ctl2, 0x7E88)
            self.assertTrue(0x7E00 <= new_ctl2 <= 0x7EFE)

            # Device proto persistence
            ks.upsert_mesh_device({"did": "mesh_0010", "name": "Hall Switch", "pri_address": "0x0010", "ele_num": 2, "proto": "miot"})
            self.assertEqual(ks.mesh_devices()[0].proto, "miot")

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
