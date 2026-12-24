#![allow(unused_imports)]
use super::*;


#[pyfunction]
#[pyo3(name = "encode_miot_value")]
pub(super) fn py_encode_miot_value<'py>(
    py: Python<'py>,
    fmt: &str,
    value: &Bound<'_, PyAny>,
) -> PyResult<Option<Bound<'py, PyBytes>>> {
    let mv = py_to_miot_val(value)?;
    Ok(encode_miot_value(fmt, &mv).map(|v| PyBytes::new_bound(py, &v)))
}

#[pyfunction]
#[pyo3(name = "encode_miot_typed_value")]
pub(super) fn py_encode_miot_typed_value<'py>(
    py: Python<'py>,
    fmt: &str,
    value: &Bound<'_, PyAny>,
) -> PyResult<Option<(Bound<'py, PyBytes>, u8)>> {
    let mv = py_to_miot_val(value)?;
    Ok(encode_miot_typed_value(fmt, &mv).map(|(b, mt)| (PyBytes::new_bound(py, &b), mt)))
}

#[pyfunction]
#[pyo3(name = "decode_miot_value", signature = (fmt, raw, miot_type=None, strict_len=true))]
pub(super) fn py_decode_miot_value(
    py: Python<'_>,
    fmt: &str,
    raw: &[u8],
    #[pyo3(from_py_with = "crate::runtime::py_opt_int_strict::<u8>")] miot_type: Option<u8>,
    strict_len: bool,
) -> Option<PyObject> {
    decode_miot_value(fmt, raw, miot_type, strict_len).map(|mv| miot_val_to_py(py, mv))
}

#[pyfunction]
#[pyo3(name = "encode_miot_get_property")]
pub(super) fn py_encode_miot_get_property<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] siid: u8,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] piid: u8,
) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &encode_miot_get_property(siid, piid))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[pyo3(name = "encode_miot_set_property", signature = (siid, piid, value, ack=true, tid=None, miot_type=Some(0), pad_to_4=true, omit_tail_when_no_tid=true))]
pub(super) fn py_encode_miot_set_property<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] siid: u8,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] piid: u8,
    value: &[u8],
    ack: bool,
    #[pyo3(from_py_with = "crate::runtime::py_opt_int_strict::<u8>")] tid: Option<u8>,
    #[pyo3(from_py_with = "crate::runtime::py_opt_int_strict::<u8>")] miot_type: Option<u8>,
    pad_to_4: bool,
    omit_tail_when_no_tid: bool,
) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(
        py,
        &encode_miot_set_property(
            siid,
            piid,
            value,
            ack,
            tid,
            miot_type,
            pad_to_4,
            omit_tail_when_no_tid,
        ),
    )
}

#[pyfunction]
#[pyo3(name = "encode_miot_action", signature = (siid, aiid, tid, in_bytes=None, tid_after=true))]
pub(super) fn py_encode_miot_action<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] siid: u8,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] aiid: u8,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] tid: u8,
    in_bytes: Option<&[u8]>,
    tid_after: bool,
) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(
        py,
        &encode_miot_action(siid, aiid, tid, in_bytes.unwrap_or(&[]), tid_after),
    )
}

#[pyfunction]
#[pyo3(name = "pack_two_key_indexes")]
pub(super) fn py_pack_two_key_indexes<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] first: u16,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] second: u16,
) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &pack_two_key_indexes(first, second))
}

#[pyfunction]
#[pyo3(name = "encode_config_composition_data_get", signature = (page=0))]
pub(super) fn py_encode_config_composition_data_get<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] page: u8,
) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &encode_config_composition_data_get(page))
}

#[pyfunction]
#[pyo3(name = "encode_config_appkey_add", signature = (app_key, net_key_idx=0, app_key_idx=0))]
pub(super) fn py_encode_config_appkey_add<'py>(
    py: Python<'py>,
    app_key: &[u8],
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] net_key_idx: u16,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] app_key_idx: u16,
) -> PyResult<Bound<'py, PyBytes>> {
    let k: &[u8; 16] = app_key.try_into().map_err(|_| PyValueError::new_err("app_key must be 16 bytes"))?;
    Ok(PyBytes::new_bound(py, &encode_config_appkey_add(k, net_key_idx, app_key_idx)))
}

#[pyfunction]
#[pyo3(name = "encode_config_model_app_bind", signature = (elem_addr, model_id, app_key_idx=0, company_id=None))]
pub(super) fn py_encode_config_model_app_bind<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] elem_addr: u16,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] model_id: u16,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] app_key_idx: u16,
    #[pyo3(from_py_with = "crate::runtime::py_opt_int_strict::<u16>")] company_id: Option<u16>,
) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(
        py,
        &encode_config_model_app_bind(elem_addr, model_id, app_key_idx, company_id),
    )
}

#[pyfunction]
#[pyo3(name = "is_placeholder_beaconkey")]
pub(super) fn py_is_placeholder_beaconkey(raw: &[u8]) -> bool {
    is_placeholder_beaconkey(raw)
}

#[pyfunction]
#[pyo3(name = "expand_legacy_beaconkey", signature = (beaconkey, strict=false))]
pub(super) fn py_expand_legacy_beaconkey<'py>(
    py: Python<'py>,
    beaconkey: &[u8],
    strict: bool,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = expand_legacy_beaconkey(beaconkey, strict)
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
#[pyo3(name = "build_mibeacon_v4_nonce")]
pub(super) fn py_build_mibeacon_v4_nonce<'py>(
    py: Python<'py>,
    mac_le: &[u8],
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] pdid: u16,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] frame_cnt: u8,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] ext0: u8,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] ext1: u8,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] ext2: u8,
) -> PyResult<Bound<'py, PyBytes>> {
    let m: &[u8; 6] = mac_le.try_into().map_err(|_| PyValueError::new_err("mac_le must be 6 bytes"))?;
    Ok(PyBytes::new_bound(
        py,
        &build_mibeacon_v4_nonce(m, pdid, frame_cnt, ext0, ext1, ext2),
    ))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[pyo3(name = "build_mibeacon_v2_nonce")]
pub(super) fn py_build_mibeacon_v2_nonce<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] frame_ctrl: u16,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] pdid: u16,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] frame_cnt: u8,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] ext0: u8,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] ext1: u8,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] ext2: u8,
    mac_le: &[u8],
) -> PyResult<Bound<'py, PyBytes>> {
    let m: &[u8; 6] = mac_le.try_into().map_err(|_| PyValueError::new_err("mac_le must be 6 bytes"))?;
    Ok(PyBytes::new_bound(
        py,
        &build_mibeacon_v2_nonce(frame_ctrl, pdid, frame_cnt, ext0, ext1, ext2, m),
    ))
}

#[pyfunction]
#[pyo3(name = "parse_mibeacon", signature = (raw, fallback_mac=""))]
pub(super) fn py_parse_mibeacon(py: Python<'_>, raw: &[u8], fallback_mac: &str) -> PyResult<Option<PyObject>> {
    let fb = if fallback_mac.is_empty() { None } else { Some(fallback_mac) };
    let Ok(f) = parse_mibeacon(raw, fb) else {
        return Ok(None);
    };
    let d = PyDict::new_bound(py);
    d.set_item(intern!(py, "version"), f.version)?;
    d.set_item(intern!(py, "frame_ctrl"), f.frame_ctrl)?;
    d.set_item(intern!(py, "product_id"), f.product_id)?;
    d.set_item(intern!(py, "frame_cnt"), f.frame_cnt)?;
    d.set_item(intern!(py, "mac"), f.mac)?;
    d.set_item(intern!(py, "mac_le"), PyBytes::new_bound(py, &f.mac_le))?;
    d.set_item(intern!(py, "encrypted"), f.encrypted)?;
    d.set_item(intern!(py, "has_object"), f.has_object)?;
    d.set_item(intern!(py, "is_mesh"), f.is_mesh)?;
    d.set_item(intern!(py, "registered"), f.registered)?;
    d.set_item(intern!(py, "auth_mode"), f.auth_mode)?;
    d.set_item(intern!(py, "capability"), f.capability)?;
    d.set_item(intern!(py, "payload"), PyBytes::new_bound(py, &f.payload))?;
    d.set_item(intern!(py, "mesh_info"), f.mesh_info)?;
    Ok(Some(d.into()))
}

#[pyfunction]
#[pyo3(name = "decrypt_mibeacon", signature = (raw, bindkey, fallback_mac=""))]
pub(super) fn py_decrypt_mibeacon<'py>(
    py: Python<'py>,
    raw: &[u8],
    bindkey: &[u8],
    fallback_mac: &str,
) -> Option<(Bound<'py, PyBytes>, u32)> {
    let fb = if fallback_mac.is_empty() { None } else { Some(fallback_mac) };
    let frame = parse_mibeacon(raw, fb).ok()?;
    let (plain, cnt) = decrypt_mibeacon_frame(&frame, bindkey).ok()?;
    Some((PyBytes::new_bound(py, &plain), cnt))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[pyo3(name = "decrypt_mibeacon_parts")]
pub(super) fn py_decrypt_mibeacon_parts<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] version: u8,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] frame_ctrl: u16,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] pdid: u16,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] frame_cnt: u8,
    mac_le: &[u8],
    payload: &[u8],
    bindkey: &[u8],
    has_object: bool,
    encrypted: bool,
) -> Option<(Bound<'py, PyBytes>, u32)> {
    let ml: [u8; 6] = mac_le.try_into().ok()?;
    let frame = MiBeaconFrameRef {
        version,
        frame_ctrl,
        product_id: pdid,
        frame_cnt,
        mac_le: ml,
        mac_u64: mac_le_to_u64(&ml),
        encrypted,
        has_object,
        is_mesh: (frame_ctrl & 0x0080) != 0,
        registered: (frame_ctrl & 0x0100) != 0,
        auth_mode: ((frame_ctrl >> 10) & 0x03) as u8,
        capability: None,
        payload,
        mesh_info: 0,
    };
    let (plain, cnt) = decrypt_mibeacon_ref_with_cipher(&frame, None, bindkey).ok()?;
    Some((PyBytes::new_bound(py, &plain), cnt))
}

#[pyfunction]
#[pyo3(name = "aes128_ccm_decrypt")]
pub(super) fn py_aes128_ccm_decrypt<'py>(
    py: Python<'py>,
    key: BytesLike,
    nonce: BytesLike,
    aad: BytesLike,
    ciphertext: BytesLike,
    tag: BytesLike,
) -> Option<Bound<'py, PyBytes>> {
    let k16: &[u8; 16] = key.as_slice().try_into().ok()?;
    let total_len = aad.len().saturating_add(ciphertext.len());
    let plain = maybe_allow_threads!(
        py,
        total_len,
        aes128_ccm_decrypt(
            k16,
            nonce.as_slice(),
            aad.as_slice(),
            ciphertext.as_slice(),
            tag.as_slice(),
        )
    )
    .ok()?;
    Some(PyBytes::new_bound(py, &plain))
}

#[pyfunction]
#[pyo3(name = "parse_mibeacon_objects", signature = (plaintext, stop_on_zero_len=true))]
pub(super) fn py_parse_mibeacon_objects<'py>(
    py: Python<'py>,
    plaintext: &[u8],
    stop_on_zero_len: bool,
) -> Vec<(u16, Bound<'py, PyBytes>)> {
    parse_mibeacon_objects(plaintext, stop_on_zero_len)
        .into_iter()
        .map(|(eid, data)| (eid, PyBytes::new_bound(py, &data)))
        .collect()
}

#[pyfunction]
#[pyo3(name = "decode_mibeacon_eid", signature = (eid, edata, model=""))]
pub(super) fn py_decode_mibeacon_eid(
    py: Python<'_>,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] eid: u16,
    edata: &[u8],
    model: &str,
) -> PyResult<PyObject> {
    eid_items_to_py(py, decode_mibeacon_eid(eid, edata, model))
}

#[pyfunction]
#[pyo3(name = "decode_mibeacon_payload", signature = (plaintext, model=""))]
pub(super) fn py_decode_mibeacon_payload(
    py: Python<'_>,
    plaintext: &[u8],
    model: &str,
) -> PyResult<PyObject> {
    eid_items_to_py(py, decode_mibeacon_payload(plaintext, model))
}

#[pyfunction]
#[pyo3(name = "has_relevant_ble_ad")]
pub(super) fn py_has_relevant_ble_ad(raw: &[u8]) -> bool {
    has_relevant_ble_ad(raw)
}

pub(super) fn parsed_ble_adv_ref_to_py_dict<'py>(
    py: Python<'py>,
    p: ParsedBleAdvRef<'_>,
) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new_bound(py);
    let mm = PyList::new_bound(py, p.mesh_message.into_iter().map(|v| PyBytes::new_bound(py, v)));
    let mb = PyList::new_bound(py, p.mesh_beacon.into_iter().map(|v| PyBytes::new_bound(py, v)));
    let sd16 = PyDict::new_bound(py);
    for (u, v) in p.svc_data_16 {
        sd16.set_item(u, PyBytes::new_bound(py, v))?;
    }
    let mfr = PyDict::new_bound(py);
    for (cid, v) in p.mfr_data {
        mfr.set_item(cid, PyBytes::new_bound(py, v))?;
    }
    d.set_item(intern!(py, "mesh_message"), mm)?;
    d.set_item(intern!(py, "mesh_beacon"), mb)?;
    d.set_item(intern!(py, "service_data_16"), sd16)?;
    d.set_item(intern!(py, "uuids_16"), p.uuids_16)?;
    d.set_item(intern!(py, "manufacturer_data"), mfr)?;
    d.set_item(intern!(py, "local_name"), p.local_name.as_ref())?;
    d.set_item(intern!(py, "relevant"), p.relevant)?;
    Ok(d)
}

#[pyfunction]
#[pyo3(name = "parse_raw_ble_adv", signature = (raw_ad, require_relevant=false))]
pub(super) fn py_parse_raw_ble_adv(
    py: Python<'_>,
    raw_ad: &[u8],
    require_relevant: bool,
) -> PyResult<Option<PyObject>> {
    let Some(p) = parse_raw_ble_adv_ref(raw_ad, require_relevant) else {
        return Ok(None);
    };
    Ok(Some(parsed_ble_adv_ref_to_py_dict(py, p)?.into()))
}

#[pyfunction]
#[pyo3(name = "decode_esphome_raw_advs", signature = (payload, relevant_only=true, collect_adv=true))]
pub(super) fn py_decode_esphome_raw_advs(
    py: Python<'_>,
    payload: BytesLike,
    relevant_only: bool,
    collect_adv: bool,
) -> PyResult<(usize, PyObject)> {
    let slice = payload.as_slice();
    if !collect_adv {
        let count_fn = || {
            let mut count = 0usize;
            for_each_esphome_raw_adv(slice, false, |_adv| {
                count += 1;
            });
            count
        };
        let total_count = if slice.len() >= GIL_RELEASE_ADV_BYTES {
            py.allow_threads(count_fn)
        } else {
            count_fn()
        };
        return Ok((total_count, PyList::empty_bound(py).into()));
    }
    let out = PyList::empty_bound(py);
    let k_address = intern!(py, "address");
    let k_rssi = intern!(py, "rssi");
    let k_address_type = intern!(py, "address_type");
    if slice.len() >= GIL_RELEASE_ADV_BYTES {
        let (total_count, items) = py.allow_threads(|| {
            let mut count = 0usize;
            let mut kept = Vec::new();
            for_each_esphome_raw_adv(slice, false, |adv| {
                count += 1;
                if adv.data.is_empty() && relevant_only {
                    return;
                }
                if let Some(parsed) = parse_raw_ble_adv_ref(adv.data, relevant_only) {
                    kept.push((adv.address, adv.rssi, adv.address_type, parsed));
                }
            });
            (count, kept)
        });
        for (address, rssi, address_type, parsed) in items {
            let d = parsed_ble_adv_ref_to_py_dict(py, parsed)?;
            d.set_item(k_address, address)?;
            d.set_item(k_rssi, rssi)?;
            d.set_item(k_address_type, address_type)?;
            out.append(d)?;
        }
        return Ok((total_count, out.into()));
    }
    let mut total_count = 0usize;
    let mut err: Option<PyErr> = None;
    for_each_esphome_raw_adv(slice, false, |adv| {
        if err.is_some() {
            return;
        }
        total_count += 1;
        if adv.data.is_empty() && relevant_only {
            return;
        }
        if let Some(parsed) = parse_raw_ble_adv_ref(adv.data, relevant_only) {
            match parsed_ble_adv_ref_to_py_dict(py, parsed) {
                Ok(d) => {
                    if let Err(e) = d
                        .set_item(k_address, adv.address)
                        .and_then(|_| d.set_item(k_rssi, adv.rssi))
                        .and_then(|_| d.set_item(k_address_type, adv.address_type))
                        .and_then(|_| out.append(d))
                    {
                        err = Some(e);
                    }
                }
                Err(e) => err = Some(e),
            }
        }
    });
    if let Some(e) = err {
        return Err(e);
    }
    Ok((total_count, out.into()))
}

#[pyfunction]
#[pyo3(name = "normalize_proxy_key")]
pub(super) fn py_normalize_proxy_key(raw: &str) -> String {
    normalize_proxy_key(raw)
}

#[pyfunction]
#[pyo3(name = "normalize_room_key")]
pub(super) fn py_normalize_room_key(name: &str) -> String {
    normalize_room_key(name)
}

#[pyfunction]
#[pyo3(name = "canonicalize_room_name", signature = (candidate, known_rooms=vec![]))]
pub(super) fn py_canonicalize_room_name(candidate: &str, known_rooms: Vec<String>) -> String {
    canonicalize_room_name(candidate, &known_rooms)
}

pub(super) fn parse_peers(peers_raw: Vec<(String, String, Vec<(String, f64)>)>) -> Vec<PeerRoomSample> {
    peers_raw
        .into_iter()
        .map(|(key, room, proxy_rssi)| PeerRoomSample {
            key,
            room,
            proxy_rssi,
        })
        .collect()
}

#[pyfunction]
#[pyo3(name = "infer_proxy_room_from_peers", signature = (proxy_aliases, peers, forward_hits=vec![], known_rooms=vec![]))]
pub(super) fn py_infer_proxy_room_from_peers(
    proxy_aliases: Vec<String>,
    peers: Vec<(String, String, Vec<(String, f64)>)>,
    forward_hits: Vec<(String, f64)>,
    known_rooms: Vec<String>,
) -> Option<(String, String)> {
    infer_proxy_room_from_peers(&proxy_aliases, &parse_peers(peers), &forward_hits, &known_rooms)
}

#[pyfunction]
#[pyo3(name = "infer_nearest_room", signature = (target_key, proxy_scores, proxy_rooms=vec![], peers=vec![], known_rooms=vec![]))]
pub(super) fn py_infer_nearest_room(
    target_key: &str,
    proxy_scores: Vec<(String, f64)>,
    proxy_rooms: Vec<(String, String)>,
    peers: Vec<(String, String, Vec<(String, f64)>)>,
    known_rooms: Vec<String>,
) -> Option<(String, String)> {
    infer_nearest_room(target_key, &proxy_scores, &proxy_rooms, &parse_peers(peers), &known_rooms)
}

// ---------------------------------------------------------------------------
// Catalog (.rodata zero-IO) bindings
// ---------------------------------------------------------------------------

#[pyfunction]
pub(super) fn catalog_has_template(urn: &str) -> bool {
    catalog_store::has_template(urn)
}

#[pyfunction]
pub(super) fn catalog_lookup_model_urn(model: &str) -> Option<String> {
    catalog_store::lookup_model_urn(model)
}

#[pyfunction]
pub(super) fn catalog_lookup_template_by_urn<'py>(
    py: Python<'py>,
    urn: &str,
) -> Option<Bound<'py, PyBytes>> {
    py.allow_threads(|| catalog_store::lookup_template_arc_by_urn(urn))
        .map(|v| PyBytes::new_bound(py, &v))
}

#[pyfunction]
pub(super) fn catalog_lookup_template_for_model<'py>(
    py: Python<'py>,
    model: &str,
) -> Option<(String, Bound<'py, PyBytes>)> {
    py.allow_threads(|| catalog_store::lookup_template_arc_for_model(model))
        .map(|(urn, tpl)| (urn, PyBytes::new_bound(py, &tpl)))
}

#[pyfunction]
pub(super) fn catalog_counts(py: Python<'_>) -> PyResult<PyObject> {
    let c = catalog_store::counts();
    let d = PyDict::new_bound(py);
    d.set_item(intern!(py, "total_models"), c.total_models)?;
    d.set_item(intern!(py, "bundled_specs"), c.bundled_specs)?;
    d.set_item(intern!(py, "dt_count"), c.dt_count)?;
    d.set_item(intern!(py, "template_count"), c.template_count)?;
    d.set_item(intern!(py, "rodata_bytes"), catalog_store::rodata_bytes())?;
    Ok(d.into())
}

#[pyfunction]
pub(super) fn catalog_all_models() -> PyResult<Vec<String>> {
    Ok(catalog_store::all_models_slice().to_vec())
}

#[pyfunction]
pub(super) fn catalog_bundled_urns(py: Python<'_>) -> PyResult<PyObject> {
    let map = catalog_store::bundled_urns_map();
    let d = PyDict::new_bound(py);
    for (k, v) in map {
        d.set_item(k, *v)?;
    }
    Ok(d.into())
}

#[pyfunction]
pub(super) fn catalog_clear_cache() {
    catalog_store::clear_cache();
}

#[pyfunction]
#[pyo3(signature = (uuid16, payload, mac = "", bindkey = None))]
pub(super) fn bthome_parse_service_data<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] uuid16: u16,
    payload: &Bound<'py, PyAny>,
    mac: &str,
    bindkey: Option<&Bound<'py, PyAny>>,
) -> PyResult<(
    u8,
    String,
    bool,
    bool,
    Option<i64>,
    Option<u32>,
    Bound<'py, PyList>,
)> {
    let payload_bl = extract_bytes_or_seq(payload)?;
    let bk_bl = match bindkey {
        Some(b) if !b.is_none() => Some(extract_bytes_or_seq(b)?),
        _ => None,
    };
    let frame = mesh_core::bthome::parse_bthome_service_data(
        uuid16,
        payload_bl.as_slice(),
        mac,
        bk_bl.as_ref().map(BytesLike::as_slice),
    )
    .map_err(|e| PyValueError::new_err(e.to_string()))?;
    let meas_list = PyList::empty_bound(py);
    for m in frame.measurements {
        let py_val: PyObject = match m.value {
            mesh_core::bthome::BthomeVal::Bool(b) => b.into_py(py),
            mesh_core::bthome::BthomeVal::Int(i) => i.into_py(py),
            mesh_core::bthome::BthomeVal::Float(f) => f.into_py(py),
            mesh_core::bthome::BthomeVal::Str(s) => s.into_py(py),
        };
        let tup = PyTuple::new_bound(
            py,
            [
                m.obj_id.into_py(py),
                m.name.into_py(py),
                m.kind.into_py(py),
                py_val,
                m.unit.into_py(py),
                m.event_steps.into_py(py),
            ],
        );
        meas_list.append(tup)?;
    }
    Ok((
        frame.version,
        frame.mac,
        frame.encrypted,
        frame.trigger_based,
        frame.packet_id,
        frame.counter,
        meas_list,
    ))
}

#[pyfunction]
pub(super) fn bthome_resolve_mac_be<'py>(
    py: Python<'py>,
    mac: &str,
) -> (String, Bound<'py, PyBytes>) {
    let (clean, be_opt) = mesh_core::bthome::resolve_bthome_mac_be(mac);
    match be_opt {
        Some(be) => (clean, PyBytes::new_bound(py, &be)),
        None => (clean, PyBytes::new_bound(py, &[])),
    }
}

#[pyfunction]
pub(super) fn mesh_health_percentile(samples: Vec<f64>, pct: f64) -> Option<f64> {
    mesh_core::health::percentile_slice(&samples, pct)
}

#[pyfunction]
#[pyo3(signature = (
    has_periodic_traffic,
    ema_interval,
    passive_intervals,
    is_unknown_power,
    packet_loss_rate,
    jitter_s,
    min_silence_timeout_s,
    max_silence_timeout_s,
    fallback_silence_timeout_s,
    unknown_silence_timeout_s,
    silence_multiplier,
    direct_jitter_max_s,
    fallback_jitter_max_s
))]
#[allow(clippy::too_many_arguments)]
pub(super) fn mesh_health_silence_timeout(
    has_periodic_traffic: bool,
    ema_interval: Option<f64>,
    passive_intervals: Vec<f64>,
    is_unknown_power: bool,
    packet_loss_rate: f64,
    jitter_s: f64,
    min_silence_timeout_s: f64,
    max_silence_timeout_s: f64,
    fallback_silence_timeout_s: f64,
    unknown_silence_timeout_s: f64,
    silence_multiplier: f64,
    direct_jitter_max_s: f64,
    fallback_jitter_max_s: f64,
) -> f64 {
    let p75 = mesh_core::health::percentile_slice(&passive_intervals, 0.75);
    mesh_core::health::compute_silence_timeout(
        has_periodic_traffic,
        ema_interval,
        p75,
        is_unknown_power,
        packet_loss_rate,
        jitter_s,
        min_silence_timeout_s,
        max_silence_timeout_s,
        fallback_silence_timeout_s,
        unknown_silence_timeout_s,
        silence_multiplier,
        direct_jitter_max_s,
        fallback_jitter_max_s,
    )
}

#[pyfunction]
pub(super) fn mesh_health_probe_timeout(
    rtt_samples_ms: Vec<f64>,
    packet_loss_rate: f64,
    probe_timeout_s: f64,
    min_probe_timeout_s: f64,
    max_probe_timeout_s: f64,
) -> f64 {
    let p90 = mesh_core::health::percentile_slice(&rtt_samples_ms, 0.90);
    mesh_core::health::compute_probe_timeout(
        p90,
        packet_loss_rate,
        probe_timeout_s,
        min_probe_timeout_s,
        max_probe_timeout_s,
    )
}
