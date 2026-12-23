"""Atomic 0600 configuration, key management, and Mesh/MiBeacon importer.

Supports three clean ways to obtain Xiaomi BLE Mesh & MiBeacon keys:
  1. Import from existing Xiaomi Hub / Xiaomi Gateway 3 / XiaomiHub JSON dump
     (`primary_netkey`, `ctl_appkey`, `iv_index`, `devices`, `bindkeys`).
  2. Manual paste of `NetKey` + `AppKey` + unicast addresses or MiBeacon `bindkey`s.
  3. Zero-cloud standalone mode: generate a fresh local random `NetKey` + `AppKey`
     (ideal for pure local Mesh networks with zero cloud dependency).

Security invariants:
  - Bounded `O_NOFOLLOW` JSON reads (`<= 256 KiB`).
  - Atomic `0600` config persistence (`tempfile.mkstemp` + `fsync` + `os.replace`).
  - Public API snapshots always redact `net_key`, `app_key`, `noise_psk`,
    `beaconkey`, and MQTT `password` (`has_*` booleans instead of raw secrets).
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


import contextlib
import json
import logging
import os
import re
import secrets
import stat
import tempfile
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .mesh_crypto import (
    MeshDevice,
    find_device_routing_conflicts,
    generate_local_mesh_keys,
    is_group_address,
    normalize_mac,
    parse_mesh_address,
    validate_device_unicast_span,
)
from .mesh_self_heal import (
    is_valid_gateway_ip,
    is_valid_miio_token,
    merge_gateway_lists,
    normalize_gateway_list,
    redact_gateway_list,
)
from ._native_loader import load_native
from .mibeacon import is_placeholder_beaconkey
_load_split_part('_key_store_part_3', globals())
_load_split_part('_key_store_part_4', globals())


_load_split_part('_key_store_keystore_1_1', globals())
_load_split_part('_key_store_keystore_2_2', globals())
class KeyStore(_KeyStoreSplitMixin1, _KeyStoreSplitMixin2):
    """Manages persistent 0600 configuration & secrets for `esphome-xiaomi-mesh`."""
    def __init__(self, path: str | Path, *, allow_corrupt_seq: bool = False) -> None:
        self.path = Path(path)
        self.seq_path = self.path.with_name(f"{self.path.stem}.seq.json")
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._seq_write_lock = threading.Lock()
        self._last_saved_raw: bytes | None = None
        self._last_saved_fsynced: bool = False
        self._persisted_seq_iv: tuple[int, int] | None = None
        self._seq_fsynced: bool = False
        self._last_seq_raw: bytes | None = None
        self.seq_journal_corrupt: bool = False
        self.seq_journal_error: str = ""
        self._allow_corrupt_seq: bool = bool(allow_corrupt_seq)
        self.config: dict = default_config()
        self._mb_cache: dict[str, tuple[dict, bytes]] | None = None
        self._suppressed_macs_cache: frozenset[str] | None = None
        self.load()
