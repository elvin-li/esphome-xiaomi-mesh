"""Unit tests for raw BLE AD parsing (0xFE95 / 0x1828 / 0x2B / 0x2A) & MiBeacon v2-v5."""
from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESCCM

from xiaomi_mesh.app import BridgeApp
from xiaomi_mesh.mibeacon import (
    MiBeaconCounterTracker,
    ParsedBleAdv,
    decode_mibeacon_eid,
    decrypt_mibeacon,
    extract_mibeacon_frame_counter,
    is_placeholder_beaconkey,
    mac_int_to_str,
    mac_str_to_int,
    parse_mibeacon,
    parse_mibeacon_objects,
    parse_raw_ble_adv,
)


class TestMiBeaconAndRawAdv(unittest.TestCase):
    def test_mac_conversions(self) -> None:
        mac = "A4:C1:38:12:34:56"
        val = mac_str_to_int(mac)
        self.assertEqual(mac_int_to_str(val), mac)

    def test_parse_raw_ble_adv_multi_ad_types(self) -> None:
        mesh_pdu = bytes(range(1, 18))
        sec_beacon = b"\x01\x00" + bytes(range(8)) + b"\x00\x00\x00\x05" + bytes(range(8))
        unprov_beacon = b"\x00" + bytes(range(16)) + b"\x00\x00"
        svc_1828 = b"\x00\x01\x02\x03\x04\x05\x06\x07\x08"
        svc_fe95 = b"\x58\x58\x5b\x05\x01\x11\x22\x33\x44\x55\x66"
        ad_name = b"LYWSD03MMC"
        raw_ad = (
            bytes([1 + len(ad_name), 0x09]) + ad_name
            + bytes([1 + 2 + len(svc_1828), 0x16]) + struct.pack("<H", 0x1828) + svc_1828
            + bytes([1 + 2 + len(svc_fe95), 0x16]) + struct.pack("<H", 0xFE95) + svc_fe95
            + bytes([1 + len(mesh_pdu), 0x2A]) + mesh_pdu
            + bytes([1 + len(sec_beacon), 0x2B]) + sec_beacon
            + bytes([1 + len(unprov_beacon), 0x2B]) + unprov_beacon
        )
        parsed = parse_raw_ble_adv("AA:BB:CC:DD:EE:FF", -62, raw_ad, address_type=1)
        self.assertEqual(parsed.local_name, "LYWSD03MMC")
        self.assertEqual(parsed.mesh_proxy_data, svc_1828)
        self.assertEqual(parsed.mibeacon_raw, svc_fe95)
        self.assertEqual(parsed.mesh_pdus, [mesh_pdu])
        self.assertEqual(parsed.mesh_beacons, [sec_beacon, unprov_beacon])
        self.assertEqual(parsed.rssi, -62)

    def test_parse_raw_ble_adv_legacy_0x2b_mesh_pdu_compat(self) -> None:
        # Non-beacon 0x2B payload (not matching 0x00/0x01 beacon layout) routes to mesh_pdus
        legacy_pdu = b"\x7f" + bytes(range(2, 18))
        raw_ad = bytes([1 + len(legacy_pdu), 0x2B]) + legacy_pdu
        parsed = parse_raw_ble_adv("AA:BB:CC:DD:EE:01", -60, raw_ad)
        self.assertEqual(parsed.mesh_pdus, [legacy_pdu])
        self.assertEqual(parsed.mesh_beacons, [])

    def test_mibeacon_v5_encrypt_decrypt_temp_hum_battery(self) -> None:
        mac = "A4:C1:38:AB:CD:EF"
        mac_le = bytes(int(x, 16) for x in mac.split(":"))[::-1]
        pdid = 0x055B
        fcnt = 0x2A
        ext_cnt = b"\x01\x02\x00"
        bkey = bytes.fromhex("0123456789abcdef0123456789abcdef")

        # Build TLV objects: temp+hum (0x100D) + battery (0x100A)
        plain = (
            struct.pack("<HBhH", 0x100D, 4, 245, 562)  # 24.5°C, 56.2%
            + struct.pack("<HBB", 0x100A, 1, 93)       # 93%
        )
        nonce = mac_le + struct.pack("<HB", pdid, fcnt) + ext_cnt
        ct_mic = AESCCM(bkey, tag_length=4).encrypt(nonce, plain, b"\x11")
        ciphertext, mic = ct_mic[:-4], ct_mic[-4:]

        # Frame control: version=5 (0x5000) | encrypted(0x0008) | has_mac(0x0010) | has_obj(0x0040)
        fctrl = 0x5058
        raw_svc = struct.pack("<HHB", fctrl, pdid, fcnt) + mac_le + ciphertext + ext_cnt + mic

        frame = parse_mibeacon(raw_svc, rssi=-58)
        self.assertIsNotNone(frame)
        assert frame is not None
        self.assertEqual(frame.version, 5)
        self.assertEqual(frame.mac, mac)
        self.assertTrue(frame.is_encrypted)

        dec = decrypt_mibeacon(frame, bkey)
        self.assertIsNotNone(dec)
        assert dec is not None
        pt, full_cnt = dec
        self.assertEqual(full_cnt, 0x0002012A)
        objs = parse_mibeacon_objects(pt)
        self.assertEqual(len(objs), 2)

        readings = {
            key: val
            for obj in objs
            for key, val, _comp, _meta in decode_mibeacon_eid(obj.eid, obj.edata)
        }
        self.assertEqual(readings["temperature"], 24.5)
        self.assertEqual(readings["humidity"], 56.2)
        self.assertEqual(readings["battery"], 93)

        # Wrong key fails cleanly
        self.assertIsNone(decrypt_mibeacon(frame, b"\x00" * 16))

    def test_presence_sensor_mibeacon_eids(self) -> None:
        # 0x4A08 with float32 128.0 lx (LSB byte is 0x00!) must still report occupancy=ON + illuminance=128.0
        r_4a08 = {k: v for k, v, _, _ in decode_mibeacon_eid(0x4A08, struct.pack("<f", 128.0))}
        self.assertEqual(r_4a08["occupancy"], "ON")
        self.assertEqual(r_4a08["illuminance"], 128.0)

        # 0x4818 no-motion timer: 0 -> ON, >0 -> OFF
        r_move = {k: v for k, v, _, _ in decode_mibeacon_eid(0x4818, struct.pack("<H", 0))}
        self.assertEqual(r_move["occupancy"], "ON")
        self.assertEqual(r_move["no_motion_seconds"], 0)
        r_idle = {k: v for k, v, _, _ in decode_mibeacon_eid(0x4818, struct.pack("<H", 60))}
        self.assertEqual(r_idle["occupancy"], "OFF")
        self.assertEqual(r_idle["no_motion_seconds"], 60)

        # 0x1018 light binary, 0x4C03 battery %, 0x4E16/0x4E17 presence events
        self.assertEqual(decode_mibeacon_eid(0x1018, b"\x01")[0][:2], ("light", "ON"))
        self.assertEqual(decode_mibeacon_eid(0x4C03, bytes([88]))[0][:2], ("battery", 88))
        self.assertEqual(decode_mibeacon_eid(0x4E16, b"")[0][:2], ("occupancy", "ON"))
        self.assertEqual(decode_mibeacon_eid(0x4E17, b"")[0][:2], ("occupancy", "OFF"))

    def test_counter_tracker_spoof_rejection_v5_float_guards_and_buttons(self) -> None:
        mac = "A4:C1:38:11:22:33"
        mac_le = bytes(int(x, 16) for x in mac.split(":"))[::-1]
        bkey = bytes.fromhex("0123456789abcdef0123456789abcdef")

        # 1. Pre-decrypt counter extraction matches decrypt_mibeacon full counter
        plain = struct.pack("<HBB", 0x100A, 1, 77)
        nonce = mac_le + struct.pack("<HB", 0x055B, 0x12) + b"\x34\x56\x00"
        ct_mic = AESCCM(bkey, tag_length=4).encrypt(nonce, plain, b"\x11")
        raw_v5 = struct.pack("<HHB", 0x5058, 0x055B, 0x12) + mac_le + ct_mic[:-4] + b"\x34\x56\x00" + ct_mic[-4:]
        frame = parse_mibeacon(raw_v5)
        assert frame is not None
        self.assertEqual(extract_mibeacon_frame_counter(frame), 0x00563412)
        self.assertEqual(extract_mibeacon_frame_counter(raw_v5), 0x00563412)

        # 2. MiBeaconCounterTracker: pre-decrypt dedup + reboot-safe reset (2 ascending OR silence)
        tracker = MiBeaconCounterTracker(max_entries=32, silence_s=600.0)
        self.assertTrue(tracker.should_decrypt(mac, 100, 10.0, strict_v4=True))
        self.assertTrue(tracker.commit(mac, 100, 10.0, strict_v4=True))
        # Exact duplicate rejected before decrypt
        self.assertFalse(tracker.should_decrypt(mac, 100, 11.0, strict_v4=True))
        self.assertFalse(tracker.commit(mac, 100, 11.0, strict_v4=True))
        # Single lower counter (reboot candidate) does not commit yet; repeat of same candidate skipped pre-decrypt
        self.assertTrue(tracker.should_decrypt(mac, 1, 12.0, strict_v4=True))
        self.assertFalse(tracker.commit(mac, 1, 12.0, strict_v4=True))
        self.assertFalse(tracker.should_decrypt(mac, 1, 13.0, strict_v4=True))
        # Second ascending post-reboot frame commits reset!
        self.assertTrue(tracker.should_decrypt(mac, 2, 14.0, strict_v4=True))
        self.assertTrue(tracker.commit(mac, 2, 14.0, strict_v4=True))
        # Silence >= 600s also allows immediate reset to counter 0/1
        self.assertTrue(tracker.should_decrypt(mac, 1, 700.0, strict_v4=True))
        self.assertTrue(tracker.commit(mac, 1, 700.0, strict_v4=True))

        # 3. Plaintext spoof rejection when bindkey is configured (both v5 and downgraded v3)
        with tempfile.TemporaryDirectory() as td:
            app = BridgeApp(Path(td) / "cfg.json")
            app.store.upsert_mibeacon_device(mac, name="Sensor", beaconkey=bkey.hex())
            for ver_bits in (0x5050, 0x3050):  # unencrypted v5 and v3 spoofs
                spoof_raw = struct.pack("<HHB", ver_bits, 0x055B, 0x05) + mac_le + plain
                app._on_mibeacon_adv(
                    "192.0.2.10:6053",
                    ParsedBleAdv(mac=mac, rssi=-55, service_data_16={0xFE95: spoof_raw}),
                )
            self.assertEqual(app._mb_readings.get(mac), None)
            # Legitimate encrypted v5 frame decrypts and records battery=77
            app._on_mibeacon_adv(
                "192.0.2.10:6053",
                ParsedBleAdv(mac=mac, rssi=-55, service_data_16={0xFE95: raw_v5}),
            )
            self.assertEqual(app._mb_readings[mac]["battery"], 77)

        # 4. v5 float32 NaN / Inf / out-of-range guards
        for bad_f in (float("nan"), float("inf"), float("-inf")):
            raw_f = struct.pack("<f", bad_f)
            self.assertEqual(decode_mibeacon_eid(0x4C01, raw_f), [])
            self.assertEqual(decode_mibeacon_eid(0x4C02, raw_f), [])
            self.assertEqual(decode_mibeacon_eid(0x4807, raw_f), [])
            # 0x4A08 still reports occupancy=ON but drops non-finite illuminance
            r_bad_4a08 = {k: v for k, v, _, _ in decode_mibeacon_eid(0x4A08, raw_f)}
            self.assertEqual(r_bad_4a08, {"occupancy": "ON"})
        self.assertEqual(decode_mibeacon_eid(0x4C01, struct.pack("<f", 999.0)), [])
        self.assertEqual(decode_mibeacon_eid(0x4C02, struct.pack("<f", 150.0)), [])
        self.assertEqual(decode_mibeacon_eid(0x4807, struct.pack("<f", -5.0)), [])

        # 5. 0x4A0C-0x4A0E button EIDs
        self.assertEqual(decode_mibeacon_eid(0x4A0C, b"\x00")[0][:2], ("action", "single"))
        self.assertEqual(decode_mibeacon_eid(0x4A0D, b"\x00")[0][:2], ("action", "double"))
        self.assertEqual(decode_mibeacon_eid(0x4A0E, b"\x00")[0][:2], ("action", "long"))
        self.assertEqual(decode_mibeacon_eid(0x4A0C, b"\x02")[0][:2], ("action", "single_2"))

    def test_v080_mibeacon_eids_and_unknown_guards(self) -> None:
        # 1. 0x484E Linptech ES3 occupancy + distance bitmask (0.75m per zone)
        r_empty = {k: v for k, v, _, _ in decode_mibeacon_eid(0x484E, b"\x00")}
        self.assertEqual(r_empty, {"occupancy": "OFF", "occupancy_zones_mask": 0})
        r_z1 = {k: v for k, v, _, _ in decode_mibeacon_eid(0x484E, b"\x01")}
        self.assertEqual(r_z1, {"occupancy": "ON", "occupancy_zones_mask": 1, "occupancy_distance_m": 0.75})
        r_z3 = {k: v for k, v, _, _ in decode_mibeacon_eid(0x484E, b"\x04")}
        self.assertEqual(r_z3["occupancy_distance_m"], 2.25)
        r_multi = {k: v for k, v, _, _ in decode_mibeacon_eid(0x484E, b"\x0A")}  # bits 1 & 3 -> zone 2 = 1.5m
        self.assertEqual(r_multi["occupancy_distance_m"], 1.5)

        # 2. 0x5413 close-range occupancy
        self.assertEqual(decode_mibeacon_eid(0x5413, b"\x01")[0][:2], ("occupancy_close_range", "ON"))
        self.assertEqual(decode_mibeacon_eid(0x5413, b"\x00")[0][:2], ("occupancy_close_range", "OFF"))

        # 3. 0x4C1D CO2 ppm + range guard (200..10000)
        self.assertEqual(decode_mibeacon_eid(0x4C1D, struct.pack("<H", 850))[0][:2], ("co2", 850))
        self.assertEqual(decode_mibeacon_eid(0x4C1D, struct.pack("<H", 199)), [])
        self.assertEqual(decode_mibeacon_eid(0x4C1D, struct.pack("<H", 10001)), [])

        # 4. 0x0007 door alerts & tamper
        self.assertEqual({k: v for k, v, _, _ in decode_mibeacon_eid(0x0007, b"\x00")}, {"opening": "ON", "door_stuck": "OFF", "knock": "OFF"})
        self.assertEqual({k: v for k, v, _, _ in decode_mibeacon_eid(0x0007, b"\x01")}, {"opening": "OFF", "door_stuck": "OFF"})
        self.assertEqual({k: v for k, v, _, _ in decode_mibeacon_eid(0x0007, b"\x02")}, {"opening": "ON", "door_left_open": "ON"})
        self.assertEqual({k: v for k, v, _, _ in decode_mibeacon_eid(0x0007, b"\x03")}, {"knock": "ON"})
        self.assertEqual({k: v for k, v, _, _ in decode_mibeacon_eid(0x0007, b"\x04")}, {"tamper": "ON"})
        self.assertEqual({k: v for k, v, _, _ in decode_mibeacon_eid(0x0007, b"\x05")}, {"door_stuck": "ON"})
        self.assertEqual(decode_mibeacon_eid(0x0007, b"\x09"), [])

        # 5. 0x000B lock / locked (9-byte payload)
        unlock_raw = bytes([0x20]) + struct.pack("<II", 42, 1700000000)  # method=2, action=0 (unlock)
        r_unlock = {k: (v, meta) for k, v, _, meta in decode_mibeacon_eid(0x000B, unlock_raw)}
        self.assertEqual(r_unlock["lock_action"][0], 0)
        self.assertEqual(r_unlock["lock_method"][0], 2)
        self.assertEqual(r_unlock["lock_key_id"][0], 42)
        self.assertEqual(r_unlock["locked"][0], "OFF")
        self.assertEqual(r_unlock["locked"][1]["payload_on"], "OFF")
        self.assertEqual(r_unlock["locked"][1]["payload_off"], "ON")

        lock_raw = bytes([0x11]) + struct.pack("<II", 7, 1700000001)  # method=1, action=1 (lock)
        r_lock = {k: v for k, v, _, _ in decode_mibeacon_eid(0x000B, lock_raw)}
        self.assertEqual(r_lock["locked"], "ON")
        self.assertEqual(decode_mibeacon_eid(0x000B, b"\x00" * 8), [])

        # 6. 0x1019 door state & unknown value >2 ignored
        self.assertEqual({k: v for k, v, _, _ in decode_mibeacon_eid(0x1019, b"\x00")}, {"opening": "ON"})
        self.assertEqual({k: v for k, v, _, _ in decode_mibeacon_eid(0x1019, b"\x01")}, {"opening": "OFF", "door_left_open": "OFF"})
        self.assertEqual({k: v for k, v, _, _ in decode_mibeacon_eid(0x1019, b"\x02")}, {"opening": "ON", "door_left_open": "ON"})
        self.assertEqual(decode_mibeacon_eid(0x1019, b"\x03"), [])
        self.assertEqual(decode_mibeacon_eid(0x1019, b"\xFF"), [])

        # 7. 0x1001 button actions & unknown action / out-of-range index ignored
        self.assertEqual(decode_mibeacon_eid(0x1001, bytes([0, 0, 0]))[0][:2], ("action", "single"))
        self.assertEqual(decode_mibeacon_eid(0x1001, bytes([2, 0, 4]))[0][:2], ("action", "button_2_rotate"))
        self.assertEqual(decode_mibeacon_eid(0x1001, bytes([1, 0, 99])), [])
        self.assertEqual(decode_mibeacon_eid(0x1001, bytes([17, 0, 0])), [])

    def test_v096_placeholder_key_and_door_lock_eids(self) -> None:
        self.assertTrue(is_placeholder_beaconkey("f" * 32))
        self.assertTrue(is_placeholder_beaconkey("F" * 24))
        self.assertTrue(is_placeholder_beaconkey("0" * 32))
        self.assertTrue(is_placeholder_beaconkey(b"\xff" * 16))
        self.assertTrue(is_placeholder_beaconkey(b"\x00" * 12))
        self.assertFalse(is_placeholder_beaconkey("0123456789abcdef0123456789abcdef"))
        self.assertFalse(is_placeholder_beaconkey("f" * 31))
        self.assertFalse(is_placeholder_beaconkey(None))

        # Encrypted frame rejected cleanly if key is placeholder
        mac = "F6:19:6F:8C:61:DB"
        mac_le = bytes(int(x, 16) for x in mac.split(":"))[::-1]
        nonce = mac_le + struct.pack("<HB", 0x0762, 1) + b"\x00\x00\x00"
        ct_mic = AESCCM(b"\xff" * 16, tag_length=4).encrypt(nonce, b"\x08\x00\x01\x00", b"\x11")
        raw_svc = struct.pack("<HHB", 0x5058, 0x0762, 1) + mac_le + ct_mic[:-4] + b"\x00\x00\x00" + ct_mic[-4:]
        frame = parse_mibeacon(raw_svc, rssi=-50)
        assert frame is not None
        self.assertIsNone(decrypt_mibeacon(frame, b"\xff" * 16))
        self.assertIsNone(decrypt_mibeacon(frame, b"\x00" * 16))

        # 0x0008 armed, 0x100E locked bitmask, 0x0006 fingerprint match/fail, 0x000B inside unlock / lock away
        self.assertEqual(decode_mibeacon_eid(0x0008, b"\x00")[0][:2], ("armed", "ON"))
        self.assertEqual(decode_mibeacon_eid(0x0008, b"\x01")[0][:2], ("armed", "OFF"))
        self.assertEqual(decode_mibeacon_eid(0x100E, b"\x01")[0][:2], ("locked", "ON"))
        self.assertEqual(decode_mibeacon_eid(0x100E, b"\x00")[0][:2], ("locked", "OFF"))
        self.assertEqual(
            {k: v for k, v, _, _ in decode_mibeacon_eid(0x0006, struct.pack("<IB", 99, 0))},
            {"lock_key_id": 99, "lock_method": 1},
        )
        self.assertEqual(decode_mibeacon_eid(0x0006, struct.pack("<IB", 99, 1)), [])
        unlock_in = bytes([0x14]) + struct.pack("<II", 5, 1700000010)  # action=4 (inside unlock)
        self.assertEqual({k: v for k, v, _, _ in decode_mibeacon_eid(0x000B, unlock_in)}["locked"], "OFF")
        lock_away = bytes([0x08]) + struct.pack("<II", 0, 1700000011)  # action=8 (lock away)
        self.assertEqual({k: v for k, v, _, _ in decode_mibeacon_eid(0x000B, lock_away)}["locked"], "ON")


if __name__ == "__main__":
    unittest.main()
