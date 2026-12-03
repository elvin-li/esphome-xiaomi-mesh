"""Unit tests for raw BLE AD parsing (0xFE95 / 0x1828 / 0x2B / 0x2A) & MiBeacon v2-v5."""
from __future__ import annotations

import struct
import unittest

from cryptography.hazmat.primitives.ciphers.aead import AESCCM

from xiaomi_mesh.mibeacon import (
    decode_mibeacon_eid,
    decrypt_mibeacon,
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
        # Legacy non-beacon 0x2B payload (not starting with 0x00/0x01 beacon layout) still routes to mesh_pdus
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

        readings = {}
        for obj in objs:
            for key, val, _comp, _meta in decode_mibeacon_eid(obj.eid, obj.edata):
                readings[key] = val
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


if __name__ == "__main__":
    unittest.main()
