"""Unified single-process daemon tying ESPHome proxies, Mesh engine, MiBeacon, MQTT & Web UI."""
from __future__ import annotations

import asyncio
import collections
import logging
import time
from datetime import datetime
from pathlib import Path

from . import __version__
from .ble_bleak import LocalBleakBackend
from .esphome_pool import EspHomeProxyPool, ProxyConfig, discover_esphome_mdns
from .ha_mqtt import HaMqttBridge
from .key_store import KeyStore
from .mesh_crypto import MeshEngine
from .mibeacon import (
    ParsedBleAdv,
    decode_mibeacon_eid,
    decrypt_mibeacon,
    parse_mibeacon,
    parse_mibeacon_objects,
)
from .web_ui import create_web_server, start_web_thread

_LOGGER = logging.getLogger(__name__)


class BridgeApp:
    """Main runtime coordinator for standalone / Docker / HAOS Add-on mode."""

    def __init__(self, config_path: str | Path) -> None:
        self.store = KeyStore(config_path)
        self.mesh = MeshEngine()
        self._loop: asyncio.AbstractEventLoop | None = None
        self.pool = EspHomeProxyPool(
            self.mesh,
            on_mesh_event=self._on_mesh_event,
            on_mibeacon_adv=self._on_mibeacon_adv,
        )
        self.local_ble: LocalBleakBackend | None = None
        self.mqtt = HaMqttBridge(
            self.store.config["mqtt"],
            on_mesh_command=self._on_mqtt_command,
        )
        self._web_server = None
        self._recent_events: collections.deque[dict] = collections.deque(maxlen=60)
        self._mb_last_cnt: dict[str, int] = {}
        self._mb_readings: dict[str, dict[str, object]] = {}

        self.reload_mesh_config()

    def _log_event(self, kind: str, summary: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self._recent_events.append({"ts": ts, "kind": kind, "summary": summary})

    def reload_mesh_config(self) -> bool:
        m = self.store.config["mesh"]
        self.mesh.devices_by_did.clear()
        self.mesh.devices_by_mac.clear()
        self.mesh.addr_to_dev.clear()
        ok = False
        if m.get("net_key") and m.get("app_key"):
            ok = self.mesh.configure(
                net_key_hex=str(m["net_key"]),
                app_key_hex=str(m["app_key"]),
                iv_index=int(m.get("iv_index", 0)),
                unicast_address=int(m.get("unicast_address", 1)),
                seq=int(m.get("seq", 1)),
            )
        else:
            self.mesh.keys_ready = False
        for dev in self.store.mesh_devices():
            self.mesh.register_device(dev)
            self.mqtt.register_mesh_device(dev)
        return ok

    async def reload_proxies(self) -> None:
        proxies = [
            ProxyConfig(
                host=str(p.get("host") or ""),
                port=int(p.get("port") or 6053),
                noise_psk=str(p.get("noise_psk") or ""),
                name=str(p.get("name") or ""),
                enabled=bool(p.get("enabled", True)),
            )
            for p in self.store.config.get("proxies", [])
            if isinstance(p, dict)
        ]
        self.pool.set_proxies(proxies)

    def _on_mesh_event(self, evt: dict) -> None:
        kind = str(evt.get("kind") or "")
        bearer = str(evt.get("bearer") or "mesh")
        proxy = str(evt.get("proxy") or "")
        if kind in ("mesh_beacon", "proxy_filter_status"):
            self._log_event("mesh", f"{kind} via {proxy}: {evt}")
            return
        dev, props, ev_out = self.mesh.resolve_decoded_event(evt, time.monotonic())
        if dev is None:
            return
        for prop in props:
            self.mqtt.publish_mesh_state(dev, int(prop["siid"]), int(prop["piid"]), prop["value"])
            self._log_event(
                bearer,
                f"{dev.name} (0x{dev.pri_address:04X}) {prop['siid']}:{prop['piid']}={prop['value']} via {proxy}",
            )
        if ev_out is not None:
            self._log_event(
                bearer,
                f"{dev.name} event {ev_out['siid']}:{ev_out['eiid']} ({ev_out['data_hex']}) via {proxy}",
            )

    def _on_mibeacon_adv(self, proxy_key: str, adv: ParsedBleAdv) -> None:
        if adv.mibeacon_raw is None:
            return
        frame = parse_mibeacon(adv.mibeacon_raw, rssi=adv.rssi, fallback_mac=adv.mac)
        if frame is None or not frame.has_object:
            return
        known = self.store.mibeacon_keys_by_mac().get(frame.mac)
        bkey = bytes.fromhex(known["beaconkey"]) if (known and known.get("beaconkey")) else b""
        if frame.is_encrypted and not bkey:
            return
        dec = decrypt_mibeacon(frame, bkey)
        if dec is None:
            return
        plaintext, full_cnt = dec
        if self._mb_last_cnt.get(frame.mac) == full_cnt:
            return
        self._mb_last_cnt[frame.mac] = full_cnt

        objs = parse_mibeacon_objects(plaintext)
        if not objs:
            return
        name = str(known.get("name")) if known else f"MiBeacon {frame.mac[-5:]}"
        did = str(known.get("did")) if known else f"ble_{frame.mac.replace(':', '').lower()}"
        model = str(known.get("model", "")) if known else f"pdid_{frame.pdid}"
        bucket = self._mb_readings.setdefault(frame.mac, {})
        for obj in objs:
            for key, val, comp, meta in decode_mibeacon_eid(obj.eid, obj.edata):
                bucket[key] = val
                self.mqtt.publish_mibeacon_reading(did, name, key, val, comp, meta, model=model)
                self._log_event("mibeacon", f"{name} ({frame.mac}) {key}={val} via {proxy_key}")

    def _on_mqtt_command(self, did: str, siid: int, piid: int, value: object) -> None:
        if self._loop is None:
            return
        asyncio.run_coroutine_threadsafe(self.send_mesh_property(did, siid, piid, value), self._loop)

    async def send_mesh_property(self, did: str, siid: int, piid: int, value: object) -> bool:
        pdus = self.mesh.build_set_property_pdus(did, siid, piid, value, ack=True)
        if not pdus:
            return False
        sent = await self.pool.send_mesh_pdus(pdus)
        if not sent and self.local_ble is not None:
            sent = await self.local_ble.send_mesh_pdus(pdus)
        if sent:
            dev = self.mesh.devices_by_did.get(did)
            if dev is not None:
                dev.last_values[(siid, piid)] = value
                self.mqtt.publish_mesh_state(dev, siid, piid, value)
            self._log_event("tx", f"set {did} {siid}:{piid}={value}")
        return sent

    def discover_esphome(self, timeout: float = 2.0) -> list[dict]:
        return [
            {"name": d.name, "host": d.host, "port": d.port, "mac": d.mac, "board": d.board}
            for d in discover_esphome_mdns(timeout=timeout)
        ]

    def status_snapshot(self) -> dict:
        mb_list = []
        for d in self.store.redacted_config()["mibeacon"]["devices"]:
            item = dict(d)
            item["readings"] = dict(self._mb_readings.get(d["mac"], {}))
            mb_list.append(item)
        return {
            "version": __version__,
            "config": self.store.redacted_config(),
            "pool": self.pool.snapshot(),
            "mesh": {
                "keys_ready": self.mesh.keys_ready,
                "network_id": self.mesh.network_id.hex() if self.mesh.keys_ready else "",
                "nid": self.mesh.nid,
                "aid": self.mesh.aid,
                "iv_index": self.mesh.iv_index,
                "unicast_address": self.mesh.unicast_address,
                "devices": [d.to_dict() for d in self.mesh.devices_by_did.values()],
            },
            "mibeacon": mb_list,
            "mqtt": {
                "connected": self.mqtt.connected,
                "published": self.mqtt.published,
                "commands_rx": self.mqtt.commands_rx,
                "last_error": self.mqtt.last_error,
            },
            "recent_events": list(self._recent_events),
        }

    async def start(self, *, enable_web: bool = True) -> None:
        self._loop = asyncio.get_running_loop()
        await self.reload_proxies()
        await self.pool.start()

        local_cfg = self.store.config.get("local_ble", {})
        if local_cfg.get("enabled"):
            self.local_ble = LocalBleakBackend(
                self.mesh,
                adapter=str(local_cfg.get("adapter") or ""),
                on_mesh_event=self._on_mesh_event,
                on_mibeacon_adv=self._on_mibeacon_adv,
            )
            await self.local_ble.start()

        self.mqtt.start()

        if enable_web:
            web_cfg = self.store.config.get("web", {})
            whost = str(web_cfg.get("host") or "0.0.0.0")
            wport = int(web_cfg.get("port") or 18090)
            self._web_server = create_web_server(self, self._loop, whost, wport)
            start_web_thread(self._web_server)
            _LOGGER.info("Web UI listening on http://%s:%d", whost, wport)

    async def stop(self) -> None:
        if self._web_server is not None:
            self._web_server.shutdown()
            self._web_server.server_close()
            self._web_server = None
        self.mqtt.stop()
        if self.local_ble is not None:
            await self.local_ble.stop()
            self.local_ble = None
        await self.pool.stop()
        # Persist latest Mesh seq & iv_index safely
        if self.mesh.keys_ready:
            self.store.config["mesh"]["seq"] = self.mesh.seq
            self.store.config["mesh"]["iv_index"] = self.mesh.iv_index
            try:
                self.store.save()
            except OSError:
                pass
