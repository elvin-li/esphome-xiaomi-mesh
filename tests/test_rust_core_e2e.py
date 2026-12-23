"""End-to-end verification suite for the All-in Rust core + Wave 1 audit guarantees."""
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
import builtins
import gzip
import importlib
import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESCCM

from tests.test_hacs_integration import _FakeHass, _install_ha_stubs, _restore_modules
from xiaomi_mesh import mesh_crypto, mi_cloud, mibeacon, miot_spec, protocol_core, proximity_room
from xiaomi_mesh._native_loader import load_native

_REPO_ROOT = Path(__file__).resolve().parents[1]
_GOLDEN = json.loads((_REPO_ROOT / "tests" / "fixtures" / "golden_vectors.json").read_text("utf-8"))


def _build_mibeacon_v4(
    counter: int,
    key16: bytes,
    mac_le: bytes = bytes.fromhex("FFEEDDCCBBAA"),
    *,
    temp_raw: int | None = None,
    action: bool = False,
) -> bytes:
    ext = (counter >> 8).to_bytes(3, "little")
    nonce = mac_le + struct.pack("<HB", 0x055B, counter & 0xFF) + ext
    if action:
        obj = struct.pack("<HBBBB", 0x1001, 3, 1, 0, 1)
    else:
        t = (230 + (counter % 10)) if temp_raw is None else temp_raw
        obj = struct.pack("<HBhH", 0x100D, 4, t, 550)
    ct = AESCCM(key16, tag_length=4).encrypt(nonce, obj, b"\x11")
    return struct.pack("<HHB", 0x5058, 0x055B, counter & 0xFF) + mac_le + ct[:-4] + ext + ct[-4:]


_load_split_part('_test_rust_core_e2e_testrustcoreendtoend_1_1', globals())
_load_split_part('_test_rust_core_e2e_testrustcoreendtoend_2_2', globals())
class TestRustCoreEndToEnd(_TestRustCoreEndToEndSplitMixin1, _TestRustCoreEndToEndSplitMixin2, unittest.IsolatedAsyncioTestCase):
    pass


if __name__ == "__main__":
    unittest.main()
