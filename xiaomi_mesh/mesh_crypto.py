"""SIG BLE Mesh 1.0, Xiaomi Mesh 2.0 & Multi-Brand Cryptography, GATT Proxy & 0x2A ADV Engine.

Implements Bluetooth SIG Mesh Profile v1.0.1 cryptography, GATT Proxy (`0x1828`)
SAR framing/filtering, passive `AD Type 0x2A`/`0x2B` RX & TX, SIG Mesh lighting/switch
models (`OnOff`/`Level`/`Lightness`/`CTL`/`HSL`), Xiaomi `0x038F` Vendor Model MIoT-Spec,
and shared post-command acknowledgment verification.
"""
from __future__ import annotations

def _load_split_part(_part: str, _g: dict) -> None:
    import pathlib as _pl
    _base = _pl.Path(_g.get("__xiaomi_mesh_dir__") or _g["__file__"]).resolve()
    if _base.is_file():
        _base = _base.parent
    _p = _base / f"{_part}.py"
    _prev = _g.get("__load_split_active__")
    _g["__load_split_active__"] = True
    try:
        exec(compile(_p.read_bytes(), str(_p), "exec"), _g)
    finally:
        if _prev is None:
            _g.pop("__load_split_active__", None)
        else:
            _g["__load_split_active__"] = _prev


import asyncio
import collections
import contextlib
import functools
import hmac
import logging
import math
import os
import re
import struct
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from . import protocol_core as _pc

try:
    from ._native_loader import load_native
except ImportError:
    from ..core._native_loader import load_native
_load_split_part('_mesh_crypto_part_6', globals())
_load_split_part('_mesh_crypto_part_7', globals())


_load_split_part('_mesh_crypto_meshengine_1_1', globals())
_load_split_part('_mesh_crypto_meshengine_2_2', globals())
_load_split_part('_mesh_crypto_meshengine_3_3', globals())
_load_split_part('_mesh_crypto_meshengine_4_4', globals())
_load_split_part('_mesh_crypto_meshengine_5_5', globals())
class MeshEngine(_MeshEngineSplitMixin1, _MeshEngineSplitMixin2, _MeshEngineSplitMixin3, _MeshEngineSplitMixin4, _MeshEngineSplitMixin5):
    """Unified SIG BLE Mesh 1.0 / Xiaomi Mesh 2.0 cryptographic & state engine.

    Handles GATT Proxy (`0x1828` / `0x2ADD` / `0x2ADE`) SAR PDUs, passive `0x2A`/`0x2B`
    ADV RX/TX with `(src, iv_index, seq)` replay protection, and Foundation Config PDUs.
    """
    __slots__ = (
        "_app_ccm4",
        "_app_ccm8",
        "_derived_rule_cache",
        "_enc_ccm4",
        "_enc_ccm8",
        "_id_enc",
        "_id_in",
        "_id_out",
        "_last_beacon22",
        "_last_iv_probe_ts",
        "_net_dedup",
        "_node_id_miss_cache",
        "_node_id_probe_ts",
        "_pending_rebinds",
        "_pending_seg_acks",
        "_priv_enc",
        "_priv_in",
        "_priv_out",
        "_raw_adv_dedup",
        "_registered_seen_ts",
        "_registered_spans",
        "_replay",
        "_sar",
        "_segs",
        "_sig_lightness_pct_seen",
        "_sig_lightness_u16_seen",
        "_sig_lightness_u16_tx_ts",
        "_tid",
        "_tx_segs",
        "_unprov_seen_ts",
        "last_adv_dedup_hit",
        "addr_to_dev",
        "aid",
        "app_key",
        "beacon_key",
        "detected_iv_index",
        "dev_keys_by_addr",
        "devices_by_did",
        "devices_by_mac",
        "enc_key",
        "identity_key",
        "iv_index",
        "iv_update_in_progress",
        "keys_ready",
        "last_error",
        "net_key",
        "network_id",
        "nid",
        "priv_key",
        "recent_unknown_sources",
        "rules_by_notify",
        "rules_by_pdid",
        "topology_version",
        "rx_adv_app_failed",
        "rx_adv_decrypted",
        "rx_adv_foreign_nid",
        "rx_adv_mic_failed",
        "rx_adv_pdus",
        "rx_adv_unmatched",
        "rx_pdus",
        "seq",
        "suggested_iv_index",
        "tx_pdus",
        "unicast_address",
    )
    def __init__(self) -> None:
        self.clear()


@dataclass(slots=True)
class PendingCommandVerify:
    """In-flight post-command state confirmation entry."""

    key: tuple[str, int, int]
    did: str
    siid: int
    piid: int
    category: str
    target: Any
    max_retries: int
    event: asyncio.Event = field(default_factory=asyncio.Event)
    matched: bool = False
    received_any: bool = False
    last_reported: Any = None
    cancelled: bool = False
    task: asyncio.Task[None] | None = None


class AsyncCommandVerifier:
    """Shared async post-command ACK verification, retry, and fallback GET coordinator."""

    __slots__ = ("pending", "stats", "tasks")

    def __init__(self) -> None:
        self.pending: dict[tuple[str, int, int], PendingCommandVerify] = {}
        self.tasks: set[asyncio.Task[None]] = set()
        self.stats: dict[str, int] = {
            "confirmed": 0,
            "retries": 0,
            "recovered": 0,
            "queries": 0,
            "mismatches": 0,
            "unacked": 0,
        }

    def prepare(
        self,
        did: str,
        siid: int,
        piid: int,
        *,
        category: str,
        target: Any,
        max_retries: int,
    ) -> PendingCommandVerify:
        """Register a pending verification before TX so synchronous ACKs are captured."""
        self.cancel(did, siid, piid)
        key = (did, siid, piid)
        entry = PendingCommandVerify(
            key=key,
            did=did,
            siid=siid,
            piid=piid,
            category=category,
            target=target,
            max_retries=max(0, int(max_retries)),
        )
        self.pending[key] = entry
        return entry

    def discard(self, entry: PendingCommandVerify | None) -> None:
        """Remove `entry` if it is still the active entry for its `(did, siid, piid)` key."""
        if entry is not None and self.pending.get(entry.key) is entry:
            self.pending.pop(entry.key, None)

    def cancel(self, did: str, siid: int | None = None, piid: int | None = None) -> None:
        """Cancel pending verification entries for a device or specific property."""
        if siid is not None and piid is not None:
            prev = self.pending.pop((did, siid, piid), None)
            if prev is not None:
                prev.cancelled = True
                prev.event.set()
                if prev.task is not None and not prev.task.done():
                    prev.task.cancel()
            return
        for key in [k for k in self.pending if k[0] == did]:
            prev = self.pending.pop(key, None)
            if prev is not None:
                prev.cancelled = True
                prev.event.set()
                if prev.task is not None and not prev.task.done():
                    prev.task.cancel()

    def clear(self) -> None:
        """Cancel all running verification tasks and reset pending waiters."""
        for prev in list(self.pending.values()):
            prev.cancelled = True
            prev.event.set()
        self.pending.clear()
        for task in list(self.tasks):
            if not task.done():
                task.cancel()
        self.tasks.clear()

    def observe_property(self, did: str, siid: int, piid: int, value: Any) -> None:
        """Record a property update and wake matching pending command verification."""
        pend = self.pending.get((did, siid, piid))
        if pend is None:
            return
        pend.received_any = True
        pend.last_reported = value
        if mesh_values_match(value, pend.target, category=pend.category, piid=piid):
            pend.matched = True
            pend.event.set()

    def observe_properties(self, did: str, props: list[dict]) -> None:
        """Wake matching pending command verifications from resolved Mesh property updates."""
        for p in props:
            siid = p.get("siid")
            piid = p.get("piid")
            if isinstance(siid, int) and isinstance(piid, int):
                self.observe_property(did, siid, piid, p.get("value", p.get("val")))

    def activate(
        self,
        entry: PendingCommandVerify,
        *,
        create_task: Callable[[Awaitable[None]], asyncio.Task[None]],
        ack_timeout_s: float,
        get_wait_s: float,
        send_retry: Callable[[PendingCommandVerify, int], Awaitable[bool | None]],
        send_get: Callable[[PendingCommandVerify], Awaitable[bool]],
        is_device_active: Callable[[], bool] | None = None,
        on_mismatch: Callable[[PendingCommandVerify], None] | None = None,
        on_unacked: Callable[[PendingCommandVerify], None] | None = None,
    ) -> bool:
        """Finalize immediate match or spawn background ACK retry + fallback GET verification."""
        if entry.matched:
            self.discard(entry)
            self.stats["confirmed"] += 1
            return True

        key = entry.key

        def _still_active() -> bool:
            return not entry.cancelled and self.pending.get(key) is entry

        async def _wait_match(timeout_s: float) -> bool:
            if entry.matched:
                return True
            if not _still_active():
                return False
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(entry.event.wait(), timeout=timeout_s)
            return entry.matched

        async def _verify() -> None:
            try:
                if await _wait_match(ack_timeout_s):
                    self.stats["confirmed"] += 1
                    return
                if not _still_active():
                    return
                retried_any = False
                for attempt in range(1, entry.max_retries + 1):
                    if entry.matched:
                        self.stats["confirmed"] += 1
                        if retried_any:
                            self.stats["recovered"] += 1
                        return
                    if not _still_active():
                        break
                    if is_device_active is not None and not is_device_active():
                        return
                    entry.received_any = False
                    entry.event.clear()
                    retry_res = await send_retry(entry, attempt)
                    if retry_res is None:
                        break
                    if retry_res:
                        retried_any = True
                        self.stats["retries"] += 1
                    if await _wait_match(ack_timeout_s):
                        self.stats["confirmed"] += 1
                        self.stats["recovered"] += 1
                        return
                    if not _still_active():
                        return
                if is_device_active is not None and not is_device_active():
                    return
                entry.received_any = False
                entry.event.clear()
                if await send_get(entry):
                    self.stats["queries"] += 1
                if await _wait_match(get_wait_s):
                    self.stats["confirmed"] += 1
                    if retried_any:
                        self.stats["recovered"] += 1
                    return
                if entry.received_any and _still_active():
                    self.stats["mismatches"] += 1
                    if on_mismatch is not None:
                        on_mismatch(entry)
                elif _still_active():
                    self.stats["unacked"] += 1
                    if on_unacked is not None:
                        on_unacked(entry)
            except asyncio.CancelledError:
                return
            finally:
                self.discard(entry)

        task = create_task(_verify())
        entry.task = task
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return False
