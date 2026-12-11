"""End-to-end loopback tests for ESPHome Native API (:6053) Plaintext & Noise NNpsk0."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import os
import struct
import unittest

from xiaomi_mesh.esphome_api import (
    BLE_HCI_ERR_CONN_FAIL_TO_ESTABLISH,
    BLE_REQ_DISCONNECT,
    FEATURE_STATE_AND_MODE,
    MSG_BLE_CONN_FREE_RESP,
    MSG_BLE_CONN_FREE_SUB_REQ,
    MSG_BLE_DEVICE_CONN_RESP,
    MSG_BLE_DEVICE_REQ,
    MSG_BLE_GATT_NOTIFY_DATA_RESP,
    MSG_BLE_GATT_NOTIFY_REQ,
    MSG_BLE_GATT_NOTIFY_RESP,
    MSG_BLE_GATT_SERVICES_DONE,
    MSG_BLE_GATT_SERVICES_REQ,
    MSG_BLE_GATT_SERVICES_RESP,
    MSG_BLE_GATT_WRITE_DESC_REQ,
    MSG_BLE_GATT_WRITE_REQ,
    MSG_BLE_GATT_WRITE_RESP,
    MSG_BLE_RAW_ADV_RESP,
    MSG_BLE_SCANNER_STATE_RESP,
    MSG_BLE_SUB_ADV_REQ,
    MSG_DEVICE_INFO_REQ,
    MSG_DEVICE_INFO_RESP,
    MSG_EXECUTE_SERVICE_REQ,
    MSG_HELLO_REQ,
    MSG_HELLO_RESP,
    MSG_LIST_ENTITIES_DONE,
    MSG_LIST_ENTITIES_REQ,
    MSG_LIST_ENTITIES_SERVICE_RESP,
    MSG_PING_REQ,
    MSG_PING_RESP,
    EspHomeApiError,
    EspHomeProxyClient,
    NoiseNNpsk0Handshake,
    pb_decode_varint,
    pb_encode_varint,
    pb_field_bytes,
    pb_field_fixed32,
    pb_field_sint32,
    pb_field_str,
    pb_field_varint,
    pb_iter_fields,
)
from xiaomi_mesh.mesh_crypto import GATT_PROXY_DATA_IN_UUID, GATT_PROXY_DATA_OUT_UUID, GATT_PROXY_SERVICE_UUID
from xiaomi_mesh.mibeacon import mac_str_to_int


class FakeEspHomeServer:
    """Wire-accurate Fake ESPHome :6053 server supporting Plaintext AND Noise NNpsk0."""

    def __init__(
        self,
        *,
        noise_psk: bytes | None = None,
        name: str = "esp-livingroom",
        expose_prov_service: bool = False,
        expose_adv_tx_service: bool = True,
        on_gatt_write=None,
        keepalive_interval: int = 0,
        feature_flags: int = 0x3F,
        emit_scanner_state_on_sub: bool = False,
        omit_cccd: bool = False,
        fail_connect_errors: list[int] | None = None,
    ) -> None:
        self.noise_psk = noise_psk
        self.name = name
        self.expose_prov_service = expose_prov_service
        self.expose_adv_tx_service = expose_adv_tx_service
        self.on_gatt_write = on_gatt_write
        self.keepalive_interval = int(keepalive_interval)
        self.feature_flags = int(feature_flags)
        self.emit_scanner_state_on_sub = bool(emit_scanner_state_on_sub)
        self.omit_cccd = bool(omit_cccd)
        self._fail_connect_errors: list[int] = list(fail_connect_errors or [])
        self._server: asyncio.Server | None = None
        self._client_writers: set[asyncio.StreamWriter] = set()
        self.port: int = 0
        self.written_gatt: list[tuple[int, int, bytes]] = []
        self.written_descriptors: list[tuple[int, int, bytes]] = []
        self.executed_services: list[tuple[int, str]] = []
        self.ble_disconnects: list[int] = []
        self.ble_sub_adv_count: int = 0
        self._client_send = None

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle_client, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
        server = self._server
        self._server = None
        for w in list(self._client_writers):
            with contextlib.suppress(Exception):
                w.close()
        self._client_writers.clear()
        if server is not None:
            server.close()
            if hasattr(server, "close_clients"):
                server.close_clients()
            try:
                await asyncio.wait_for(server.wait_closed(), timeout=3.0)
            except TimeoutError:
                if hasattr(server, "abort_clients"):
                    server.abort_clients()

    async def push_raw_adv(self, ble_mac: str, rssi: int, raw_ad: bytes) -> None:
        if self._client_send is None:
            return
        adv_pb = (
            pb_field_varint(1, mac_str_to_int(ble_mac))
            + pb_field_sint32(2, rssi)
            + pb_field_varint(3, 0, force=True)
            + pb_field_bytes(4, raw_ad)
        )
        await self._client_send(MSG_BLE_RAW_ADV_RESP, pb_field_bytes(1, adv_pb))

    async def push_gatt_notify(self, ble_mac: str, handle: int, data: bytes) -> None:
        if self._client_send is None:
            return
        pb = (
            pb_field_varint(1, mac_str_to_int(ble_mac))
            + pb_field_varint(2, handle)
            + pb_field_bytes(3, data)
        )
        await self._client_send(MSG_BLE_GATT_NOTIFY_DATA_RESP, pb)

    async def push_scanner_state(self, state: int = 2, mode: int = 1, configured_mode: int = 1) -> None:
        if self._client_send is None:
            return
        pb = (
            pb_field_varint(1, state, force=True)
            + pb_field_varint(2, mode, force=True)
            + pb_field_varint(3, configured_mode, force=True)
        )
        await self._client_send(MSG_BLE_SCANNER_STATE_RESP, pb)

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._client_writers.add(writer)
        enc_cs = None
        dec_cs = None
        try:
            if self.noise_psk is not None:
                # Read ClientHello [0x01, 0x00, 0x00]
                ch = await reader.readexactly(3)
                if ch != b"\x01\x00\x00":
                    return
                # Send ServerHello [0x01][len][0x01 + name\0 + mac\0]
                sh_body = b"\x01" + self.name.encode() + b"\x00AA:BB:CC:DD:EE:01\x00"
                writer.write(bytes((0x01, (len(sh_body) >> 8) & 0xFF, len(sh_body) & 0xFF)) + sh_body)
                await writer.drain()

                # Read Handshake msg 1
                hdr = await reader.readexactly(3)
                flen = (hdr[1] << 8) | hdr[2]
                hs1 = await reader.readexactly(flen)
                hs = NoiseNNpsk0Handshake(self.noise_psk, initiator=False)
                try:
                    hs.read_message_1(hs1[1:])
                except Exception:
                    err = b"\x01Handshake MAC failure"
                    writer.write(bytes((0x01, 0, len(err))) + err)
                    await writer.drain()
                    return
                msg2, enc_cs, dec_cs = hs.write_message_2(b"")
                resp = b"\x00" + msg2
                writer.write(bytes((0x01, (len(resp) >> 8) & 0xFF, len(resp) & 0xFF)) + resp)
                await writer.drain()

            async def send_pkt(mtype: int, payload: bytes) -> None:
                if enc_cs is not None:
                    hdr4 = struct.pack(">HH", mtype, len(payload))
                    ct = enc_cs.encrypt_with_ad(b"", hdr4 + payload)
                    writer.write(bytes((0x01, (len(ct) >> 8) & 0xFF, len(ct) & 0xFF)) + ct)
                else:
                    writer.write(b"\x00" + pb_encode_varint(len(payload)) + pb_encode_varint(mtype) + payload)
                await writer.drain()

            self._client_send = send_pkt

            while True:
                if dec_cs is not None:
                    hdr = await reader.readexactly(3)
                    flen = (hdr[1] << 8) | hdr[2]
                    ct = await reader.readexactly(flen)
                    pt = dec_cs.decrypt_with_ad(b"", ct)
                    mtype = (pt[0] << 8) | pt[1]
                    payload = pt[4:]
                else:
                    pre = await reader.readexactly(1)
                    if pre != b"\x00":
                        return
                    # varint len + varint type
                    bg_tasks_attr = getattr(self, "_bg_tasks", None)
                    if bg_tasks_attr is None:
                        self._bg_tasks: set[asyncio.Task[object]] = set()
                    buf = bytearray()
                    for _ in range(2):
                        while True:
                            b = await reader.readexactly(1)
                            buf.append(b[0])
                            if (b[0] & 0x80) == 0:
                                break
                    mlen, pos = pb_decode_varint(buf, 0)
                    mtype, _ = pb_decode_varint(buf, pos)
                    payload = await reader.readexactly(mlen) if mlen else b""

                if mtype == MSG_HELLO_REQ:
                    resp = pb_field_varint(1, 1) + pb_field_varint(2, 10) + pb_field_str(4, self.name)
                    if self.keepalive_interval > 0:
                        resp += pb_field_varint(5, self.keepalive_interval)
                    await send_pkt(MSG_HELLO_RESP, resp)
                elif mtype == MSG_PING_REQ:
                    await send_pkt(MSG_PING_RESP, b"")
                elif mtype == MSG_DEVICE_INFO_REQ:
                    resp = (
                        pb_field_str(2, self.name)
                        + pb_field_str(3, "AA:BB:CC:DD:EE:01")
                        + pb_field_str(4, "2026.1.0")
                        + pb_field_varint(15, self.feature_flags)
                    )
                    await send_pkt(MSG_DEVICE_INFO_RESP, resp)
                elif mtype == MSG_LIST_ENTITIES_REQ:
                    if self.expose_adv_tx_service:
                        svc = pb_field_str(1, "send_mesh_pdu") + pb_field_fixed32(2, 0x11223344)
                        await send_pkt(MSG_LIST_ENTITIES_SERVICE_RESP, svc)
                    await send_pkt(MSG_LIST_ENTITIES_DONE, b"")
                elif mtype == MSG_BLE_CONN_FREE_SUB_REQ:
                    await send_pkt(MSG_BLE_CONN_FREE_RESP, pb_field_varint(1, 3) + pb_field_varint(2, 3))
                elif mtype == MSG_BLE_SUB_ADV_REQ:
                    self.ble_sub_adv_count += 1
                    if self.emit_scanner_state_on_sub:
                        await self.push_scanner_state(2, 1, 1)
                elif mtype == MSG_BLE_DEVICE_REQ:
                    addr, rtype = 0, 0
                    for f, w, v in pb_iter_fields(payload):
                        if f == 1 and w == 0:
                            addr = int(v)  # type: ignore[arg-type]
                        elif f == 2 and w == 0:
                            rtype = int(v)  # type: ignore[arg-type]
                    if rtype == BLE_REQ_DISCONNECT:
                        self.ble_disconnects.append(addr)
                        resp = pb_field_varint(1, addr) + pb_field_varint(2, 0) + pb_field_varint(3, 23)
                        await send_pkt(MSG_BLE_DEVICE_CONN_RESP, resp)
                    elif rtype in (0, 4, 5) and self._fail_connect_errors:
                        err_code = self._fail_connect_errors.pop(0)
                        resp = (
                            pb_field_varint(1, addr)
                            + pb_field_varint(2, 0)
                            + pb_field_varint(3, 23)
                            + pb_field_varint(4, err_code)
                        )
                        await send_pkt(MSG_BLE_DEVICE_CONN_RESP, resp)
                    else:
                        connected = rtype in (0, 4, 5)
                        resp = pb_field_varint(1, addr) + pb_field_varint(2, 1 if connected else 0) + pb_field_varint(3, 69)
                        await send_pkt(MSG_BLE_DEVICE_CONN_RESP, resp)
                elif mtype == MSG_BLE_GATT_SERVICES_REQ:
                    addr = next(int(v) for f, w, v in pb_iter_fields(payload) if f == 1 and w == 0)
                    cccd_14 = pb_field_varint(2, 15) + pb_field_varint(3, 0x2902)
                    ch_in = pb_field_varint(2, 11) + pb_field_varint(5, 0x2ADD)
                    ch_out = pb_field_varint(2, 14) + (b"" if self.omit_cccd else pb_field_bytes(4, cccd_14)) + pb_field_varint(5, 0x2ADE)
                    svc = (
                        pb_field_varint(2, 10)
                        + pb_field_bytes(3, ch_in)
                        + pb_field_bytes(3, ch_out)
                        + pb_field_varint(4, 0x1828)
                    )
                    resp_svcs = pb_field_varint(1, addr) + pb_field_bytes(2, svc)
                    if self.expose_prov_service:
                        cccd_24 = pb_field_varint(2, 25) + pb_field_varint(3, 0x2902)
                        p_in = pb_field_varint(2, 21) + pb_field_varint(5, 0x2ADB)
                        p_out = pb_field_varint(2, 24) + pb_field_bytes(4, cccd_24) + pb_field_varint(5, 0x2ADC)
                        psvc = (
                            pb_field_varint(2, 20)
                            + pb_field_bytes(3, p_in)
                            + pb_field_bytes(3, p_out)
                            + pb_field_varint(4, 0x1827)
                        )
                        resp_svcs += pb_field_bytes(2, psvc)
                    await send_pkt(MSG_BLE_GATT_SERVICES_RESP, resp_svcs)
                    await send_pkt(MSG_BLE_GATT_SERVICES_DONE, pb_field_varint(1, addr))
                elif mtype == MSG_BLE_GATT_NOTIFY_REQ:
                    addr, handle = 0, 0
                    for f, _w, v in pb_iter_fields(payload):
                        if f == 1:
                            addr = int(v)  # type: ignore[arg-type]
                        elif f == 2:
                            handle = int(v)  # type: ignore[arg-type]
                    await send_pkt(MSG_BLE_GATT_NOTIFY_RESP, pb_field_varint(1, addr) + pb_field_varint(2, handle))
                elif mtype == MSG_BLE_GATT_WRITE_DESC_REQ:
                    addr, handle, data = 0, 0, b""
                    for f, _w, v in pb_iter_fields(payload):
                        if f == 1:
                            addr = int(v)  # type: ignore[arg-type]
                        elif f == 2:
                            handle = int(v)  # type: ignore[arg-type]
                        elif f == 3:
                            data = v  # type: ignore[assignment]
                    self.written_descriptors.append((addr, handle, data))
                    await send_pkt(MSG_BLE_GATT_WRITE_RESP, pb_field_varint(1, addr) + pb_field_varint(2, handle))
                elif mtype == MSG_BLE_GATT_WRITE_REQ:
                    addr, handle, resp_req, data = 0, 0, False, b""
                    for f, _w, v in pb_iter_fields(payload):
                        if f == 1:
                            addr = int(v)  # type: ignore[arg-type]
                        elif f == 2:
                            handle = int(v)  # type: ignore[arg-type]
                        elif f == 3:
                            resp_req = bool(v)
                        elif f == 4:
                            data = v  # type: ignore[assignment]
                    self.written_gatt.append((addr, handle, data))
                    if resp_req:
                        await send_pkt(MSG_BLE_GATT_WRITE_RESP, pb_field_varint(1, addr) + pb_field_varint(2, handle))
                    if self.on_gatt_write is not None:
                        res = self.on_gatt_write(addr, handle, data)
                        if asyncio.iscoroutine(res):
                            t = asyncio.create_task(res)
                            self._bg_tasks.add(t)
                            t.add_done_callback(self._bg_tasks.discard)
                elif mtype == MSG_EXECUTE_SERVICE_REQ:
                    skey, sarg = 0, ""
                    for f, w, v in pb_iter_fields(payload):
                        if f == 1 and w == 5:
                            skey = struct.unpack("<I", v)[0]  # type: ignore[arg-type]
                        elif f == 2 and w == 2:
                            for af, aw, av in pb_iter_fields(v):  # type: ignore[arg-type]
                                if af == 4 and aw == 2:
                                    sarg = av.decode("utf-8")  # type: ignore[union-attr]
                    self.executed_services.append((skey, sarg))
        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError):
            pass
        finally:
            self._client_writers.discard(writer)
            writer.close()


class TestEspHomeApiLoopback(unittest.IsolatedAsyncioTestCase):
    async def _run_full_flow(self, *, encrypted: bool) -> None:
        psk_raw = os.urandom(32) if encrypted else None
        psk_b64 = base64.b64encode(psk_raw).decode("ascii") if psk_raw else ""
        srv = FakeEspHomeServer(noise_psk=psk_raw)
        port = await srv.start()

        advs = []
        notifies = []
        client = EspHomeProxyClient(
            "127.0.0.1",
            port,
            noise_psk=psk_b64,
            on_raw_adv=lambda _n, adv: advs.append(adv),
            on_gatt_notify=lambda _n, addr, h, data: notifies.append((addr, h, data)),
        )
        try:
            info = await client.connect(timeout=5.0)
            self.assertEqual(info.name, "esp-livingroom")
            self.assertEqual(info.esphome_version, "2026.1.0")
            self.assertTrue(client.supports_adv_tx)

            await client.subscribe_bluetooth()
            await asyncio.sleep(0.05)

            # Raw BLE Advertisement streaming
            ble_mac = "11:22:33:44:55:66"
            svc_data = b"\x00\xaa\xbb\xcc\xdd\xee\xff\x01\x02"
            raw_ad = bytes([1 + 2 + len(svc_data), 0x16]) + struct.pack("<H", 0x1828) + svc_data
            await srv.push_raw_adv(ble_mac, -55, raw_ad)
            await asyncio.sleep(0.05)
            self.assertEqual(len(advs), 1)
            self.assertEqual(advs[0].mac, ble_mac)
            self.assertEqual(advs[0].rssi, -55)
            self.assertEqual(advs[0].mesh_proxy_data, svc_data)

            # GATT Connect -> Get Services -> Start Notify -> Write -> Receive Notify
            addr_int = mac_str_to_int(ble_mac)
            mtu = await client.ble_connect(addr_int)
            self.assertEqual(mtu, 69)

            svcs = await client.ble_get_services(addr_int)
            self.assertEqual(len(svcs), 1)
            self.assertEqual(svcs[0].uuid, GATT_PROXY_SERVICE_UUID)
            ch_map = {c.uuid: c for c in svcs[0].characteristics}
            self.assertEqual(ch_map[GATT_PROXY_DATA_IN_UUID].handle, 11)
            self.assertEqual(ch_map[GATT_PROXY_DATA_OUT_UUID].handle, 14)
            self.assertEqual(ch_map[GATT_PROXY_DATA_OUT_UUID].cccd_handle, 15)

            await client.ble_start_notify(addr_int, 14)
            await client.ble_write_descriptor(addr_int, 15, b"\x01\x00")
            self.assertEqual(srv.written_descriptors[-1], (addr_int, 15, b"\x01\x00"))
            await client.ble_write_gatt(addr_int, 11, b"\x00\xde\xad\xbe\xef", response=True)
            self.assertEqual(srv.written_gatt[-1], (addr_int, 11, b"\x00\xde\xad\xbe\xef"))

            await srv.push_gatt_notify(ble_mac, 14, b"\x00\xca\xfe")
            await asyncio.sleep(0.05)
            self.assertEqual(notifies[-1], (addr_int, 14, b"\x00\xca\xfe"))

            # Optional 0x2A ADV-Bearer TX service invocation
            ok = await client.send_adv_mesh_pdu(bytes(range(16)))
            self.assertTrue(ok)
            await asyncio.sleep(0.05)
            self.assertEqual(srv.executed_services[-1], (0x11223344, bytes(range(16)).hex()))
        finally:
            await client.close()
            await srv.stop()

    async def test_plaintext_full_flow(self) -> None:
        await self._run_full_flow(encrypted=False)

    async def test_noise_nnpsk0_full_flow(self) -> None:
        await self._run_full_flow(encrypted=True)

    async def test_noise_wrong_psk_rejected(self) -> None:
        srv = FakeEspHomeServer(noise_psk=os.urandom(32))
        port = await srv.start()
        wrong_psk = base64.b64encode(os.urandom(32)).decode("ascii")
        client = EspHomeProxyClient("127.0.0.1", port, noise_psk=wrong_psk)
        try:
            with self.assertRaises(EspHomeApiError):
                await client.connect(timeout=5.0)
        finally:
            await client.close()
            await srv.stop()

    async def test_keepalive_scanner_state_watchdog_and_hci_0x3e_error(self) -> None:
        srv = FakeEspHomeServer(
            name="esp-v08",
            keepalive_interval=45,
            feature_flags=0x3F | FEATURE_STATE_AND_MODE,
            emit_scanner_state_on_sub=False,
            fail_connect_errors=[BLE_HCI_ERR_CONN_FAIL_TO_ESTABLISH],
        )
        port = await srv.start()
        scanner_events: list[tuple[str, int, int, int]] = []
        client = EspHomeProxyClient(
            "127.0.0.1",
            port,
            name="esp-v08",
            on_scanner_state=lambda n, st, m, cm: scanner_events.append((n, st, m, cm)),
        )
        client._sub_retry_delays = (0.03, 0.05)
        try:
            await client.connect(timeout=5.0)
            # 1. HelloResponse.keepalive_interval adaptive ping/pong calculation
            self.assertEqual(client.server_keepalive_interval, 45)
            self.assertEqual(client._effective_ping_timing(), (45.0, 67.5))
            client.server_keepalive_interval = 5
            self.assertEqual(client._effective_ping_timing(), (15.0, 22.5))
            client.server_keepalive_interval = 300
            self.assertEqual(client._effective_ping_timing(), (300.0, 300.0))
            client.server_keepalive_interval = 0
            self.assertEqual(client._effective_ping_timing(), (15.0, 8.0))
            self.assertTrue(client.supports_scanner_state)

            # 2. Missing msg 126 sets subscription_conflict & triggers resubscribe watchdog;
            #    receiving msg 126 clears conflict and stops watchdog
            await client.subscribe_bluetooth()
            await asyncio.sleep(0.08)
            self.assertTrue(client.subscription_conflict)
            self.assertFalse(client.subscription_confirmed)
            self.assertGreaterEqual(srv.ble_sub_adv_count, 2)

            await srv.push_scanner_state(state=2, mode=1, configured_mode=1)
            await asyncio.sleep(0.05)
            self.assertTrue(client.subscription_confirmed)
            self.assertFalse(client.subscription_conflict)
            self.assertEqual(client.scanner_state, 2)
            self.assertEqual(client.scanner_mode, 1)
            self.assertEqual(client.scanner_configured_mode, 1)
            self.assertEqual(scanner_events[-1], ("esp-v08", 2, 1, 1))
            self.assertIsNone(client._sub_watchdog_task)

            # 2b. Watchdog stops after _sub_max_retries instead of hijacking HA's active slot forever
            srv.ble_sub_adv_count = 0
            client._sub_max_retries = 2
            client._sub_retry_delays = (0.02, 0.02)
            await client.subscribe_bluetooth()
            await asyncio.sleep(0.10)
            self.assertTrue(client.subscription_conflict)
            self.assertFalse(client.subscription_confirmed)
            self.assertEqual(srv.ble_sub_adv_count, 3)  # 1 initial + 2 retries
            self.assertIsNone(client._sub_watchdog_task)
            await srv.push_scanner_state(state=2, mode=1, configured_mode=1)
            await asyncio.sleep(0.03)
            self.assertTrue(client.subscription_confirmed)
            self.assertFalse(client.subscription_conflict)

            # 3. HCI 0x3E failure captures last_ble_error and EspHomeApiError.error_code
            addr_int = mac_str_to_int("AA:BB:CC:00:00:3E")
            with self.assertRaises(EspHomeApiError) as ctx:
                await client.ble_connect(addr_int, timeout=5.0)
            self.assertEqual(ctx.exception.error_code, BLE_HCI_ERR_CONN_FAIL_TO_ESTABLISH)
            self.assertIn("0x3E", str(ctx.exception))
            self.assertEqual(client.last_ble_error, BLE_HCI_ERR_CONN_FAIL_TO_ESTABLISH)
        finally:
            await client.close()
            await srv.stop()


if __name__ == "__main__":
    unittest.main()
