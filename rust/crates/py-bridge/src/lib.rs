#![allow(clippy::useless_conversion, clippy::type_complexity)]
//! PyO3 `xiaomi_mesh_native` (`abi3-py312`) module exports.
#![allow(unused_imports)]

mod cloud;
mod py_util;
mod runtime;

use mesh_core::esphome::{for_each_esphome_raw_adv, has_relevant_ble_ad};
use mesh_core::mibeacon::{
    build_mibeacon_v2_nonce, build_mibeacon_v4_nonce, decrypt_mibeacon_frame,
    decrypt_mibeacon_ref_with_cipher, expand_legacy_beaconkey, is_placeholder_beaconkey,
    mac_le_to_u64, parse_mibeacon, parse_mibeacon_objects, MiBeaconFrameRef,
};
use mesh_proto::access::{
    decode_access_message, decode_miot_value, encode_config_appkey_add,
    encode_config_composition_data_get, encode_config_model_app_bind, encode_hsl_set,
    encode_miot_action, encode_miot_get_property, encode_miot_set_property,
    encode_miot_typed_value, encode_miot_value, hsl16_to_rgb, hsl16_to_rgb24,
    pack_two_key_indexes, parse_composition_data_page0, rgb24_to_hsl16, CompositionDataPage0,
    DecodedAccessMessage, MiotValue,
};
use mesh_proto::crypto::{
    aes128_cbc_decrypt, aes128_cbc_encrypt, aes128_ccm_decrypt, aes128_cmac, aes128_ecb_encrypt,
    derive_beacon_key, derive_identity_key, match_proxy_service_data, mesh_k1, mesh_k2, mesh_k3,
    mesh_k4, mesh_s1, rgb_to_hsl16, sar_encode, verify_secure_network_beacon,
};
use mesh_proto::mibeacon::{
    decode_mibeacon_eid, decode_mibeacon_payload, parse_raw_ble_adv, EidVal, ParsedBleAdv,
};
use mesh_proto::net_pdu::{decrypt_network_pdu, encrypt_network_pdu};
use mesh_proto::proximity::{
    canonicalize_room_name, infer_nearest_room, infer_proxy_room_from_peers, normalize_proxy_key,
    normalize_room_key, PeerRoomSample,
};
use mesh_proto::transport::{build_segment_ack_pdu, decrypt_access_payload, encrypt_access_payload};
use pyo3::exceptions::PyValueError;
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyAny, PyByteArray, PyBytes, PyDict, PyList, PyMemoryView, PyTuple};
use py_util::{
    extract_bytes_or_seq, maybe_allow_threads, parse_raw_ble_adv_ref, BytesLike, ParsedBleAdvRef,
    CRYPTO_GIL_RELEASE_THRESHOLD, GIL_RELEASE_ADV_BYTES,
};
use runtime::MeshRuntime;

#[pyclass(name = "EsphomeStreamCodec")]
struct PyEsphomeStreamCodec {
    inner: std::sync::Mutex<protocols_core::esphome_frame::EsphomeStreamCodec>,
}

#[pyclass(name = "TelemetryGate")]
struct PyTelemetryGate {
    inner: mesh_core::telemetry::TelemetryGate,
}

#[pyclass(name = "ProxyLinkScorer")]
struct PyProxyLinkScorer {
    inner: std::sync::Mutex<mesh_core::health::ProxyLinkScorer>,
}

fn miot_val_to_py(py: Python<'_>, v: MiotValue) -> PyObject {
    match v {
        MiotValue::Bool(b) => b.into_py(py),
        MiotValue::UInt(u) => u.into_py(py),
        MiotValue::Int(i) => i.into_py(py),
        MiotValue::Float(f) => f.into_py(py),
        MiotValue::Str(s) => s.into_py(py),
        MiotValue::Bytes(bs) => PyBytes::new_bound(py, &bs).into(),
    }
}

pub(crate) fn py_to_miot_val(obj: &Bound<'_, PyAny>) -> PyResult<MiotValue> {
    if let Ok(b) = obj.extract::<bool>() {
        return Ok(MiotValue::Bool(b));
    }
    if let Ok(i) = obj.extract::<i64>() {
        return Ok(if i >= 0 { MiotValue::UInt(i as u64) } else { MiotValue::Int(i) });
    }
    if let Ok(u) = obj.extract::<u64>() {
        return Ok(MiotValue::UInt(u));
    }
    if let Ok(f) = obj.extract::<f64>() {
        if !f.is_finite() {
            return Err(PyValueError::new_err("non-finite float"));
        }
        return Ok(MiotValue::Float(f));
    }
    if let Ok(s) = obj.extract::<String>() {
        return Ok(MiotValue::Str(s));
    }
    if let Ok(bs) = obj.downcast::<PyBytes>() {
        return Ok(MiotValue::Bytes(bs.as_bytes().to_vec()));
    }
    if let Ok(ba) = obj.downcast::<PyByteArray>() {
        return Ok(MiotValue::Bytes(ba.to_vec()));
    }
    if obj.is_instance_of::<PyMemoryView>() {
        let b_obj = obj.call_method0(intern!(obj.py(), "tobytes"))?;
        if let Ok(bs) = b_obj.downcast::<PyBytes>() {
            return Ok(MiotValue::Bytes(bs.as_bytes().to_vec()));
        }
    }
    Ok(MiotValue::Str(obj.str()?.to_string()))
}

fn eid_items_to_py(py: Python<'_>, items: Vec<mesh_proto::mibeacon::DecodedEidItem>) -> PyResult<PyObject> {
    let lst = PyList::empty_bound(py);
    for it in items {
        let v_obj: PyObject = match it.val {
            EidVal::Str(s) => s.as_ref().into_py(py),
            EidVal::Int(i) => i.into_py(py),
            EidVal::Float(f) => f.into_py(py),
        };
        let tup: PyObject = (it.key, v_obj, it.component, it.meta_kind).into_py(py);
        lst.append(tup)?;
    }
    Ok(lst.into())
}

pub(crate) fn resolved_core_rev() -> &'static str {
    let r = mesh_core::core_git_rev();
    if !r.is_empty() && r != "unknown" {
        r
    } else {
        env!("SMARTHOME_CORE_REV")
    }
}

#[pyfunction]
fn native_version() -> String {
    let core_rev = resolved_core_rev();
    let short_rev = &core_rev[..core_rev.len().min(7)];
    format!("{}+core.{short_rev}", env!("CARGO_PKG_VERSION"))
}

#[pyfunction]
fn native_build_info(py: Python<'_>) -> PyResult<PyObject> {
    let d = PyDict::new_bound(py);
    d.set_item("version", native_version())?;
    d.set_item("core_rev", resolved_core_rev())?;
    d.set_item("host_rev", env!("HOST_GIT_REV"))?;
    d.set_item("bridge_api_version", mesh_core::BRIDGE_API_VERSION)?;
    d.set_item("catalog_format", "UHCB-v2")?;
    d.set_item(
        "features",
        vec!["mesh-proto", "catalog-rodata", "rustls-cloud", "panic-unwind"],
    )?;
    d.set_item("target", env!("BUILD_TARGET"))?;
    d.set_item("abi", "abi3-py312")?;
    Ok(d.into())
}

#[pyfunction]
fn s1<'py>(py: Python<'py>, m: &[u8]) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &mesh_s1(m))
}

#[pyfunction]
fn k1<'py>(py: Python<'py>, n: &[u8], salt: &[u8], p: &[u8]) -> PyResult<Bound<'py, PyBytes>> {
    let s16: &[u8; 16] = salt
        .try_into()
        .map_err(|_| PyValueError::new_err("salt must be 16 bytes"))?;
    Ok(PyBytes::new_bound(py, &mesh_k1(n, s16, p)))
}

#[pyfunction]
#[pyo3(signature = (net_key, p=None))]
fn k2<'py>(
    py: Python<'py>,
    net_key: &[u8],
    p: Option<&[u8]>,
) -> PyResult<(u8, Bound<'py, PyBytes>, Bound<'py, PyBytes>)> {
    let nk: &[u8; 16] = net_key
        .try_into()
        .map_err(|_| PyValueError::new_err("net_key must be 16 bytes"))?;
    let (nid, enc, priv_k) = mesh_k2(nk, p.unwrap_or(&[0x00]));
    Ok((
        nid,
        PyBytes::new_bound(py, &enc),
        PyBytes::new_bound(py, &priv_k),
    ))
}

#[pyfunction]
fn k3<'py>(py: Python<'py>, net_key: &[u8]) -> PyResult<Bound<'py, PyBytes>> {
    let nk: &[u8; 16] = net_key
        .try_into()
        .map_err(|_| PyValueError::new_err("net_key must be 16 bytes"))?;
    Ok(PyBytes::new_bound(py, &mesh_k3(nk)))
}

#[pyfunction]
fn k4(app_key: &[u8]) -> PyResult<u8> {
    let ak: &[u8; 16] = app_key
        .try_into()
        .map_err(|_| PyValueError::new_err("app_key must be 16 bytes"))?;
    Ok(mesh_k4(ak))
}

#[pyfunction]
fn aes_cmac<'py>(py: Python<'py>, key: &[u8], msg: &[u8]) -> PyResult<Bound<'py, PyBytes>> {
    let k: &[u8; 16] = key
        .try_into()
        .map_err(|_| PyValueError::new_err("key must be 16 bytes"))?;
    let mac = if msg.len() >= CRYPTO_GIL_RELEASE_THRESHOLD {
        let key_owned = *k;
        let buf = msg.to_vec();
        py.allow_threads(move || aes128_cmac(&key_owned, &buf))
    } else {
        aes128_cmac(k, msg)
    };
    Ok(PyBytes::new_bound(py, &mac))
}

#[pyfunction]
#[pyo3(name = "aes_ecb")]
fn aes_ecb<'py>(py: Python<'py>, key: &[u8], block: &[u8]) -> PyResult<Bound<'py, PyBytes>> {
    let k: &[u8; 16] = key
        .try_into()
        .map_err(|_| PyValueError::new_err("key must be 16 bytes"))?;
    let b: &[u8; 16] = block
        .try_into()
        .map_err(|_| PyValueError::new_err("block must be 16 bytes"))?;
    Ok(PyBytes::new_bound(py, &aes128_ecb_encrypt(k, b)))
}

#[pyfunction]
#[pyo3(name = "aes128_cbc_encrypt")]
fn py_aes128_cbc_encrypt<'py>(
    py: Python<'py>,
    key: &[u8],
    iv: &[u8],
    plaintext: &[u8],
) -> PyResult<Bound<'py, PyBytes>> {
    let k: &[u8; 16] = key
        .try_into()
        .map_err(|_| PyValueError::new_err("key must be 16 bytes"))?;
    let v: &[u8; 16] = iv
        .try_into()
        .map_err(|_| PyValueError::new_err("iv must be 16 bytes"))?;
    let out = if plaintext.len() >= CRYPTO_GIL_RELEASE_THRESHOLD {
        let key_owned = *k;
        let iv_owned = *v;
        let buf = plaintext.to_vec();
        py.allow_threads(move || aes128_cbc_encrypt(&key_owned, &iv_owned, &buf))
    } else {
        aes128_cbc_encrypt(k, v, plaintext)
    };
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
#[pyo3(name = "aes128_cbc_decrypt")]
fn py_aes128_cbc_decrypt<'py>(
    py: Python<'py>,
    key: &[u8],
    iv: &[u8],
    ciphertext: &[u8],
) -> PyResult<Bound<'py, PyBytes>> {
    let k: &[u8; 16] = key
        .try_into()
        .map_err(|_| PyValueError::new_err("key must be 16 bytes"))?;
    let v: &[u8; 16] = iv
        .try_into()
        .map_err(|_| PyValueError::new_err("iv must be 16 bytes"))?;
    let plain = if ciphertext.len() >= CRYPTO_GIL_RELEASE_THRESHOLD {
        let key_owned = *k;
        let iv_owned = *v;
        let buf = ciphertext.to_vec();
        py.allow_threads(move || aes128_cbc_decrypt(&key_owned, &iv_owned, &buf))
    } else {
        aes128_cbc_decrypt(k, v, ciphertext)
    }
    .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &plain))
}

#[pyfunction]
#[pyo3(name = "derive_identity_key")]
fn py_derive_identity_key<'py>(py: Python<'py>, net_key: &[u8]) -> PyResult<Bound<'py, PyBytes>> {
    let nk: &[u8; 16] = net_key
        .try_into()
        .map_err(|_| PyValueError::new_err("net_key must be 16 bytes"))?;
    Ok(PyBytes::new_bound(py, &derive_identity_key(nk)))
}

#[pyfunction]
#[pyo3(name = "derive_beacon_key")]
fn py_derive_beacon_key<'py>(py: Python<'py>, net_key: &[u8]) -> PyResult<Bound<'py, PyBytes>> {
    let nk: &[u8; 16] = net_key
        .try_into()
        .map_err(|_| PyValueError::new_err("net_key must be 16 bytes"))?;
    Ok(PyBytes::new_bound(py, &derive_beacon_key(nk)))
}

#[pyfunction]
#[pyo3(name = "verify_secure_network_beacon")]
fn py_verify_secure_network_beacon(
    py: Python<'_>,
    beacon: &[u8],
    network_id: &[u8],
    beacon_key: &[u8],
) -> PyResult<Option<PyObject>> {
    let nid8: &[u8; 8] = network_id
        .try_into()
        .map_err(|_| PyValueError::new_err("network_id must be 8 bytes"))?;
    let bk16: &[u8; 16] = beacon_key
        .try_into()
        .map_err(|_| PyValueError::new_err("beacon_key must be 16 bytes"))?;
    let Some((flags, iv_index)) = verify_secure_network_beacon(beacon, nid8, bk16) else {
        return Ok(None);
    };
    let d = PyDict::new_bound(py);
    d.set_item("key_refresh", (flags & 0x01) != 0)?;
    d.set_item("iv_update", (flags & 0x02) != 0)?;
    d.set_item("flags", flags)?;
    d.set_item("iv_index", iv_index)?;
    Ok(Some(d.into()))
}

#[pyfunction]
#[pyo3(name = "match_proxy_service_data", signature = (service_data, network_id, identity_key=None, known_addresses=None))]
fn py_match_proxy_service_data(
    service_data: &[u8],
    network_id: &[u8],
    identity_key: Option<&[u8]>,
    known_addresses: Option<&Bound<'_, PyAny>>,
) -> PyResult<(bool, Option<u16>)> {
    let nid8: &[u8; 8] = network_id
        .try_into()
        .map_err(|_| PyValueError::new_err("network_id must be 8 bytes"))?;
    let ik16: Option<[u8; 16]> = identity_key.and_then(|b| b.try_into().ok());
    let addrs: Vec<u16> = match known_addresses {
        Some(obj) if !obj.is_none() => {
            let mut out = Vec::with_capacity(obj.len().unwrap_or(0).min(1024));
            for item in obj.iter()? {
                out.push(crate::runtime::extract_int_strict::<u16>(
                    &item?,
                    "known_address",
                )?);
            }
            out
        }
        _ => Vec::new(),
    };
    Ok(match_proxy_service_data(
        service_data,
        nid8,
        ik16.as_ref(),
        &addrs,
    ))
}

#[pyfunction]
#[pyo3(name = "sar_encode", signature = (msg_type, payload, mtu=23))]
fn py_sar_encode<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] msg_type: u8,
    payload: &[u8],
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<usize>")] mtu: usize,
) -> Vec<Bound<'py, PyBytes>> {
    sar_encode(msg_type, payload, mtu)
        .into_iter()
        .map(|v| PyBytes::new_bound(py, &v))
        .collect()
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[pyo3(name = "encrypt_network_pdu", signature = (nid, enc_key, priv_key, iv_index, ctl, ttl, seq, src, dst, transport_pdu, is_proxy_config=false))]
fn py_encrypt_network_pdu<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] nid: u8,
    enc_key: &[u8],
    priv_key: &[u8],
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u32>")] iv_index: u32,
    ctl: bool,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] ttl: u8,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u32>")] seq: u32,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] src: u16,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] dst: u16,
    transport_pdu: &[u8],
    is_proxy_config: bool,
) -> PyResult<Bound<'py, PyBytes>> {
    let ek: &[u8; 16] = enc_key.try_into().map_err(|_| PyValueError::new_err("bad enc_key"))?;
    let pk: &[u8; 16] = priv_key.try_into().map_err(|_| PyValueError::new_err("bad priv_key"))?;
    let pdu = encrypt_network_pdu(
        nid,
        ek,
        pk,
        iv_index,
        ctl,
        ttl,
        seq,
        src,
        dst,
        transport_pdu,
        is_proxy_config,
    )
    .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &pdu))
}

#[pyfunction]
#[pyo3(name = "decrypt_network_pdu", signature = (pdu, nid, enc_key, priv_key, iv_index, is_proxy_config=false))]
fn py_decrypt_network_pdu(
    py: Python<'_>,
    pdu: &[u8],
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] nid: u8,
    enc_key: &[u8],
    priv_key: &[u8],
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u32>")] iv_index: u32,
    is_proxy_config: bool,
) -> PyResult<Option<PyObject>> {
    let ek: &[u8; 16] = enc_key.try_into().map_err(|_| PyValueError::new_err("bad enc_key"))?;
    let pk: &[u8; 16] = priv_key.try_into().map_err(|_| PyValueError::new_err("bad priv_key"))?;
    let Some(dec) = decrypt_network_pdu(pdu, nid, ek, pk, iv_index, is_proxy_config) else {
        return Ok(None);
    };
    let d = PyDict::new_bound(py);
    d.set_item(intern!(py, "iv_index"), dec.iv_index)?;
    d.set_item(intern!(py, "nid"), dec.nid)?;
    d.set_item(intern!(py, "ctl"), dec.ctl)?;
    d.set_item(intern!(py, "ttl"), dec.ttl)?;
    d.set_item(intern!(py, "seq"), dec.seq)?;
    d.set_item(intern!(py, "src"), dec.src)?;
    d.set_item(intern!(py, "dst"), dec.dst)?;
    d.set_item(intern!(py, "transport_pdu"), PyBytes::new_bound(py, &dec.transport_pdu))?;
    Ok(Some(d.into()))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[pyo3(name = "encrypt_access_payload", signature = (app_key, iv_index, seq, src, dst, access_payload, aszmic=0, is_dev_key=false))]
fn py_encrypt_access_payload<'py>(
    py: Python<'py>,
    app_key: &[u8],
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u32>")] iv_index: u32,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u32>")] seq: u32,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] src: u16,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] dst: u16,
    access_payload: &[u8],
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] aszmic: u8,
    is_dev_key: bool,
) -> PyResult<Bound<'py, PyBytes>> {
    let k: &[u8; 16] = app_key.try_into().map_err(|_| PyValueError::new_err("bad key"))?;
    let enc = encrypt_access_payload(k, iv_index, seq, src, dst, access_payload, aszmic, is_dev_key)
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &enc))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[pyo3(name = "decrypt_access_payload", signature = (app_key, iv_index, seq, src, dst, enc_access, aszmic=0, is_dev_key=false))]
fn py_decrypt_access_payload<'py>(
    py: Python<'py>,
    app_key: &[u8],
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u32>")] iv_index: u32,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u32>")] seq: u32,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] src: u16,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] dst: u16,
    enc_access: &[u8],
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] aszmic: u8,
    is_dev_key: bool,
) -> PyResult<Option<Bound<'py, PyBytes>>> {
    let k: &[u8; 16] = app_key.try_into().map_err(|_| PyValueError::new_err("bad key"))?;
    Ok(
        decrypt_access_payload(k, iv_index, seq, src, dst, enc_access, aszmic, is_dev_key)
            .map(|v| PyBytes::new_bound(py, &v)),
    )
}

#[pyfunction]
#[pyo3(name = "build_segment_ack_pdu")]
fn py_build_segment_ack_pdu<'py>(
    py: Python<'py>,
    obo: bool,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] seq_zero: u16,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u32>")] block_ack: u32,
) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &build_segment_ack_pdu(obo, seq_zero, block_ack))
}

pub(crate) fn decoded_access_message_to_py(
    py: Python<'_>,
    msg: DecodedAccessMessage,
) -> PyResult<PyObject> {
    let d = PyDict::new_bound(py);
    d.set_item(intern!(py, "kind"), msg.kind)?;
    d.set_item(intern!(py, "notify"), msg.notify)?;
    d.set_item(intern!(py, "src"), msg.src)?;
    d.set_item(intern!(py, "dst"), msg.dst)?;
    if let Some(s) = msg.siid {
        d.set_item(intern!(py, "siid"), s)?;
    }
    if let Some(p) = msg.piid {
        d.set_item(intern!(py, "piid"), p)?;
    }
    if let Some(a) = msg.aiid {
        d.set_item(intern!(py, "aiid"), a)?;
    }
    if let Some(e) = msg.eiid {
        d.set_item(intern!(py, "eiid"), e)?;
    }
    if let Some(t) = msg.tid {
        d.set_item(intern!(py, "tid"), t)?;
    }
    if let Some(mt) = msg.miot_type {
        d.set_item(intern!(py, "miot_type"), mt)?;
    }
    if let Some(rd) = msg.raw_data {
        d.set_item(intern!(py, "_raw_data"), PyBytes::new_bound(py, &rd))?;
    }
    if let Some(rp) = msg.raw_params {
        d.set_item(intern!(py, "_raw_params"), PyBytes::new_bound(py, &rp))?;
    }
    if msg.indication {
        d.set_item(intern!(py, "indication"), true)?;
    }
    if let Some(dh) = msg.data_hex {
        d.set_item(intern!(py, "data_hex"), dh)?;
    }
    if let Some(op) = msg.opcode {
        d.set_item(intern!(py, "opcode"), op)?;
    }
    if let Some(po) = msg.present_onoff {
        d.set_item(intern!(py, "present_onoff"), po)?;
    }
    if let Some(to) = msg.target_onoff {
        d.set_item(intern!(py, "target_onoff"), to)?;
    }
    if let Some(rt) = msg.remaining_time {
        d.set_item(intern!(py, "remaining_time"), rt)?;
    }
    if let Some(pl) = msg.present_level {
        d.set_item(intern!(py, "present_level"), pl)?;
    }
    if let Some(tl) = msg.target_level {
        d.set_item(intern!(py, "target_level"), tl)?;
    }
    if let Some(pli) = msg.present_lightness {
        d.set_item(intern!(py, "present_lightness"), pli)?;
    }
    if let Some(tli) = msg.target_lightness {
        d.set_item(intern!(py, "target_lightness"), tli)?;
    }
    if let Some(pt) = msg.present_temperature {
        d.set_item(intern!(py, "present_temperature"), pt)?;
    }
    if let Some(tt) = msg.target_temperature {
        d.set_item(intern!(py, "target_temperature"), tt)?;
    }
    if let Some(duv) = msg.delta_uv {
        d.set_item(intern!(py, "delta_uv"), duv)?;
    }
    if let Some(tduv) = msg.target_delta_uv {
        d.set_item(intern!(py, "target_delta_uv"), tduv)?;
    }
    if let Some(ph) = msg.present_hue {
        d.set_item(intern!(py, "present_hue"), ph)?;
    }
    if let Some(ps) = msg.present_saturation {
        d.set_item(intern!(py, "present_saturation"), ps)?;
    }
    if let Some(rgb) = msg.rgb24 {
        d.set_item(intern!(py, "rgb24"), rgb)?;
    }
    if let Some(cs) = msg.cfg_status {
        d.set_item(intern!(py, "status"), cs)?;
    }
    if let Some(ea) = msg.elem_addr {
        d.set_item(intern!(py, "elem_addr"), ea)?;
    }
    if let Some(aki) = msg.app_key_idx {
        d.set_item(intern!(py, "app_key_idx"), aki)?;
    }
    if let Some(ci) = msg.company_id {
        d.set_item(intern!(py, "company_id"), ci)?;
    }
    if let Some(mi) = msg.model_id {
        d.set_item(intern!(py, "model_id"), mi)?;
    }
    if let Some(ih) = msg.indexes_hex {
        d.set_item(intern!(py, "indexes_hex"), ih)?;
    }
    if let Some(pg) = msg.page {
        d.set_item(intern!(py, "page"), pg)?;
    }
    if let Some(comp) = msg.composition {
        d.set_item(intern!(py, "composition"), comp_to_py(py, comp)?)?;
    }
    Ok(d.into())
}

#[pyfunction]
#[pyo3(name = "decode_access_message")]
fn py_decode_access_message(
    py: Python<'_>,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] src: u16,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] dst: u16,
    access: &[u8],
) -> PyResult<Option<PyObject>> {
    let Some(msg) = decode_access_message(src, dst, access) else {
        return Ok(None);
    };
    Ok(Some(decoded_access_message_to_py(py, msg)?))
}

fn comp_to_py(py: Python<'_>, comp: CompositionDataPage0) -> PyResult<PyObject> {
    let cd = PyDict::new_bound(py);
    cd.set_item("cid", comp.cid)?;
    cd.set_item("pid", comp.pid)?;
    cd.set_item("vid", comp.vid)?;
    cd.set_item("crpl", comp.crpl)?;
    cd.set_item("features", comp.features)?;
    cd.set_item("inferred_category", comp.inferred_category)?;
    let els = PyList::empty_bound(py);
    for el in comp.elements {
        let ed = PyDict::new_bound(py);
        ed.set_item("loc", el.loc)?;
        ed.set_item("sig_models", el.sig_models)?;
        ed.set_item("vendor_models", el.vendor_models)?;
        els.append(ed)?;
    }
    cd.set_item("elements", els)?;
    Ok(cd.into())
}

#[pyfunction]
#[pyo3(name = "parse_composition_data_page0")]
fn py_parse_composition_data_page0(py: Python<'_>, data: &[u8]) -> PyResult<Option<PyObject>> {
    match parse_composition_data_page0(data) {
        Some(c) => Ok(Some(comp_to_py(py, c)?)),
        None => Ok(None),
    }
}

#[pyfunction]
#[pyo3(name = "rgb_to_hsl16")]
fn py_rgb_to_hsl16(
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] r: u8,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] g: u8,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] b: u8,
) -> (u16, u16, u16) {
    rgb_to_hsl16(r, g, b)
}

#[pyfunction]
#[pyo3(name = "hsl16_to_rgb")]
fn py_hsl16_to_rgb(
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] hue16: u16,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] sat16: u16,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] light16: u16,
) -> (u8, u8, u8) {
    hsl16_to_rgb(hue16, sat16, light16)
}

#[pyfunction]
#[pyo3(name = "rgb24_to_hsl16")]
fn py_rgb24_to_hsl16(
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u32>")] rgb24: u32,
) -> (u16, u16, u16) {
    rgb24_to_hsl16(rgb24)
}

#[pyfunction]
#[pyo3(name = "hsl16_to_rgb24")]
fn py_hsl16_to_rgb24(
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] hue16: u16,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] sat16: u16,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] light16: u16,
) -> u32 {
    hsl16_to_rgb24(hue16, sat16, light16)
}

#[pyfunction]
#[pyo3(name = "encode_hsl_set", signature = (lightness, hue, saturation, tid, ack=true))]
fn py_encode_hsl_set<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] lightness: u16,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] hue: u16,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] saturation: u16,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] tid: u8,
    ack: bool,
) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &encode_hsl_set(lightness, hue, saturation, tid, ack))
}

#[path = "lib_part_1.rs"]
mod part_1;
#[allow(unused_imports)]
use self::part_1::*;

#[path = "lib_part_2.rs"]
mod part_2;
#[allow(unused_imports)]
use self::part_2::*;
