#![allow(unused_imports)]
use super::*;


#[pymethods]
impl PyEsphomeStreamCodec {
    #[new]
    #[pyo3(signature = (use_noise=false))]
    fn new(use_noise: bool) -> Self {
        Self {
            inner: std::sync::Mutex::new(
                protocols_core::esphome_frame::EsphomeStreamCodec::new(use_noise),
            ),
        }
    }

    fn is_noise(&self) -> bool {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).is_noise()
    }

    fn is_ready(&self) -> bool {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).is_ready()
    }

    fn start_handshake<'py>(
        &self,
        py: Python<'py>,
        psk: &str,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let out = py
            .allow_threads(|| {
                self.inner
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .start_handshake(psk)
            })
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(PyBytes::new_bound(py, &out))
    }

    fn complete_handshake(&self, py: Python<'_>, chunk: BytesLike) -> PyResult<bool> {
        let slice = chunk.as_slice();
        py.allow_threads(|| {
            self.inner
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .complete_handshake(slice)
        })
        .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    fn feed_bytes<'py>(
        &self,
        py: Python<'py>,
        chunk: BytesLike,
    ) -> PyResult<Bound<'py, PyList>> {
        let slice = chunk.as_slice();
        let frames = maybe_allow_threads!(
            py,
            slice.len(),
            self.inner
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .feed_bytes(slice)
        )
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
        let out = PyList::empty_bound(py);
        for (msg_type, payload) in frames {
            let tup = PyTuple::new_bound(
                py,
                [
                    msg_type.into_py(py),
                    PyBytes::new_bound(py, &payload).into_py(py),
                ],
            );
            out.append(tup)?;
        }
        Ok(out)
    }

    fn encode_frame<'py>(
        &self,
        py: Python<'py>,
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u32>")] msg_type: u32,
        payload: BytesLike,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let slice = payload.as_slice();
        let out = maybe_allow_threads!(
            py,
            slice.len(),
            self.inner
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .encode_frame(msg_type, slice)
        )
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(PyBytes::new_bound(py, &out))
    }
}

#[pymethods]
impl PyTelemetryGate {
    #[new]
    #[pyo3(signature = (min_capacity=512, window_s=60.0))]
    fn new(
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<usize>")] min_capacity: usize,
        window_s: f64,
    ) -> Self {
        Self {
            inner: mesh_core::telemetry::TelemetryGate::new(min_capacity, window_s),
        }
    }

    #[getter]
    fn window_s(&self) -> f64 {
        self.inner.window_s()
    }

    #[setter]
    fn set_window_s(&mut self, window_s: f64) {
        self.inner.set_window_s(window_s);
    }

    fn should_emit(&mut self, key: &str, device_class: &str, new_val: f64, now_s: f64) -> bool {
        self.inner.should_emit(key, device_class, new_val, now_s)
    }

    fn invalidate(&mut self, key: &str) -> bool {
        self.inner.invalidate(key)
    }

    fn clear(&mut self) {
        self.inner.clear();
    }

    fn stats(&self, py: Python<'_>) -> PyResult<PyObject> {
        let st = self.inner.stats();
        let d = PyDict::new_bound(py);
        d.set_item(intern!(py, "total_checks"), st.total_checks)?;
        d.set_item(intern!(py, "emitted_writes"), st.emitted_writes)?;
        d.set_item(intern!(py, "suppressed_writes"), st.suppressed_writes)?;
        d.set_item(intern!(py, "active_slots"), st.active_slots)?;
        d.set_item(intern!(py, "capacity"), st.capacity)?;
        Ok(d.into())
    }
}

#[pyfunction]
#[pyo3(name = "is_mains_occupancy_model")]
pub(super) fn py_is_mains_occupancy_model(model: &str) -> bool {
    mesh_core::classify::is_mains_occupancy_model(model)
}

#[pyfunction]
#[pyo3(name = "is_wifi_override_model")]
pub(super) fn py_is_wifi_override_model(model: &str) -> bool {
    mesh_core::classify::is_wifi_override_model(model)
}

#[pyfunction]
#[pyo3(name = "has_cloud_wifi_evidence", signature = (local_ip="", internet_ip="", ssid="", bssid="", pid=""))]
pub(super) fn py_has_cloud_wifi_evidence(
    local_ip: &str,
    internet_ip: &str,
    ssid: &str,
    bssid: &str,
    pid: &str,
) -> bool {
    mesh_core::classify::has_cloud_wifi_evidence(local_ip, internet_ip, ssid, bssid, pid)
}

#[pyfunction]
#[pyo3(name = "sanitize_cloud_local_ip", signature = (local_ip="", internet_ip="", pid="", did=""))]
pub(super) fn py_sanitize_cloud_local_ip(local_ip: &str, internet_ip: &str, pid: &str, did: &str) -> String {
    mesh_core::classify::sanitize_cloud_local_ip(local_ip, internet_ip, pid, did).to_string()
}

#[pyfunction]
#[pyo3(name = "is_stateless_event_or_presence_blt", signature = (did, model="", urn=""))]
pub(super) fn py_is_stateless_event_or_presence_blt(did: &str, model: &str, urn: &str) -> bool {
    mesh_core::classify::is_stateless_event_or_presence_blt(did, model, urn)
}

#[pyfunction]
#[pyo3(
    name = "classify_mesh_power_source",
    signature = (model="", category="", urn="", has_battery_service=false, has_ac_service=false, is_event_only=false)
)]
pub(super) fn py_classify_mesh_power_source(
    model: &str,
    category: &str,
    urn: &str,
    has_battery_service: bool,
    has_ac_service: bool,
    is_event_only: bool,
) -> &'static str {
    mesh_core::classify::classify_mesh_power_source(
        model,
        category,
        urn,
        has_battery_service,
        has_ac_service,
        is_event_only,
    )
    .as_str()
}

#[pyfunction]
#[pyo3(
    name = "is_sleepy_mesh_device",
    signature = (model="", category="", urn="", has_battery_only=false)
)]
pub(super) fn py_is_sleepy_mesh_device(
    model: &str,
    category: &str,
    urn: &str,
    has_battery_only: bool,
) -> bool {
    mesh_core::classify::is_sleepy_mesh_device(model, category, urn, has_battery_only)
}

#[pyfunction]
#[pyo3(
    name = "is_sleepy_device_meta",
    signature = (did="", model="", protocol="", urn="", extra_sleepy=false)
)]
pub(super) fn py_is_sleepy_device_meta(
    did: &str,
    model: &str,
    protocol: &str,
    urn: &str,
    extra_sleepy: bool,
) -> bool {
    mesh_core::classify::is_sleepy_device_meta(did, model, protocol, urn, extra_sleepy)
}

#[pyfunction]
#[pyo3(name = "deadband_threshold_for_class", signature = (device_class, prev_val=0.0))]
pub(super) fn py_deadband_threshold_for_class(device_class: &str, prev_val: f64) -> Option<f64> {
    mesh_core::classify::deadband_threshold_for_class(device_class, prev_val)
}

#[pyfunction]
#[pyo3(name = "should_suppress_jitter", signature = (device_class, prev_val, new_val, elapsed_s, window_s=60.0))]
pub(super) fn py_should_suppress_jitter(
    device_class: &str,
    prev_val: f64,
    new_val: f64,
    elapsed_s: f64,
    window_s: f64,
) -> bool {
    mesh_core::classify::should_suppress_jitter(device_class, prev_val, new_val, elapsed_s, window_s)
}

#[pyfunction]
#[pyo3(name = "content_fingerprint_hex")]
pub(super) fn py_content_fingerprint_hex(py: Python<'_>, data: BytesLike) -> String {
    let slice = data.as_slice();
    maybe_allow_threads!(
        py,
        slice.len(),
        mesh_core::persist::content_fingerprint_hex(slice)
    )
}

#[pyfunction]
#[pyo3(name = "atomic_write_if_changed", signature = (path, data, mode=None, fsync=false))]
pub(super) fn py_atomic_write_if_changed(
    py: Python<'_>,
    path: std::path::PathBuf,
    data: BytesLike,
    #[pyo3(from_py_with = "crate::runtime::py_opt_int_strict::<u32>")] mode: Option<u32>,
    fsync: bool,
) -> PyResult<bool> {
    let slice = data.as_slice();
    py.allow_threads(|| mesh_core::persist::atomic_write_if_changed(&path, slice, mode, fsync))
        .map_err(|e| pyo3::exceptions::PyOSError::new_err(e.to_string()))
}

#[pyfunction]
#[pyo3(name = "evaluate_coin_cell_health", signature = (reported_pct, voltage_mv=None, ambient_temp_c=None, drain_pct_per_day=None))]
pub(super) fn py_evaluate_coin_cell_health(
    #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] reported_pct: u8,
    #[pyo3(from_py_with = "crate::runtime::py_opt_int_strict::<u16>")] voltage_mv: Option<u16>,
    ambient_temp_c: Option<f32>,
    drain_pct_per_day: Option<f32>,
) -> (&'static str, u8, Option<u16>) {
    let rep = mesh_core::health::evaluate_coin_cell_health(
        reported_pct,
        voltage_mv,
        ambient_temp_c,
        drain_pct_per_day,
    );
    (rep.status.as_str(), rep.compensated_pct, rep.estimated_days_left)
}

fn passive_frame_to_py<'py>(
    py: Python<'py>,
    f: mesh_core::PassiveBleFrame,
) -> PyResult<Bound<'py, PyTuple>> {
    let mut rd_items: Vec<PyObject> = Vec::with_capacity(f.readings.len());
    for r in f.readings {
        let v_py: PyObject = match r.value {
            mesh_core::PassiveBleVal::Bool(b) => b.into_py(py),
            mesh_core::PassiveBleVal::Int(i) => i.into_py(py),
            mesh_core::PassiveBleVal::Float(fv) => fv.into_py(py),
        };
        rd_items.push(PyTuple::new_bound(py, &[r.key.into_py(py), v_py]).into_py(py));
    }
    let readings_py = PyTuple::new_bound(py, rd_items);
    Ok(PyTuple::new_bound(
        py,
        &[
            f.mac.into_py(py),
            f.brand.into_py(py),
            f.model.into_py(py),
            f.protocol.into_py(py),
            f.frame_cnt.into_py(py),
            readings_py.into_py(py),
            f.encrypted.into_py(py),
        ],
    ))
}

#[pyfunction]
#[pyo3(name = "normalize_passive_mac")]
pub(super) fn py_normalize_passive_mac(mac: &str) -> Option<String> {
    mesh_core::normalize_passive_mac(mac)
}

#[pyfunction]
#[pyo3(name = "decode_qingping", signature = (raw, fallback_mac = ""))]
pub(super) fn py_decode_qingping<'py>(
    py: Python<'py>,
    raw: BytesLike,
    fallback_mac: &str,
) -> PyResult<Option<Bound<'py, PyTuple>>> {
    match mesh_core::decode_qingping(raw.as_slice(), fallback_mac) {
        Some(f) => Ok(Some(passive_frame_to_py(py, f)?)),
        None => Ok(None),
    }
}

#[pyfunction]
#[pyo3(name = "decode_atc_pvvx", signature = (raw, fallback_mac = ""))]
pub(super) fn py_decode_atc_pvvx<'py>(
    py: Python<'py>,
    raw: BytesLike,
    fallback_mac: &str,
) -> PyResult<Option<Bound<'py, PyTuple>>> {
    match mesh_core::decode_atc_pvvx(raw.as_slice(), fallback_mac) {
        Some(f) => Ok(Some(passive_frame_to_py(py, f)?)),
        None => Ok(None),
    }
}

#[pyfunction]
#[pyo3(name = "decode_switchbot", signature = (service_data = None, manufacturer_data = None, mac = ""))]
pub(super) fn py_decode_switchbot<'py>(
    py: Python<'py>,
    service_data: Option<BytesLike>,
    manufacturer_data: Option<BytesLike>,
    mac: &str,
) -> PyResult<Option<Bound<'py, PyTuple>>> {
    match mesh_core::decode_switchbot(
        service_data.as_ref().map(|b| b.as_slice()),
        manufacturer_data.as_ref().map(|b| b.as_slice()),
        mac,
    ) {
        Some(f) => Ok(Some(passive_frame_to_py(py, f)?)),
        None => Ok(None),
    }
}

#[pyfunction]
#[pyo3(name = "decode_passive_ble_raw_ad")]
pub(super) fn py_decode_passive_ble_raw_ad<'py>(
    py: Python<'py>,
    mac: &str,
    raw_ad: BytesLike,
) -> PyResult<Bound<'py, PyList>> {
    let frames = mesh_core::decode_passive_ble_raw_ad(mac, raw_ad.as_slice());
    let out = PyList::empty_bound(py);
    for f in frames {
        out.append(passive_frame_to_py(py, f)?)?;
    }
    Ok(out)
}

#[pymethods]
impl PyProxyLinkScorer {
    #[new]
    #[pyo3(signature = (ewma_alpha=0.30, stale_after_s=300.0))]
    fn new(ewma_alpha: f64, stale_after_s: f64) -> Self {
        Self {
            inner: std::sync::Mutex::new(mesh_core::health::ProxyLinkScorer::new(
                ewma_alpha,
                stale_after_s,
            )),
        }
    }

    #[pyo3(signature = (device_id, proxy_id, rssi_dbm, room_hint="", now_s=0.0))]
    fn record_rx(
        &self,
        device_id: &str,
        proxy_id: &str,
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<i16>")] rssi_dbm: i16,
        room_hint: &str,
        now_s: f64,
    ) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .record_rx(device_id, proxy_id, rssi_dbm, room_hint, now_s);
    }

    fn record_tx_ack(&self, device_id: &str, proxy_id: &str, ack_ok: bool) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .record_tx_ack(device_id, proxy_id, ack_ok);
    }

    #[pyo3(signature = (device_id, now_s, blocked_proxies=None))]
    fn select_best_proxies(
        &self,
        device_id: &str,
        now_s: f64,
        blocked_proxies: Option<Vec<String>>,
    ) -> (Option<String>, Option<String>) {
        let blocked = blocked_proxies.unwrap_or_default();
        let scorer = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        if blocked.len() > 8 {
            let blocked_set: std::collections::HashSet<&str> =
                blocked.iter().map(String::as_str).collect();
            scorer.select_best_proxies(device_id, now_s, |pid| !blocked_set.contains(pid))
        } else {
            scorer.select_best_proxies(device_id, now_s, |pid| {
                !blocked.iter().any(|b| b == pid)
            })
        }
    }

    #[pyo3(signature = (now_s, weak_rssi_dbm=-85.0))]
    fn detect_blindspots(
        &self,
        now_s: f64,
        weak_rssi_dbm: f64,
    ) -> Vec<(String, String, Option<String>, f64, usize)> {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .detect_blindspots(now_s, weak_rssi_dbm)
            .into_iter()
            .map(|b| {
                (
                    b.device_id,
                    b.room_hint,
                    b.sole_proxy_id,
                    b.best_rssi_dbm,
                    b.proxy_count,
                )
            })
            .collect()
    }
}

#[pymodule]
pub(super) fn xiaomi_mesh_native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<MeshRuntime>()?;
    m.add_class::<PyEsphomeStreamCodec>()?;
    m.add_class::<PyTelemetryGate>()?;
    m.add_class::<PyProxyLinkScorer>()?;
    m.add_function(wrap_pyfunction!(native_version, m)?)?;
    m.add_function(wrap_pyfunction!(native_build_info, m)?)?;
    m.add_function(wrap_pyfunction!(s1, m)?)?;
    m.add_function(wrap_pyfunction!(k1, m)?)?;
    m.add_function(wrap_pyfunction!(k2, m)?)?;
    m.add_function(wrap_pyfunction!(k3, m)?)?;
    m.add_function(wrap_pyfunction!(k4, m)?)?;
    m.add_function(wrap_pyfunction!(aes_cmac, m)?)?;
    m.add_function(wrap_pyfunction!(aes_ecb, m)?)?;
    m.add_function(wrap_pyfunction!(py_aes128_cbc_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(py_aes128_cbc_decrypt, m)?)?;
    m.add_function(wrap_pyfunction!(py_derive_identity_key, m)?)?;
    m.add_function(wrap_pyfunction!(py_derive_beacon_key, m)?)?;
    m.add_function(wrap_pyfunction!(py_verify_secure_network_beacon, m)?)?;
    m.add_function(wrap_pyfunction!(py_match_proxy_service_data, m)?)?;
    m.add_function(wrap_pyfunction!(py_sar_encode, m)?)?;
    m.add_function(wrap_pyfunction!(py_encrypt_network_pdu, m)?)?;
    m.add_function(wrap_pyfunction!(py_decrypt_network_pdu, m)?)?;
    m.add_function(wrap_pyfunction!(py_encrypt_access_payload, m)?)?;
    m.add_function(wrap_pyfunction!(py_decrypt_access_payload, m)?)?;
    m.add_function(wrap_pyfunction!(py_build_segment_ack_pdu, m)?)?;
    m.add_function(wrap_pyfunction!(py_decode_access_message, m)?)?;
    m.add_function(wrap_pyfunction!(py_parse_composition_data_page0, m)?)?;
    m.add_function(wrap_pyfunction!(py_rgb_to_hsl16, m)?)?;
    m.add_function(wrap_pyfunction!(py_hsl16_to_rgb, m)?)?;
    m.add_function(wrap_pyfunction!(py_rgb24_to_hsl16, m)?)?;
    m.add_function(wrap_pyfunction!(py_hsl16_to_rgb24, m)?)?;
    m.add_function(wrap_pyfunction!(py_encode_hsl_set, m)?)?;
    m.add_function(wrap_pyfunction!(py_encode_miot_value, m)?)?;
    m.add_function(wrap_pyfunction!(py_encode_miot_typed_value, m)?)?;
    m.add_function(wrap_pyfunction!(py_decode_miot_value, m)?)?;
    m.add_function(wrap_pyfunction!(py_encode_miot_get_property, m)?)?;
    m.add_function(wrap_pyfunction!(py_encode_miot_set_property, m)?)?;
    m.add_function(wrap_pyfunction!(py_encode_miot_action, m)?)?;
    m.add_function(wrap_pyfunction!(py_pack_two_key_indexes, m)?)?;
    m.add_function(wrap_pyfunction!(py_encode_config_composition_data_get, m)?)?;
    m.add_function(wrap_pyfunction!(py_encode_config_appkey_add, m)?)?;
    m.add_function(wrap_pyfunction!(py_encode_config_model_app_bind, m)?)?;
    m.add_function(wrap_pyfunction!(py_is_placeholder_beaconkey, m)?)?;
    m.add_function(wrap_pyfunction!(py_expand_legacy_beaconkey, m)?)?;
    m.add_function(wrap_pyfunction!(py_build_mibeacon_v4_nonce, m)?)?;
    m.add_function(wrap_pyfunction!(py_build_mibeacon_v2_nonce, m)?)?;
    m.add_function(wrap_pyfunction!(py_parse_mibeacon, m)?)?;
    m.add_function(wrap_pyfunction!(py_decrypt_mibeacon, m)?)?;
    m.add_function(wrap_pyfunction!(py_decrypt_mibeacon_parts, m)?)?;
    m.add_function(wrap_pyfunction!(py_aes128_ccm_decrypt, m)?)?;
    m.add_function(wrap_pyfunction!(py_parse_mibeacon_objects, m)?)?;
    m.add_function(wrap_pyfunction!(py_decode_mibeacon_eid, m)?)?;
    m.add_function(wrap_pyfunction!(py_decode_mibeacon_payload, m)?)?;
    m.add_function(wrap_pyfunction!(py_has_relevant_ble_ad, m)?)?;
    m.add_function(wrap_pyfunction!(py_parse_raw_ble_adv, m)?)?;
    m.add_function(wrap_pyfunction!(py_decode_esphome_raw_advs, m)?)?;
    m.add_function(wrap_pyfunction!(py_normalize_proxy_key, m)?)?;
    m.add_function(wrap_pyfunction!(py_normalize_room_key, m)?)?;
    m.add_function(wrap_pyfunction!(py_canonicalize_room_name, m)?)?;
    m.add_function(wrap_pyfunction!(py_infer_proxy_room_from_peers, m)?)?;
    m.add_function(wrap_pyfunction!(py_infer_nearest_room, m)?)?;
    m.add_function(wrap_pyfunction!(catalog_has_template, m)?)?;
    m.add_function(wrap_pyfunction!(catalog_lookup_model_urn, m)?)?;
    m.add_function(wrap_pyfunction!(catalog_lookup_template_by_urn, m)?)?;
    m.add_function(wrap_pyfunction!(catalog_lookup_template_for_model, m)?)?;
    m.add_function(wrap_pyfunction!(catalog_counts, m)?)?;
    m.add_function(wrap_pyfunction!(catalog_all_models, m)?)?;
    m.add_function(wrap_pyfunction!(catalog_bundled_urns, m)?)?;
    m.add_function(wrap_pyfunction!(catalog_clear_cache, m)?)?;
    m.add_function(wrap_pyfunction!(cloud::cloud_make_nonce, m)?)?;
    m.add_function(wrap_pyfunction!(cloud::py_cloud_sign_nonce, m)?)?;
    m.add_function(wrap_pyfunction!(cloud::py_cloud_signature, m)?)?;
    m.add_function(wrap_pyfunction!(cloud::py_cloud_rc4_crypt, m)?)?;
    m.add_function(wrap_pyfunction!(cloud::py_cloud_encrypt_params, m)?)?;
    m.add_function(wrap_pyfunction!(cloud::py_cloud_decrypt_response_json, m)?)?;
    m.add_function(wrap_pyfunction!(cloud::py_cloud_validate_url, m)?)?;
    m.add_function(wrap_pyfunction!(cloud::py_cloud_start_qr_login, m)?)?;
    m.add_function(wrap_pyfunction!(cloud::py_cloud_poll_lp_once, m)?)?;
    m.add_function(wrap_pyfunction!(cloud::py_cloud_finish_sts, m)?)?;
    m.add_function(wrap_pyfunction!(cloud::py_cloud_api_post_rc4, m)?)?;
    m.add_function(wrap_pyfunction!(cloud::cloud_origin_tuple, m)?)?;
    m.add_function(wrap_pyfunction!(bthome_parse_service_data, m)?)?;
    m.add_function(wrap_pyfunction!(bthome_resolve_mac_be, m)?)?;
    m.add_function(wrap_pyfunction!(mesh_health_percentile, m)?)?;
    m.add_function(wrap_pyfunction!(mesh_health_silence_timeout, m)?)?;
    m.add_function(wrap_pyfunction!(mesh_health_probe_timeout, m)?)?;
    m.add_function(wrap_pyfunction!(py_is_mains_occupancy_model, m)?)?;
    m.add_function(wrap_pyfunction!(py_is_wifi_override_model, m)?)?;
    m.add_function(wrap_pyfunction!(py_has_cloud_wifi_evidence, m)?)?;
    m.add_function(wrap_pyfunction!(py_sanitize_cloud_local_ip, m)?)?;
    m.add_function(wrap_pyfunction!(py_is_stateless_event_or_presence_blt, m)?)?;
    m.add_function(wrap_pyfunction!(py_classify_mesh_power_source, m)?)?;
    m.add_function(wrap_pyfunction!(py_is_sleepy_mesh_device, m)?)?;
    m.add_function(wrap_pyfunction!(py_is_sleepy_device_meta, m)?)?;
    m.add_function(wrap_pyfunction!(py_deadband_threshold_for_class, m)?)?;
    m.add_function(wrap_pyfunction!(py_should_suppress_jitter, m)?)?;
    m.add_function(wrap_pyfunction!(py_content_fingerprint_hex, m)?)?;
    m.add_function(wrap_pyfunction!(py_atomic_write_if_changed, m)?)?;
    m.add_function(wrap_pyfunction!(py_evaluate_coin_cell_health, m)?)?;
    m.add_function(wrap_pyfunction!(py_normalize_passive_mac, m)?)?;
    m.add_function(wrap_pyfunction!(py_decode_qingping, m)?)?;
    m.add_function(wrap_pyfunction!(py_decode_atc_pvvx, m)?)?;
    m.add_function(wrap_pyfunction!(py_decode_switchbot, m)?)?;
    m.add_function(wrap_pyfunction!(py_decode_passive_ble_raw_ad, m)?)?;
    Ok(())
}
