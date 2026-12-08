"""End-to-end tests for SIG Mesh PB-GATT (0x1827) offline provisioning, DevKey Config Client & diagnostics."""
from __future__ import annotations

import asyncio
import os
import struct
import tempfile
import unittest
from pathlib import Path

from tests.test_esphome_api import FakeEspHomeServer
from xiaomi_mesh.app import BridgeApp
from xiaomi_mesh.ble_bleak import LocalBleakBackend
from xiaomi_mesh.mibeacon import ParsedBleAdv
from xiaomi_mesh.mesh_crypto import (
    OP_CFG_APPKEY_ADD,
    OP_CFG_APPKEY_STATUS,
    OP_CFG_COMPOSITION_DATA_GET,
    OP_CFG_COMPOSITION_DATA_STATUS,
    OP_CFG_MODEL_APP_BIND,
    OP_CFG_MODEL_APP_STATUS,
    OP_GEN_ONOFF_GET,
    OP_GEN_ONOFF_SET,
    OP_GEN_ONOFF_STATUS,
    OP_MIOT_STATUS,
    PROXY_MSG_NETWORK,
    PROXY_MSG_PROV,
    SIG_MODEL_GEN_ONOFF_SERVER,
    SIG_MODEL_LIGHT_CTL_SERVER,
    SIG_MODEL_LIGHT_CTL_TEMP_SERVER,
    SIG_MODEL_LIGHT_HSL_SERVER,
    SIG_MODEL_LIGHT_LIGHTNESS_SERVER,
    MeshEngine,
    ProxySarAssembler,
    aes_cmac,
    decrypt_access_payload,
    decrypt_network_pdu,
    k1,
    parse_composition_data_page0,
    s1,
    sar_encode,
)
from xiaomi_mesh.mesh_provisioner import (
    PROV_CAPABILITIES,
    PROV_COMPLETE,
    PROV_CONFIRMATION,
    PROV_DATA,
    PROV_INVITE,
    PROV_PUBLIC_KEY,
    PROV_RANDOM,
    PROV_START,
    _generate_p256_keypair,
    _p256_ecdh,
    decrypt_provisioning_data,
    derive_provisioning_crypto,
    encrypt_provisioning_data,
    frame_prov_pdu,
)


def _build_sample_composition_page0() -> bytes:
    # CID=0x038F (Xiaomi), PID=0x0001, VID=0x0002, CRPL=16, Features=0x0003 (Relay+Proxy)
    hdr = struct.pack("<HHHHH", 0x038F, 0x0001, 0x0002, 16, 0x0003)
    # Element 0: OnOff(0x1000), Lightness(0x1300), CTL(0x1303), CTL Temp(0x1306)
    e0 = struct.pack(
        "<HBBHHHH",
        0x0000,
        4,
        0,
        SIG_MODEL_GEN_ONOFF_SERVER,
        SIG_MODEL_LIGHT_LIGHTNESS_SERVER,
        SIG_MODEL_LIGHT_CTL_SERVER,
        SIG_MODEL_LIGHT_CTL_TEMP_SERVER,
    )
    # Element 1: OnOff(0x1000)
    e1 = struct.pack("<HBBH", 0x0001, 1, 0, SIG_MODEL_GEN_ONOFF_SERVER)
    return hdr + e0 + e1


class SimulatedSigMeshDevice:
    """In-memory Bluetooth SIG Mesh v1.0.1 node supporting PB-GATT (0x1827) + Config Server (0x1828)."""

    def __init__(self, mac: str, srv: FakeEspHomeServer) -> None:
        self.mac = mac
        self.srv = srv
        self.priv, self.pub_xy = _generate_p256_keypair()
        self.rand_d = os.urandom(16)
        self.prov_sar = ProxySarAssembler()
        self.proxy_sar = ProxySarAssembler()
        self.invite_p = b""
        self.cap_p = struct.pack(">BHBBBHBH", 2, 0x0001, 0, 0, 0, 0, 0, 0)
        self.start_p = b""
        self.pub_p = b""
        self.ecdh = b""
        self.conf_salt = b""
        self.conf_key = b""
        self.conf_p = b""
        self.device_key = b""
        self.node_engine = MeshEngine()
        self.provisioned = False
        self.app_key_installed = b""
        self.bound_models: list[tuple[int, int]] = []
        self.onoff_state: bool = False
        self._seg_rx: dict[tuple[int, int], tuple[int, int, int, int, dict[int, bytes]]] = {}

    async def _send_prov(self, pdu: bytes) -> None:
        for ch in frame_prov_pdu(pdu, mtu=69):
            await self.srv.push_gatt_notify(self.mac, 24, ch)

    async def _send_proxy_access(self, dst: int, access: bytes, *, is_dev_key: bool) -> None:
        pdus = self.node_engine.build_network_pdus_for_access(
            dst,
            access,
            is_dev_key=is_dev_key,
            dev_key=self.device_key,
        )
        for net_pdu in pdus:
            for ch in sar_encode(PROXY_MSG_NETWORK, net_pdu, mtu=69):
                await self.srv.push_gatt_notify(self.mac, 14, ch)

    async def on_gatt_write(self, _addr: int, handle: int, data: bytes) -> None:
        # Handle 21 = PB-GATT 0x2ADB Data In
        if handle == 21:
            assembled = self.prov_sar.feed(data)
            if assembled is None or assembled[0] != PROXY_MSG_PROV:
                return
            pdu = assembled[1]
            ptype = pdu[0] & 0x3F
            params = pdu[1:]
            if ptype == PROV_INVITE:
                self.invite_p = params
                await self._send_prov(bytes([PROV_CAPABILITIES]) + self.cap_p)
            elif ptype == PROV_START:
                self.start_p = params
            elif ptype == PROV_PUBLIC_KEY:
                self.pub_p = params
                self.ecdh = _p256_ecdh(self.priv, self.pub_p)
                await self._send_prov(bytes([PROV_PUBLIC_KEY]) + self.pub_xy)
            elif ptype == PROV_CONFIRMATION:
                self.conf_p = params
                conf_inputs = self.invite_p + self.cap_p + self.start_p + self.pub_p + self.pub_xy
                self.conf_salt = s1(conf_inputs)
                self.conf_key = k1(self.ecdh, self.conf_salt, b"prck")
                conf_d = aes_cmac(self.conf_key, self.rand_d + b"\x00" * 16)
                await self._send_prov(bytes([PROV_CONFIRMATION]) + conf_d)
            elif ptype == PROV_RANDOM:
                rand_p = params
                prov_salt = s1(self.conf_salt + rand_p + self.rand_d)
                self._session_key = k1(self.ecdh, prov_salt, b"prsk")
                self._session_nonce = k1(self.ecdh, prov_salt, b"prsn")[-13:]
                self.device_key = k1(self.ecdh, prov_salt, b"prdk")
                await self._send_prov(bytes([PROV_RANDOM]) + self.rand_d)
            elif ptype == PROV_DATA:
                info = decrypt_provisioning_data(self._session_key, self._session_nonce, params)
                self.node_engine.configure(
                    net_key_hex=info["net_key"].hex(),
                    app_key_hex="00" * 16,
                    iv_index=info["iv_index"],
                    unicast_address=info["pri_address"],
                )
                self.node_engine.set_device_key(info["pri_address"], self.device_key)
                self.provisioned = True
                await self._send_prov(bytes([PROV_COMPLETE]))
                # Simulate rebooting into 0x1828 GATT Proxy mode advertising our new NetworkID!
                await asyncio.sleep(0.05)
                proxy_svc = b"\x00" + self.node_engine.network_id
                raw_1828 = bytes([1 + 2 + len(proxy_svc), 0x16]) + struct.pack("<H", 0x1828) + proxy_svc
                await self.srv.push_raw_adv(self.mac, -45, raw_1828)
            return

        # Handle 11 = GATT Proxy 0x2ADD Data In
        if handle == 11 and self.provisioned:
            assembled = self.proxy_sar.feed(data)
            if assembled is None or assembled[0] != PROXY_MSG_NETWORK:
                return
            dec = decrypt_network_pdu(
                assembled[1],
                nid=self.node_engine.nid,
                enc_key=self.node_engine.enc_key,
                priv_key=self.node_engine.priv_key,
                iv_index=self.node_engine.iv_index,
            )
            if dec is None or dec.ctl or not dec.transport_pdu:
                return
            lt0 = dec.transport_pdu[0]
            seg = bool(lt0 & 0x80)
            akf = bool(lt0 & 0x40)
            is_dev = not akf
            key = self.device_key if is_dev else self.app_key_installed
            if len(key) != 16:
                return
            if not seg:
                access = decrypt_access_payload(
                    app_key=key,
                    iv_index=dec.iv_index,
                    seq=dec.seq,
                    src=dec.src,
                    dst=dec.dst,
                    enc_access=dec.transport_pdu[1:],
                    aszmic=0,
                    is_dev_key=is_dev,
                )
            else:
                hdr24 = (dec.transport_pdu[1] << 16) | (dec.transport_pdu[2] << 8) | dec.transport_pdu[3]
                szmic = (hdr24 >> 23) & 1
                seq_zero = (hdr24 >> 10) & 0x1FFF
                seg_o = (hdr24 >> 5) & 0x1F
                seg_n = hdr24 & 0x1F
                skey = (dec.src, seq_zero)
                if skey not in self._seg_rx:
                    seq_auth = (dec.seq & ~0x1FFF) | seq_zero
                    self._seg_rx[skey] = (seq_auth, szmic, seg_n, dec.dst, {})
                seq_auth, szmic, seg_n, dst0, parts = self._seg_rx[skey]
                parts[seg_o] = dec.transport_pdu[4:]
                if len(parts) < seg_n + 1:
                    return
                self._seg_rx.pop(skey, None)
                full_enc = b"".join(parts[i] for i in range(seg_n + 1))
                access = decrypt_access_payload(
                    app_key=key,
                    iv_index=dec.iv_index,
                    seq=seq_auth,
                    src=dec.src,
                    dst=dst0,
                    enc_access=full_enc,
                    aszmic=szmic,
                    is_dev_key=is_dev,
                )
            if not access:
                return
            if is_dev:
                if access.startswith(OP_CFG_COMPOSITION_DATA_GET):
                    comp = OP_CFG_COMPOSITION_DATA_STATUS + b"\x00" + _build_sample_composition_page0()
                    await self._send_proxy_access(dec.src, comp, is_dev_key=True)
                elif access.startswith(OP_CFG_APPKEY_ADD) and len(access) >= 20:
                    idx3 = access[1:4]
                    self.app_key_installed = access[4:20]
                    self.node_engine.configure(
                        net_key_hex=self.node_engine.net_key.hex(),
                        app_key_hex=self.app_key_installed.hex(),
                        iv_index=self.node_engine.iv_index,
                        unicast_address=self.node_engine.unicast_address,
                    )
                    await self._send_proxy_access(dec.src, OP_CFG_APPKEY_STATUS + b"\x00" + idx3, is_dev_key=True)
                elif access.startswith(OP_CFG_MODEL_APP_BIND) and len(access) >= 8:
                    elem_addr, _app_idx, mid = struct.unpack_from("<HHH", access, 2)
                    self.bound_models.append((elem_addr, mid))
                    resp = OP_CFG_MODEL_APP_STATUS + b"\x00" + access[2:]
                    await self._send_proxy_access(dec.src, resp, is_dev_key=True)
            else:
                if access.startswith(OP_GEN_ONOFF_SET) and len(access) >= 3:
                    self.onoff_state = bool(access[2] != 0)
                    await self._send_proxy_access(
                        dec.src,
                        OP_GEN_ONOFF_STATUS + bytes([1 if self.onoff_state else 0]),
                        is_dev_key=False,
                    )


class TestProvisionerAndDiagnostics(unittest.IsolatedAsyncioTestCase):
    def test_sig_mesh_provisioning_crypto_roundtrip(self) -> None:
        priv_p, pub_p = _generate_p256_keypair()
        priv_d, pub_d = _generate_p256_keypair()
        ecdh_p = _p256_ecdh(priv_p, pub_d)
        ecdh_d = _p256_ecdh(priv_d, pub_p)
        self.assertEqual(ecdh_p, ecdh_d)
        self.assertEqual(len(ecdh_p), 32)

        out = derive_provisioning_crypto(
            invite_params=b"\x05",
            cap_params=struct.pack(">BHBBBHBH", 2, 0x0001, 0, 0, 0, 0, 0, 0),
            start_params=b"\x00\x00\x00\x00\x00",
            pub_provisioner=pub_p,
            pub_device=pub_d,
            ecdh_secret=ecdh_p,
            rand_provisioner=bytes(range(16)),
            rand_device=bytes(range(16, 32)),
        )
        self.assertEqual(len(out["confirmation_inputs"]), 145)
        self.assertEqual(len(out["session_key"]), 16)
        self.assertEqual(len(out["session_nonce"]), 13)
        self.assertEqual(len(out["device_key"]), 16)

        nk = bytes.fromhex("00112233445566778899aabbccddeeff")
        enc = encrypt_provisioning_data(
            session_key=out["session_key"],
            session_nonce=out["session_nonce"],
            net_key=nk,
            net_key_index=0,
            flags=0,
            iv_index=7,
            pri_address=0x0010,
        )
        self.assertEqual(len(enc), 33)
        dec = decrypt_provisioning_data(out["session_key"], out["session_nonce"], enc)
        self.assertEqual(dec["net_key"], nk)
        self.assertEqual(dec["iv_index"], 7)
        self.assertEqual(dec["pri_address"], 0x0010)

    def test_composition_data_page0_parsing(self) -> None:
        parsed = parse_composition_data_page0(_build_sample_composition_page0())
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["cid"], 0x038F)
        self.assertEqual(len(parsed["elements"]), 2)
        self.assertEqual(parsed["inferred_category"], "cct_light")

    async def test_e2e_offline_pb_gatt_provision_and_devkey_config_and_control(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app = BridgeApp(Path(td) / "config.json")
            app.store.generate_offline_mesh()
            app.reload_mesh_config()

            srv = FakeEspHomeServer(name="esp-office", expose_prov_service=True)
            sim_dev = SimulatedSigMeshDevice("AA:BB:CC:11:22:33", srv)
            srv.on_gatt_write = sim_dev.on_gatt_write
            port = await srv.start()

            app.store.upsert_proxy("127.0.0.1", port, name="esp-office")
            await app.start(enable_web=False)
            try:
                await asyncio.sleep(0.25)
                # Device advertises standard 0x1827 PB-GATT unprovisioned service data
                dev_uuid = bytes.fromhex("0102030405060708090a0b0c0d0e0f10") + b"\x00\x00"
                raw_1827 = bytes([1 + 2 + len(dev_uuid), 0x16]) + struct.pack("<H", 0x1827) + dev_uuid
                await srv.push_raw_adv("AA:BB:CC:11:22:33", -52, raw_1827)
                await asyncio.sleep(0.1)

                snap = app.status_snapshot()
                self.assertEqual(len(snap["pool"]["nearby"]["unprov_sig"]), 1)
                self.assertEqual(snap["pool"]["nearby"]["unprov_sig"][0]["mac"], "AA:BB:CC:11:22:33")

                # One-click offline PB-GATT provisioning (auto-allocates 0x0010 + pushes AppKey + binds models!)
                res = await app.provision_sig_device(
                    "AA:BB:CC:11:22:33",
                    name="Study Ceiling Light",
                    auto_configure=True,
                    config_wait_s=6.0,
                )
                self.assertTrue(res["ok"])
                self.assertTrue(res["configured"])
                self.assertEqual(res["device"]["pri_address"], 0x0010)
                self.assertEqual(res["device"]["ele_num"], 2)
                self.assertEqual(res["device"]["category"], "cct_light")
                self.assertNotIn("dev_key", res["device"])
                self.assertTrue(sim_dev.provisioned)
                self.assertEqual(sim_dev.app_key_installed.hex(), app.store.config["mesh"]["app_key"])
                self.assertGreaterEqual(len(sim_dev.bound_models), 4)

                # Now immediately control the newly provisioned device over AppKey!
                sent = await app.send_mesh_property("mesh_0010", 2, 1, True)
                self.assertTrue(sent)
                await asyncio.sleep(0.15)
                self.assertTrue(sim_dev.onoff_state)
                self.assertIs(app.mesh.devices_by_did["mesh_0010"].last_values[(2, 1)], True)

                # Verify dev_key never leaks in public status_snapshot
                snap2 = app.status_snapshot()
                self.assertNotIn(sim_dev.device_key.hex(), str(snap2))
            finally:
                await app.stop()
                await srv.stop()

    async def test_nearby_network_id_mismatch_diagnostic_and_key_recheck(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app = BridgeApp(Path(td) / "config.json")
            # User mistakenly clicked "Generate offline keys" when trying to control an existing Xiaomi network
            app.store.generate_offline_mesh()
            app.reload_mesh_config()

            real_nk = "11223344556677889900aabbccddeeff"
            real_ak = "ffeeddccbbaa00998877665544332211"
            real_engine = MeshEngine()
            real_engine.configure(net_key_hex=real_nk, app_key_hex=real_ak, iv_index=0, unicast_address=0x0022)

            srv = FakeEspHomeServer(name="esp-hall")
            port = await srv.start()
            app.store.upsert_proxy("127.0.0.1", port, name="esp-hall")
            await app.start(enable_web=False)
            try:
                await asyncio.sleep(0.25)
                proxy_svc = b"\x00" + real_engine.network_id
                raw_1828 = bytes([1 + 2 + len(proxy_svc), 0x16]) + struct.pack("<H", 0x1828) + proxy_svc
                await srv.push_raw_adv("CC:DD:EE:00:00:22", -58, raw_1828)
                await asyncio.sleep(0.1)

                snap = app.status_snapshot()
                self.assertEqual(snap["pool"]["candidates"], 0)
                self.assertEqual(snap["pool"]["mismatched_network_ids"], [real_engine.network_id.hex()])
                self.assertTrue(any(d["code"] == "network_id_mismatch" for d in snap["diagnostics"]))

                # Importing the real Xiaomi NetKey/AppKey immediately resolves the mismatch!
                app.store.import_bundle({"net_key": real_nk, "app_key": real_ak})
                app.reload_mesh_config()
                snap2 = app.status_snapshot()
                self.assertEqual(snap2["pool"]["candidates"], 1)
                self.assertEqual(snap2["pool"]["mismatched_network_ids"], [])
                self.assertTrue(snap2["pool"]["nearby"]["mesh_proxies"][0]["matches_network"])
            finally:
                await app.stop()
                await srv.stop()

    async def test_mac_first_auto_bind_and_multigang_learn_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app = BridgeApp(Path(td) / "config.json")
            nk = "00112233445566778899aabbccddeeff"
            ak = "ffeeddccbbaa99887766554433221100"
            app.store.import_bundle({"net_key": nk, "app_key": ak})
            app.reload_mesh_config()

            # 1. User adds a Linptech switch by MAC ONLY (no unicast address!)
            rec = app.store.upsert_mesh_device({"name": "卧室领普开关", "mac": "aa:bb:cc:dd:ee:44", "category": "switch"})
            self.assertEqual(rec["pri_address"], 0)
            app.reload_mesh_config()

            srv = FakeEspHomeServer(name="esp-bedroom")
            port = await srv.start()
            app.store.upsert_proxy("127.0.0.1", port, name="esp-bedroom")
            await app.start(enable_web=False)
            try:
                await asyncio.sleep(0.25)

                # Switch broadcasts passive 0x2A status from its real BLE MAC -> auto-binds pri_address=0x0024!
                sw_node = MeshEngine()
                sw_node.configure(net_key_hex=nk, app_key_hex=ak, iv_index=0, unicast_address=0x0024)
                pdus = sw_node.build_network_pdus_for_access(0x0001, OP_GEN_ONOFF_STATUS + b"\x01")
                raw_2a = bytes([1 + len(pdus[0]), 0x2A]) + pdus[0]
                await srv.push_raw_adv("AA:BB:CC:DD:EE:44", -55, raw_2a)
                await asyncio.sleep(0.15)

                bound = app.mesh.devices_by_mac.get("AA:BB:CC:DD:EE:44")
                self.assertIsNotNone(bound)
                assert bound is not None
                self.assertEqual(bound.pri_address, 0x0024)
                # Persisted on disk automatically!
                reloaded_devs = app.store.mesh_devices()
                self.assertEqual(reloaded_devs[0].pri_address, 0x0024)

                # 2. Switch-press Learn Mode detects a 3-gang Linptech switch (0x0030, 0x0031, 0x0032)!
                app.start_learn_mode(duration_s=30.0)
                for ch_addr in (0x0030, 0x0031, 0x0032):
                    ch_node = MeshEngine()
                    ch_node.configure(net_key_hex=nk, app_key_hex=ak, iv_index=0, unicast_address=ch_addr)
                    p_ch = ch_node.build_network_pdus_for_access(0x0001, OP_GEN_ONOFF_STATUS + b"\x01")
                    raw_ch = bytes([1 + len(p_ch[0]), 0x2A]) + p_ch[0]
                    await srv.push_raw_adv("AA:BB:CC:DD:EE:30", -50, raw_ch)
                    await asyncio.sleep(0.05)

                learn = app.learn_snapshot()
                self.assertTrue(learn["active"])
                self.assertIsNotNone(learn["suggested"])
                sug = learn["suggested"]
                self.assertEqual(sug["pri_address"], 0x0030)
                self.assertEqual(sug["ele_num"], 3)
                self.assertEqual(sug["mac"], "AA:BB:CC:DD:EE:30")
                app.stop_learn_mode()
                self.assertFalse(app.learn_snapshot()["active"])
            finally:
                await app.stop()
                await srv.stop()

    async def test_no_tx_channel_and_replay_addr_diagnostics_with_miot_switch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app = BridgeApp(Path(td) / "config.json")
            nk = "00112233445566778899aabbccddeeff"
            ak = "ffeeddccbbaa99887766554433221100"
            app.store.import_bundle({"net_key": nk, "app_key": ak, "unicast_address": 1})
            app.reload_mesh_config()

            # Stock ESPHome proxy WITHOUT xiaomi_mesh_adv (no send_mesh_pdu service)
            srv = FakeEspHomeServer(name="esp-stock", expose_adv_tx_service=False)
            port = await srv.start()
            app.store.upsert_proxy("127.0.0.1", port, name="esp-stock")
            await app.start(enable_web=False)
            try:
                await asyncio.sleep(0.25)

                # Linptech switch broadcasts passive 0x2A MIoT 0xC5 status (no 0x1828 GATT Proxy!)
                sw_node = MeshEngine()
                sw_node.configure(net_key_hex=nk, app_key_hex=ak, iv_index=0, unicast_address=0x0040)
                pdus = sw_node.build_network_pdus_for_access(0x0001, OP_MIOT_STATUS + bytes([3, 1, 1]))
                raw_2a = bytes([1 + len(pdus[0]), 0x2A]) + pdus[0]
                await srv.push_raw_adv("AA:BB:CC:DD:EE:40", -58, raw_2a)
                await asyncio.sleep(0.15)

                dev = app.mesh.devices_by_did.get("mesh_0040")
                self.assertIsNotNone(dev)
                assert dev is not None
                self.assertEqual(dev.learned_proto, "miot")
                self.assertEqual(dev.ele_num, 2)
                self.assertIs(dev.last_values[(3, 1)], True)

                # Diagnostics must clearly explain BOTH missing TX channel AND replay risk at 0x0001
                snap = app.status_snapshot()
                diag_codes = {d["code"] for d in snap["diagnostics"]}
                self.assertIn("no_tx_channel", diag_codes)
                self.assertIn("replay_addr_risk", diag_codes)
                self.assertEqual(snap["pool"]["stats"]["mesh_adv_rx"], 1)
                self.assertEqual(snap["pool"]["stats"]["mesh_adv_rx_unmatched"], 0)

                # Control returns actionable Chinese error detail
                res = await app.send_mesh_property_detailed("mesh_0040", 3, 1, False)
                self.assertFalse(res["sent"])
                self.assertEqual(res["bearer"], "none")
                self.assertIn("xiaomi_mesh_adv", res["detail"])

                # Rotating controller address to 0x7E88 clears replay_addr_risk!
                app.store.rotate_controller_address()
                app.reload_mesh_config()
                snap2 = app.status_snapshot()
                diag_codes2 = {d["code"] for d in snap2["diagnostics"]}
                self.assertNotIn("replay_addr_risk", diag_codes2)
            finally:
                await app.stop()
                await srv.stop()

    async def test_local_ble_mismatched_network_ids_and_own_device_annotation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app = BridgeApp(Path(td) / "config.json")
            app.store.import_bundle(
                {
                    "net_key": "00112233445566778899aabbccddeeff",
                    "app_key": "ffeeddccbbaa99887766554433221100",
                    "devices": [
                        {
                            "did": "900001",
                            "name": "客厅三开",
                            "mac": "AA:BB:CC:11:22:33",
                            "pri_address": 0x0010,
                            "ele_num": 3,
                            "category": "switch",
                        }
                    ],
                }
            )
            app.reload_mesh_config()
            app.local_ble = LocalBleakBackend(app.mesh)

            other_eng = MeshEngine()
            other_eng.configure(
                net_key_hex="11223344556677889900aabbccddeeff",
                app_key_hex="aabbccddeeff00112233445566778899",
                iv_index=0,
                unicast_address=1,
            )
            svc_other = b"\x00" + other_eng.network_id
            # First: neighbor unknown MAC
            app.local_ble.process_adv(
                ParsedBleAdv(mac="DE:AD:BE:EF:00:11", rssi=-60, service_data_16={0x1828: svc_other})
            )
            snap = app.status_snapshot()
            self.assertEqual(snap["pool"]["mismatched_network_ids"], [other_eng.network_id.hex()])
            self.assertFalse(snap["pool"]["nearby"]["mesh_proxies"][0]["is_saved_device"])
            diag = next(d for d in snap["diagnostics"] if d["code"] == "network_id_mismatch")
            self.assertIn(app.mesh.network_id.hex(), diag["message"])
            self.assertIn(other_eng.network_id.hex(), diag["message"])

            # Second: user's saved switch MAC also seen broadcasting mismatched 0x1828
            app.local_ble.process_adv(
                ParsedBleAdv(mac="AA:BB:CC:11:22:33", rssi=-50, service_data_16={0x1828: svc_other})
            )
            snap2 = app.status_snapshot()
            own_entry = next(p for p in snap2["pool"]["nearby"]["mesh_proxies"] if p["mac"] == "AA:BB:CC:11:22:33")
            self.assertTrue(own_entry["is_saved_device"])
            self.assertEqual(own_entry["saved_name"], "客厅三开")
            diag2 = next(d for d in snap2["diagnostics"] if d["code"] == "network_id_mismatch")
            self.assertIn("客厅三开", diag2["message"])

            # Updating keys to other_eng immediately re-evaluates LocalBleakBackend candidates
            app.store.import_bundle(
                {
                    "net_key": "11223344556677889900aabbccddeeff",
                    "app_key": "aabbccddeeff00112233445566778899",
                }
            )
            app.reload_mesh_config()
            snap3 = app.status_snapshot()
            self.assertEqual(snap3["pool"]["mismatched_network_ids"], [])
            self.assertGreaterEqual(snap3["pool"]["candidates"], 1)

    async def test_v0102_bridge_app_command_verify_retry_and_get_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            nk = "00112233445566778899aabbccddeeff"
            ak = "ffeeddccbbaa99887766554433221100"
            app = BridgeApp(Path(td) / "config.json")
            app.store.import_bundle(
                {
                    "net_key": nk,
                    "app_key": ak,
                    "devices": [
                        {
                            "did": "bridge_sw",
                            "name": "玄关灯",
                            "pri_address": 0x0024,
                            "ele_num": 1,
                            "category": "switch",
                            "proto": "sig",
                        }
                    ],
                }
            )
            app.reload_mesh_config()
            app._cmd_verify_wait_s = 0.03
            app._cmd_verify_get_wait_s = 0.03
            dev = app.mesh.devices_by_did["bridge_sw"]
            dev.last_values[(2, 1)] = True

            node = MeshEngine()
            node.configure(net_key_hex=nk, app_key_hex=ak, iv_index=0, unicast_address=0x0024)
            sent_ops: list[str] = []

            async def _mock_send_pdus(pdus: list[bytes]) -> tuple[bool, str, str]:
                for pdu in pdus:
                    dec = decrypt_network_pdu(
                        pdu, nid=node.nid, enc_key=node.enc_key, priv_key=node.priv_key, iv_index=node.iv_index
                    )
                    assert dec is not None
                    acc = decrypt_access_payload(
                        app_key=node.app_key,
                        iv_index=dec.iv_index,
                        seq=dec.seq,
                        src=dec.src,
                        dst=dec.dst,
                        enc_access=dec.transport_pdu[1:],
                        aszmic=0,
                        is_dev_key=False,
                    )
                    assert acc is not None
                    if acc[:2] == OP_GEN_ONOFF_SET:
                        sent_ops.append("SET")
                    elif acc[:2] == OP_GEN_ONOFF_GET:
                        sent_ops.append("GET")
                        st_pdu = node.build_network_pdus_for_access(0xFFFF, OP_GEN_ONOFF_STATUS + b"\x01")[0]
                        for evt in app.mesh.ingest_proxy_pdu(PROXY_MSG_NETWORK, st_pdu):
                            app._on_mesh_event(evt)
                return True, "mock_pool", "ok"

            app._send_pdus_any_bearer = _mock_send_pdus  # type: ignore[method-assign]
            try:
                res = await app.send_mesh_property_detailed("bridge_sw", 2, 1, False)
                self.assertTrue(res["sent"])
                self.assertFalse(dev.last_values[(2, 1)])
                await asyncio.sleep(0.22)
                self.assertEqual(sent_ops, ["SET", "SET", "SET", "GET"])
                self.assertTrue(dev.last_values[(2, 1)])
                snap = app.status_snapshot()
                self.assertTrue(snap["mesh"]["command_verify"])
                self.assertEqual(snap["mesh"]["command_retries"], 2)
                self.assertEqual(snap["mesh"]["command_verify_stats"]["retries"], 2)
                self.assertEqual(snap["mesh"]["command_verify_stats"]["queries"], 1)
                self.assertEqual(snap["mesh"]["command_verify_stats"]["mismatches"], 1)
            finally:
                await app.stop()

    def test_composition_page0_infers_rgb_light_from_hsl_server(self) -> None:
        hdr = struct.pack("<HHHHH", 0x038F, 0x0002, 0x0001, 16, 0x0003)
        e0 = struct.pack(
            "<HBBHHH",
            0x0000,
            3,
            0,
            SIG_MODEL_GEN_ONOFF_SERVER,
            SIG_MODEL_LIGHT_LIGHTNESS_SERVER,
            SIG_MODEL_LIGHT_HSL_SERVER,
        )
        comp = parse_composition_data_page0(hdr + e0)
        self.assertIsNotNone(comp)
        assert comp is not None
        self.assertIn(SIG_MODEL_LIGHT_HSL_SERVER, comp["elements"][0]["sig_models"])
        self.assertEqual(comp["inferred_category"], "rgb_light")


if __name__ == "__main__":
    unittest.main()
