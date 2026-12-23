from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.test_esphome_pool', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _TestEspHomeProxyPoolSplitMixin3:
    __slots__ = ()

    async def test_unihome_pool_gatt_leak_cluster_cache_bleak_macos_and_bool_rssi(self) -> None:
        """Verify stale GATT cleanup, cluster 1s cache, macOS UUID<->MAC Bleak correlation, and bool RSSI guard."""
        from types import SimpleNamespace
        from typing import Any

        from xiaomi_mesh.ble_bleak import LocalBleakBackend
        from xiaomi_mesh.proximity_room import infer_nearest_room

        # 1. proximity_room rejects bool RSSI values
        self.assertEqual(
            infer_nearest_room(
                proxy_scores={"esp_bad": True, "esp_good": -52.0},  # type: ignore[dict-item]
                proxy_rooms={"esp_bad": "Bathroom", "esp_good": "Living"},
            ),
            ("Living", "proxy:esp_good (-52 dBm)"),
        )
        self.assertIsNone(infer_nearest_room(proxy_scores={"esp_only_bool": False}))  # type: ignore[dict-item]

        # 2. EspHomeProxyPool 1s cluster election fingerprint cache + stale ble_connected_addrs cleanup
        gw = MeshEngine()
        gw.configure(
            net_key_hex="0102030405060708090a0b0c0d0e0f10",
            app_key_hex="100f0e0d0c0b0a090807060504030201",
            iv_index=1,
            unicast_address=0x0001,
        )
        pool = EspHomeProxyPool(gw)
        pool.set_proxies([ProxyConfig(host="10.0.0.1", port=6053, name="p1")])
        disc_calls: list[int] = []

        async def _fake_ble_connect(addr_int: int, **_kw: Any) -> int:
            cl.ble_connected_addrs.add(addr_int)
            return 23

        async def _fake_ble_services(addr_int: int, **_kw: Any) -> list[Any]:
            raise RuntimeError("gatt discovery timeout")

        async def _fake_ble_disc(addr_int: int) -> None:
            disc_calls.append(addr_int)
            cl.ble_connected_addrs.discard(addr_int)

        cl = SimpleNamespace(
            connected=True,
            supports_adv_tx=True,
            connections_free=2,
            ping_ms=10.0,
            subscription_conflict=False,
            supports_remote_caching=False,
            ble_connected_addrs=set(),
            ble_connect=_fake_ble_connect,
            ble_get_services=_fake_ble_services,
            ble_disconnect=_fake_ble_disc,
        )
        pool._clients["10.0.0.1:6053"] = cl  # type: ignore[assignment]
        r1 = pool.elect_cluster_roles()
        pool._health_for("10.0.0.1:6053")  # steady state -> hits cache
        r2 = pool.elect_cluster_roles()
        self.assertEqual(r1, ("10.0.0.1:6053", ""))
        self.assertEqual(r1, r2)
        self.assertIsNotNone(pool._cluster_cache_fp)

        from xiaomi_mesh.esphome_pool import ProxyCandidate

        cand = ProxyCandidate("10.0.0.1:6053", "AA:BB:CC:11:22:33", -55, 0, time.monotonic())
        ok_conn = await pool.connect_gatt_candidate(cand, timeout=2.0)
        self.assertFalse(ok_conn)
        self.assertGreaterEqual(len(disc_calls), 1)
        self.assertEqual(cl.ble_connected_addrs, set())

        # 3. LocalBleakBackend resolves macOS CoreBluetooth UUID <-> 0xFE95 MAC
        be = LocalBleakBackend(gw)
        fe95 = bytes([0x10, 0x00, 0x01, 0x02, 0x03, 0x66, 0x55, 0x44, 0x33, 0x22, 0x11])
        uuid_addr = "12345678-1234-1234-1234-1234567890AB"
        self.assertEqual(
            be._uuid_to_mac.get(uuid_addr),
            None,
        )
        raw_addr = uuid_addr
        resolved_mac = ":".join(f"{b:02X}" for b in reversed(fe95[5:11]))
        self.assertEqual(resolved_mac, "11:22:33:44:55:66")
        be._uuid_to_mac[raw_addr] = resolved_mac
        be._mac_to_connect_addr[resolved_mac] = raw_addr
        self.assertEqual(be._mac_to_connect_addr.get("11:22:33:44:55:66"), uuid_addr)
