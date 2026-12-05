"""Bluetooth SIG Mesh Profile v1.0.1 PB-GATT (`0x1827`) Provisioner & Config Client.

Enables true zero-cloud, pure-local provisioning of standard Bluetooth SIG Mesh
devices (and open-firmware Mesh nodes) directly through any stock ESPHome
`bluetooth_proxy` — with zero extra hardware or cloud services:

  1. PB-GATT (`0x1827` / `0x2ADB` / `0x2ADC`, SAR `PROXY_MSG_PROV = 0x03`):
     - Invite (`0x00`) -> Capabilities (`0x01`, reads `num_elements`)
     - Start (`0x02`, FIPS P-256 + No OOB) -> Public Key (`0x03`) ECDH exchange
     - Confirmation (`0x05`) -> Random (`0x06`) with strict CMAC verification
     - Provisioning Data (`0x07`, AES-CCM encrypted `NetKey`/`IV`/`UnicastAddr`)
     - Complete (`0x08`) -> derives 16-byte `DeviceKey`
  2. Post-provisioning Foundation Configuration Client (over `0x1828` GATT Proxy,
     encrypted with `DeviceKey`, `akf=0, aid=0`):
     - `Config Composition Data Get` (`0x8008`) -> discovers elements & models
     - `Config AppKey Add` (`0x00`) -> installs local `AppKey`
     - `Config Model App Bind` (`0x803D`) -> binds `AppKey` to lighting/switch/vendor models

Note on factory Xiaomi Mesh 1.0/2.0 devices (`0xFE95` Secure Auth):
  Factory Xiaomi retail devices enforce Xiaomi Cloud certificate authentication
  during initial pairing and do NOT expose standard SIG `0x1827` PB-GATT. Those
  devices must be paired once with Mi Home / XiaomiHub and then imported via
  their `NetKey` + `AppKey` for 100% local offline runtime control.
"""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import logging
import os
import struct
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

try:
    from .mesh_crypto import (
        BINDABLE_SIG_SERVER_MODELS,
        PROXY_MSG_PROV,
        SIG_MODEL_GEN_ONOFF_SERVER,
        SIG_MODEL_LIGHT_CTL_SERVER,
        SIG_MODEL_LIGHT_CTL_TEMP_SERVER,
        SIG_MODEL_LIGHT_LIGHTNESS_SERVER,
        MeshEngine,
        ProxySarAssembler,
        aes_cmac,
        encode_config_appkey_add,
        encode_config_composition_data_get,
        encode_config_model_app_bind,
        k1,
        pack_two_key_indexes,
        s1,
        sar_encode,
    )
except ImportError:  # pragma: no cover - HACS bundled copy uses `_mesh_crypto`
    from ._mesh_crypto import (  # type: ignore[no-redef]
        BINDABLE_SIG_SERVER_MODELS,
        PROXY_MSG_PROV,
        SIG_MODEL_GEN_ONOFF_SERVER,
        SIG_MODEL_LIGHT_CTL_SERVER,
        SIG_MODEL_LIGHT_CTL_TEMP_SERVER,
        SIG_MODEL_LIGHT_LIGHTNESS_SERVER,
        MeshEngine,
        ProxySarAssembler,
        aes_cmac,
        encode_config_appkey_add,
        encode_config_composition_data_get,
        encode_config_model_app_bind,
        k1,
        pack_two_key_indexes,
        s1,
        sar_encode,
    )

_LOGGER = logging.getLogger(__name__)

# Provisioning PDU types (SIG Mesh Profile v1.0.1 Section 5.4.1)
PROV_INVITE = 0x00
PROV_CAPABILITIES = 0x01
PROV_START = 0x02
PROV_PUBLIC_KEY = 0x03
PROV_INPUT_COMPLETE = 0x04
PROV_CONFIRMATION = 0x05
PROV_RANDOM = 0x06
PROV_DATA = 0x07
PROV_COMPLETE = 0x08
PROV_FAILED = 0x09

PROV_ERROR_NAMES = {
    0x01: "Prohibited",
    0x02: "Invalid PDU",
    0x03: "Invalid Format",
    0x04: "Unexpected PDU",
    0x05: "Confirmation Failed",
    0x06: "Out of Resources",
    0x07: "Decryption Failed",
    0x08: "Unexpected Error",
    0x09: "Cannot Assign Addresses",
}


_ST_CAPS = struct.Struct(">BHBBBHBH")
_ST_PROV_DATA = struct.Struct(">HBIH")


class ProvisioningError(Exception):
    """Raised when PB-GATT provisioning or Foundation Configuration fails."""


@dataclass(frozen=True, slots=True)
class ProvisioningCapabilities:
    num_elements: int
    algorithms: int
    pub_key_type: int
    static_oob_type: int
    output_oob_size: int
    output_oob_action: int
    input_oob_size: int
    input_oob_action: int
    raw_params: bytes


@dataclass(slots=True)
class ProvisioningResult:
    pri_address: int
    ele_num: int
    device_key: bytes
    net_key_index: int = 0
    iv_index: int = 0
    capabilities: ProvisioningCapabilities | None = None
    configured: bool = False
    inferred_category: str = ""
    models_bound: list[str] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)


def _generate_p256_keypair():
    from cryptography.hazmat.primitives.asymmetric import ec

    priv = ec.generate_private_key(ec.SECP256R1())
    nums = priv.public_key().public_numbers()
    pub_xy = nums.x.to_bytes(32, "big") + nums.y.to_bytes(32, "big")
    return priv, pub_xy


def _p256_ecdh(priv, peer_pub_xy: bytes) -> bytes:
    from cryptography.hazmat.primitives.asymmetric import ec

    if len(peer_pub_xy) != 64:
        raise ProvisioningError(f"invalid P-256 public key length: {len(peer_pub_xy)}")
    x = int.from_bytes(peer_pub_xy[:32], "big")
    y = int.from_bytes(peer_pub_xy[32:64], "big")
    try:
        peer_pub = ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key()
        return priv.exchange(ec.ECDH(), peer_pub)
    except ValueError as exc:
        raise ProvisioningError(f"invalid P-256 peer public key: {exc}") from exc


def _aes_ccm_encrypt_8(key: bytes, nonce13: bytes, plaintext: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESCCM

    return AESCCM(key, tag_length=8).encrypt(nonce13, plaintext, b"")


def _aes_ccm_decrypt_8(key: bytes, nonce13: bytes, ciphertext: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESCCM

    return AESCCM(key, tag_length=8).decrypt(nonce13, ciphertext, b"")


def parse_capabilities(params: bytes) -> ProvisioningCapabilities:
    if len(params) != 11:
        raise ProvisioningError(f"invalid Provisioning Capabilities length: {len(params)}")
    # 1 + 2 + 1 + 1 + 1 + 2 + 1 + 2 = 11 bytes (SIG Mesh Profile v1.0.1 Section 5.4.1.2)
    num_ele, algos, pk_type, soob, out_sz, out_act, in_sz, in_act = _ST_CAPS.unpack(params)
    if num_ele == 0:
        raise ProvisioningError("device reported prohibited num_elements=0 in Provisioning Capabilities")
    return ProvisioningCapabilities(
        num_elements=num_ele,
        algorithms=algos,
        pub_key_type=pk_type,
        static_oob_type=soob,
        output_oob_size=out_sz,
        output_oob_action=out_act,
        input_oob_size=in_sz,
        input_oob_action=in_act,
        raw_params=params,
    )


def derive_provisioning_crypto(
    *,
    invite_params: bytes,
    cap_params: bytes,
    start_params: bytes,
    pub_provisioner: bytes,
    pub_device: bytes,
    ecdh_secret: bytes,
    rand_provisioner: bytes,
    rand_device: bytes,
    auth_value: bytes = b"\x00" * 16,
) -> dict[str, bytes]:
    """Compute all SIG Mesh v1.0.1 Section 5.4.2.4 / 5.4.2.5 provisioning secrets."""
    conf_inputs = invite_params + cap_params + start_params + pub_provisioner + pub_device
    if len(conf_inputs) != 145:
        raise ProvisioningError(f"ConfirmationInputs must be 145 bytes (got {len(conf_inputs)})")
    conf_salt = s1(conf_inputs)
    conf_key = k1(ecdh_secret, conf_salt, b"prck")
    conf_p = aes_cmac(conf_key, rand_provisioner + auth_value)
    conf_d = aes_cmac(conf_key, rand_device + auth_value)
    prov_salt = s1(conf_salt + rand_provisioner + rand_device)
    session_key = k1(ecdh_secret, prov_salt, b"prsk")
    session_nonce = k1(ecdh_secret, prov_salt, b"prsn")[-13:]
    device_key = k1(ecdh_secret, prov_salt, b"prdk")
    return {
        "confirmation_inputs": conf_inputs,
        "confirmation_salt": conf_salt,
        "confirmation_key": conf_key,
        "confirmation_provisioner": conf_p,
        "confirmation_device": conf_d,
        "provisioning_salt": prov_salt,
        "session_key": session_key,
        "session_nonce": session_nonce,
        "device_key": device_key,
    }


def encrypt_provisioning_data(
    *,
    session_key: bytes,
    session_nonce: bytes,
    net_key: bytes,
    net_key_index: int,
    flags: int,
    iv_index: int,
    pri_address: int,
) -> bytes:
    """Encrypt 25-byte Provisioning Data into 33-byte payload (25B ciphertext + 8B MIC)."""
    if len(net_key) != 16:
        raise ProvisioningError("net_key must be 16 bytes")
    if not (1 <= pri_address <= 0x7FFF):
        raise ProvisioningError(f"invalid unicast address: 0x{pri_address:04X}")
    plain = net_key + _ST_PROV_DATA.pack(net_key_index & 0x0FFF, flags & 0xFF, iv_index & 0xFFFFFFFF, pri_address & 0x7FFF)
    return _aes_ccm_encrypt_8(session_key, session_nonce, plain)


def decrypt_provisioning_data(session_key: bytes, session_nonce: bytes, enc_data: bytes) -> dict:
    """Decrypt 33-byte Provisioning Data (used by simulated device tests & verification)."""
    plain = _aes_ccm_decrypt_8(session_key, session_nonce, enc_data)
    if len(plain) != 25:
        raise ProvisioningError(f"unexpected decrypted provisioning data length: {len(plain)}")
    net_key = plain[:16]
    net_key_index, flags, iv_index, pri_address = _ST_PROV_DATA.unpack(plain[16:25])
    return {
        "net_key": net_key,
        "net_key_index": net_key_index,
        "flags": flags,
        "iv_index": iv_index,
        "pri_address": pri_address,
    }


class PbGattProvisioner:
    """Async SIG Mesh v1.0.1 PB-GATT (`0x1827`) Provisioning initiator (No OOB)."""

    def __init__(
        self,
        *,
        net_key: bytes,
        iv_index: int,
        pri_address: int,
        net_key_index: int = 0,
        flags: int = 0,
        attention_duration: int = 5,
        step_timeout: float = 10.0,
        ephemeral_priv=None,
        rand_provisioner: bytes | None = None,
        resolve_address: Callable[[int, int], int] | None = None,
    ) -> None:
        if len(net_key) != 16:
            raise ProvisioningError("net_key must be 16 bytes")
        if not (1 <= pri_address <= 0x7FFF):
            raise ProvisioningError("pri_address must be in 0x0001..0x7FFF")
        self.net_key = net_key
        self.iv_index = int(iv_index) & 0xFFFFFFFF
        self.pri_address = int(pri_address) & 0x7FFF
        self.net_key_index = int(net_key_index) & 0x0FFF
        self.flags = int(flags) & 0xFF
        self.attention_duration = max(0, min(255, int(attention_duration)))
        self.step_timeout = max(2.0, float(step_timeout))
        self._ephemeral_priv = ephemeral_priv
        self._rand_p = rand_provisioner
        self._resolve_address = resolve_address

    async def run(
        self,
        write_pdu: Callable[[bytes], Awaitable[None]],
        recv_pdu: Callable[[float], Awaitable[bytes]],
    ) -> ProvisioningResult:
        """Execute full PB-GATT handshake over SAR-framed `write_pdu` / `recv_pdu`."""
        steps: list[str] = []

        def _expect(pdu: bytes, expected_type: int, label: str) -> bytes:
            if not pdu:
                raise ProvisioningError(f"empty PDU while waiting for {label}")
            if (pdu[0] >> 6) != 0:
                raise ProvisioningError(f"non-zero reserved Padding bits in {label} PDU header (0x{pdu[0]:02X})")
            ptype = pdu[0] & 0x3F
            if ptype == PROV_FAILED:
                code = pdu[1] if len(pdu) >= 2 else 0
                err_name = PROV_ERROR_NAMES.get(code, f"0x{code:02X}")
                raise ProvisioningError(f"device returned Provisioning Failed ({err_name})")
            if ptype != expected_type:
                raise ProvisioningError(f"expected {label} (0x{expected_type:02X}), got 0x{ptype:02X}")
            return pdu[1:]

        # 1. Invite -> Capabilities
        invite_params = bytes([self.attention_duration])
        await write_pdu(bytes([PROV_INVITE]) + invite_params)
        cap_params = _expect(await recv_pdu(self.step_timeout), PROV_CAPABILITIES, "Capabilities")
        caps = parse_capabilities(cap_params)
        if not (caps.algorithms & 0x0001):
            raise ProvisioningError(f"device does not support FIPS P-256 (algorithms=0x{caps.algorithms:04X})")
        if self._resolve_address is not None:
            self.pri_address = int(self._resolve_address(self.pri_address, caps.num_elements))
        if not (1 <= self.pri_address <= 0x7FFF) or (self.pri_address + caps.num_elements - 1) > 0x7FFF:
            raise ProvisioningError(
                f"unicast block 0x{self.pri_address:04X}..0x{self.pri_address + caps.num_elements - 1:04X} exceeds 0x7FFF"
            )
        steps.append(f"Capabilities OK ({caps.num_elements} element(s))")

        # 2. Start (FIPS P-256, No OOB Public Key, No OOB Auth)
        start_params = bytes([0x00, 0x00, 0x00, 0x00, 0x00])
        await write_pdu(bytes([PROV_START]) + start_params)

        # 3. Public Key exchange
        if self._ephemeral_priv is not None:
            priv = self._ephemeral_priv
            nums = priv.public_key().public_numbers()
            pub_p = nums.x.to_bytes(32, "big") + nums.y.to_bytes(32, "big")
        else:
            priv, pub_p = _generate_p256_keypair()

        await write_pdu(bytes([PROV_PUBLIC_KEY]) + pub_p)
        pub_d = _expect(await recv_pdu(self.step_timeout), PROV_PUBLIC_KEY, "Public Key")
        if hmac.compare_digest(pub_d, pub_p):
            raise ProvisioningError("device reflected provisioner Public Key (CVE-2020-26557)")
        ecdh_secret = _p256_ecdh(priv, pub_d)
        steps.append("ECDH P-256 Public Key exchanged")

        # 4. Confirmation & Random exchange
        rand_p = self._rand_p if (self._rand_p is not None and len(self._rand_p) == 16) else os.urandom(16)
        auth_val = b"\x00" * 16
        conf_inputs = invite_params + cap_params + start_params + pub_p + pub_d
        conf_salt = s1(conf_inputs)
        conf_key = k1(ecdh_secret, conf_salt, b"prck")
        conf_p = aes_cmac(conf_key, rand_p + auth_val)

        await write_pdu(bytes([PROV_CONFIRMATION]) + conf_p)
        conf_d = _expect(await recv_pdu(self.step_timeout), PROV_CONFIRMATION, "Confirmation")
        if len(conf_d) != 16:
            raise ProvisioningError(f"invalid device Confirmation length: {len(conf_d)}")
        if hmac.compare_digest(conf_d, conf_p):
            raise ProvisioningError("device reflected provisioner Confirmation (CVE-2020-26557)")

        await write_pdu(bytes([PROV_RANDOM]) + rand_p)
        rand_d = _expect(await recv_pdu(self.step_timeout), PROV_RANDOM, "Random")
        if len(rand_d) != 16:
            raise ProvisioningError(f"invalid device Random length: {len(rand_d)}")
        if hmac.compare_digest(rand_d, rand_p):
            raise ProvisioningError("device reflected provisioner Random (CVE-2020-26557)")

        expected_conf_d = aes_cmac(conf_key, rand_d + auth_val)
        if not hmac.compare_digest(expected_conf_d, conf_d):
            raise ProvisioningError("device Confirmation CMAC mismatch (MITM or OOB required)")
        steps.append("Confirmation verified")

        # 5. Derive SessionKey / SessionNonce / DeviceKey & send encrypted Provisioning Data
        prov_salt = s1(conf_salt + rand_p + rand_d)
        session_key = k1(ecdh_secret, prov_salt, b"prsk")
        session_nonce = k1(ecdh_secret, prov_salt, b"prsn")[-13:]
        device_key = k1(ecdh_secret, prov_salt, b"prdk")

        enc_data = encrypt_provisioning_data(
            session_key=session_key,
            session_nonce=session_nonce,
            net_key=self.net_key,
            net_key_index=self.net_key_index,
            flags=self.flags,
            iv_index=self.iv_index,
            pri_address=self.pri_address,
        )
        await write_pdu(bytes([PROV_DATA]) + enc_data)
        _expect(await recv_pdu(self.step_timeout), PROV_COMPLETE, "Complete")
        steps.append(f"Provisioning Complete (pri_address=0x{self.pri_address:04X})")

        return ProvisioningResult(
            pri_address=self.pri_address,
            ele_num=caps.num_elements,
            device_key=device_key,
            net_key_index=self.net_key_index,
            iv_index=self.iv_index,
            capabilities=caps,
            steps=steps,
        )


def fallback_models_for_category(category: str, ele_num: int) -> list[tuple[int, int, int | None]]:
    """Return `(elem_offset, model_id, company_id)` list when Composition Data is unavailable."""
    out: list[tuple[int, int, int | None]] = []
    for off in range(max(1, min(16, ele_num))):
        out.append((off, SIG_MODEL_GEN_ONOFF_SERVER, None))
        if off == 0 and category in ("light", "dimmer", "cct_light"):
            out.append((0, SIG_MODEL_LIGHT_LIGHTNESS_SERVER, None))
        if off == 0 and category == "cct_light":
            out.append((0, SIG_MODEL_LIGHT_CTL_SERVER, None))
            out.append((0, SIG_MODEL_LIGHT_CTL_TEMP_SERVER, None))
    return out


async def configure_provisioned_node(
    mesh: MeshEngine,
    *,
    pri_address: int,
    dev_key: bytes,
    ele_num: int,
    category: str,
    send_pdus: Callable[[list[bytes]], Awaitable[bool]],
    wait_event: Callable[[str, int, float], Awaitable[dict | None]],
    step_timeout: float = 4.0,
    net_key_idx: int = 0,
    app_key_idx: int = 0,
) -> dict:
    """Run Foundation Configuration Client (`Composition -> AppKey Add -> Model App Bind`)."""
    mesh.set_device_key(pri_address, dev_key)
    steps: list[str] = []
    inferred_category = category
    bind_targets: list[tuple[int, int, int | None]] = []

    async def _send_and_wait(
        pdus: list[bytes],
        kind: str,
        match_fn: Callable[[dict], bool] | None = None,
    ) -> dict | None:
        if not pdus:
            return None
        deadline = time.monotonic() + step_timeout
        # Arm waiter BEFORE sending so fast replies arriving during GATT write/drain are never missed
        wait_task = asyncio.create_task(wait_event(kind, pri_address, step_timeout))
        await asyncio.sleep(0)
        ok = await send_pdus(pdus)
        if not ok:
            wait_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await wait_task
            return None
        evt = await wait_task
        while evt is not None and match_fn is not None and not match_fn(evt):
            rem = deadline - time.monotonic()
            if rem <= 0.05:
                return None
            evt = await wait_event(kind, pri_address, rem)
        return evt

    # 1. Config Composition Data Get (best-effort; some simple nodes omit or delay)
    comp_pdus = mesh.build_network_pdus_for_access(
        pri_address,
        encode_config_composition_data_get(0),
        is_dev_key=True,
        dev_key=dev_key,
    )
    comp_evt = await _send_and_wait(
        comp_pdus,
        "cfg_composition_data_status",
        lambda e: int(e.get("page", 0)) == 0,
    )
    if comp_evt and isinstance(comp_evt.get("composition"), dict):
        comp = comp_evt["composition"]
        inferred_category = str(comp.get("inferred_category") or category)
        elems = comp.get("elements") or []
        if elems:
            ele_num = len(elems)
        for off, el in enumerate(elems):
            bind_targets.extend(
                (off, int(sm), None)
                for sm in el.get("sig_models", [])
                if sm in BINDABLE_SIG_SERVER_MODELS
            )
            bind_targets.extend(
                (off, int(vmid), int(vcid))
                for vcid, vmid in el.get("vendor_models", [])
            )
        if not bind_targets:
            bind_targets = fallback_models_for_category(inferred_category, ele_num)
        steps.append(f"Composition Data OK ({ele_num} element(s), inferred={inferred_category})")
    else:
        bind_targets = fallback_models_for_category(category, ele_num)
        steps.append("Composition Data skipped/timeout; using category default models")

    # 2. Config AppKey Add (retry once if first segmented transfer missed)
    expected_idx_hex = pack_two_key_indexes(net_key_idx, app_key_idx).hex()
    appkey_ok = False
    for attempt in range(2):
        ak_pdus = mesh.build_network_pdus_for_access(
            pri_address,
            encode_config_appkey_add(mesh.app_key, net_key_idx=net_key_idx, app_key_idx=app_key_idx),
            is_dev_key=True,
            dev_key=dev_key,
        )
        ak_evt = await _send_and_wait(
            ak_pdus,
            "cfg_appkey_status",
            lambda e: not e.get("indexes_hex") or str(e.get("indexes_hex")).lower() == expected_idx_hex,
        )
        if ak_evt is not None:
            st = int(ak_evt.get("status", 0xFF))
            if st in (0x00, 0x06):  # Success or Key Index Already Stored
                appkey_ok = True
                steps.append(f"Config AppKey Add OK (status=0x{st:02X})")
                break
            steps.append(f"Config AppKey Add status=0x{st:02X}")
            break
        if attempt == 0:
            await asyncio.sleep(0.4)

    if not appkey_ok:
        return {
            "configured": False,
            "ele_num": ele_num,
            "inferred_category": inferred_category,
            "models_bound": [],
            "steps": steps,
        }

    # 3. Config Model App Bind for every discovered/default model (correlate by elem_addr/model_id/company_id)
    models_bound: list[str] = []
    for off, model_id, company_id in bind_targets:
        elem_addr = pri_address + off
        label = f"0x{elem_addr:04X}:0x{company_id:04X}:{model_id:04X}" if company_id is not None else f"0x{elem_addr:04X}:0x{model_id:04X}"
        bound_this = False
        for attempt in range(2):
            bind_pdus = mesh.build_network_pdus_for_access(
                pri_address,
                encode_config_model_app_bind(elem_addr, model_id, app_key_idx=app_key_idx, company_id=company_id),
                is_dev_key=True,
                dev_key=dev_key,
            )
            b_evt = await _send_and_wait(
                bind_pdus,
                "cfg_model_app_status",
                lambda e, ea=elem_addr, mid=model_id, cid=company_id: (
                    int(e.get("elem_addr", -1)) == ea
                    and int(e.get("model_id", -1)) == mid
                    and e.get("company_id") == cid
                    and int(e.get("app_key_idx", app_key_idx)) == app_key_idx
                ),
            )
            if b_evt is not None:
                if int(b_evt.get("status", 0xFF)) in (0x00, 0x06):
                    models_bound.append(label)
                    steps.append(f"Bound {label}")
                    bound_this = True
                else:
                    steps.append(f"Bind {label} status=0x{int(b_evt.get('status', 0xFF)):02X}")
                break
            if attempt == 0:
                await asyncio.sleep(0.25)
        if not bound_this and not any(s.startswith(f"Bind {label}") for s in steps):
            steps.append(f"Bind {label} unconfirmed")

    return {
        "configured": bool(models_bound) if bind_targets else appkey_ok,
        "ele_num": ele_num,
        "inferred_category": inferred_category,
        "models_bound": models_bound,
        "steps": steps,
    }


def frame_prov_pdu(pdu: bytes, mtu: int = 23) -> list[bytes]:
    """Encode a PB-GATT Provisioning PDU into GATT `0x2ADB` SAR chunks."""
    return sar_encode(PROXY_MSG_PROV, pdu, mtu=mtu)


def make_prov_sar_assembler() -> ProxySarAssembler:
    """Create a fresh SAR reassembler for incoming `0x2ADC` PB-GATT notifications."""
    return ProxySarAssembler()
