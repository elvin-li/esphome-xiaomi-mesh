"""Unit tests for SIG BLE Mesh 1.0/2.0 crypto, 0x2B ADV, GATT Proxy SAR & Xiaomi 0x038F."""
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


import hashlib
import struct
import unittest
from pathlib import Path

from xiaomi_mesh.mesh_crypto import (
    MIOT_TYPE_BOOL,
    MIOT_TYPE_FLOAT,
    MIOT_TYPE_NUMBER,
    OP_CTL_SET_UNACK,
    OP_CTL_TEMP_SET_UNACK,
    OP_GEN_ONOFF_SET,
    OP_GEN_ONOFF_SET_UNACK,
    OP_GEN_ONOFF_STATUS,
    OP_LIGHTNESS_SET_UNACK,
    OP_LIGHTNESS_STATUS,
    OP_MIOT_EVENT,
    OP_MIOT_INDICATION,
    OP_MIOT_INDICATION_ACK,
    OP_MIOT_SET,
    OP_MIOT_SET_UNACK,
    OP_MIOT_STATUS,
    PROXY_CFG_SET_FILTER_TYPE,
    PROXY_FILTER_BLACKLIST,
    PROXY_MSG_CONFIG,
    PROXY_MSG_NETWORK,
    MeshDevice,
    MeshEngine,
    MeshSpecRule,
    ProxySarAssembler,
    aes_cmac,
    decrypt_access_payload,
    decrypt_network_pdu,
    derive_beacon_key,
    derive_identity_key,
    encode_property_set,
    is_group_address,
    k1,
    k2,
    k3,
    k4,
    match_proxy_service_data,
    mesh_values_match,
    s1,
    sar_encode,
)
from xiaomi_mesh.miot_spec import build_device_spec


class TestSigMeshVectors(unittest.TestCase):
    """Verify against official Bluetooth SIG Mesh Profile v1.0.1 Section 8.1 Sample Data."""

    def test_s1_vector(self) -> None:
        self.assertEqual(s1(b"test").hex(), "b73cefbd641ef2ea598c2b6efb62f79c")

    def test_k1_vector(self) -> None:
        n = bytes.fromhex("3216d1509884b533248541792b877f98")
        salt = s1(b"salt")
        p = s1(b"info")
        self.assertEqual(salt.hex(), "2ba14ffa0df84a2831938d57d276cab4")
        self.assertEqual(p.hex(), "5a09d60797eeb4478aada59db3352a0d")
        self.assertEqual(k1(n, salt, p).hex(), "f6ed15a8934afbe7d83e8dcb57fcf5d7")

    def test_k2_vector(self) -> None:
        n = bytes.fromhex("f7a2a44f8e8a8029064f173ddc1e2b00")
        nid, enc_k, priv_k = k2(n, b"\x00")
        self.assertEqual(nid, 0x7F)
        self.assertEqual(enc_k.hex(), "9f589181a0f50de73c8070c7a6d27f46")
        self.assertEqual(priv_k.hex(), "4c715bd4a64b938f99b453351653124f")

    def test_k3_vector(self) -> None:
        n = bytes.fromhex("f7a2a44f8e8a8029064f173ddc1e2b00")
        self.assertEqual(k3(n).hex(), "ff046958233db014")

    def test_k4_vector(self) -> None:
        n = bytes.fromhex("3216d1509884b533248541792b877f98")
        self.assertEqual(k4(n), 0x38)

    def test_hacs_bundled_crypto_parity(self) -> None:
        root = Path(__file__).resolve().parents[1]
        from scripts.sync_shared_modules import render_shim
        for a_name, b_rel in (
            ("mesh_crypto.py", "custom_components/esphome_xiaomi_mesh/mesh/_mesh_crypto.py"),
            ("mibeacon.py", "custom_components/esphome_xiaomi_mesh/mesh/_mibeacon.py"),
            ("mesh_provisioner.py", "custom_components/esphome_xiaomi_mesh/mesh/_mesh_provisioner.py"),
        ):
            self.assertEqual((root / b_rel).read_bytes(), render_shim(a_name), f"Shim out of sync: {b_rel}")


_load_split_part('_test_mesh_crypto_testmeshengineroundtrip_1_1', globals())
_load_split_part('_test_mesh_crypto_testmeshengineroundtrip_2_2', globals())
class TestMeshEngineRoundtrip(_TestMeshEngineRoundtripSplitMixin1, _TestMeshEngineRoundtripSplitMixin2, unittest.TestCase):
    pass


_load_split_part('_test_mesh_crypto_testasynccommandverifier_1_3', globals())
class TestAsyncCommandVerifier(_TestAsyncCommandVerifierSplitMixin1, unittest.IsolatedAsyncioTestCase):
    pass


if __name__ == "__main__":
    unittest.main()
