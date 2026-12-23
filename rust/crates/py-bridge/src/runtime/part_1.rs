#![allow(unused_imports)]
use super::*;


#[pymethods]
impl MeshRuntime {
    #[new]
    #[pyo3(signature = (dedup_capacity=2048))]
    pub fn new(dedup_capacity: usize) -> Self {
        Self {
            core: Mutex::new(MeshRuntimeCore::new(dedup_capacity)),
        }
    }

    #[pyo3(signature = (net_key, app_key, iv_index=0, unicast_address=0x7E88, seq=1, committed_watermark=None))]
    pub fn configure(
        &self,
        net_key: &[u8],
        app_key: &[u8],
        iv_index: u32,
        unicast_address: u16,
        seq: u32,
        committed_watermark: Option<u32>,
    ) -> PyResult<()> {
        self.lock_core()?
            .configure(
                net_key,
                app_key,
                iv_index,
                unicast_address,
                seq,
                committed_watermark,
            )
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    #[pyo3(signature = (block_size=DEFAULT_SEQ_BLOCK_STEP))]
    pub fn reserve_seq_block(&self, block_size: u32) -> PyResult<(u32, u32)> {
        Ok(self.lock_core()?.reserve_seq_block(block_size))
    }

    pub fn commit_seq_watermark(&self, persisted_ceiling: u32) -> PyResult<u32> {
        self.lock_core()?
            .commit_seq_watermark(persisted_ceiling)
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    #[pyo3(signature = (did, pri_address, mac="", model="", category="switch", dev_key=None, rules=None))]
    #[allow(clippy::too_many_arguments)]
    pub fn register_mesh_device(
        &self,
        did: &str,
        pri_address: u16,
        mac: &str,
        model: &str,
        category: &str,
        dev_key: Option<&[u8]>,
        rules: Option<Vec<(u8, u8, String, String)>>,
    ) -> PyResult<()> {
        let _ = (model, category);
        self.lock_core()?
            .register_mesh_device(did, pri_address, mac, dev_key, rules);
        Ok(())
    }

    pub fn unregister_mesh_device(&self, did: &str) -> PyResult<bool> {
        Ok(self.lock_core()?.unregister_mesh_device(did))
    }

    #[pyo3(signature = (mac, bindkey, model=""))]
    pub fn register_mibeacon_key(&self, mac: &str, bindkey: &[u8], model: &str) -> PyResult<()> {
        self.lock_core()?
            .register_mibeacon_key(mac, bindkey, model)
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    pub fn unregister_mibeacon_key(&self, mac: &str) -> PyResult<bool> {
        Ok(self.lock_core()?.unregister_mibeacon_key(mac))
    }

    #[pyo3(signature = (proxy_id, gatt_online, adv_tx_capable=false))]
    pub fn set_proxy_gatt_state(
        &self,
        proxy_id: &str,
        gatt_online: bool,
        adv_tx_capable: bool,
    ) -> PyResult<()> {
        self.lock_core()?
            .set_proxy_gatt_state(proxy_id, gatt_online, adv_tx_capable);
        Ok(())
    }

    #[pyo3(signature = (proxy_id, online, gatt_online, adv_tx_capable = None))]
    pub fn set_proxy_state(
        &self,
        proxy_id: &str,
        online: bool,
        gatt_online: bool,
        adv_tx_capable: Option<bool>,
    ) -> PyResult<()> {
        self.lock_core()?
            .set_proxy_state(proxy_id, online, gatt_online, adv_tx_capable);
        Ok(())
    }

    pub fn remove_proxy(&self, proxy_id: &str) -> PyResult<bool> {
        Ok(self.lock_core()?.remove_proxy(proxy_id))
    }

    pub fn network_generation(&self) -> PyResult<u64> {
        Ok(self.lock_core()?.network_generation())
    }

    pub fn last_ingest_status(&self) -> PyResult<u8> {
        Ok(self.lock_core()?.last_ingest_status())
    }

    #[pyo3(signature = (proxy_id, mac, rssi, service_uuid, raw_payload, now_ms=0))]
    #[allow(clippy::too_many_arguments)]
    pub fn ingest_ble_adv(
        &self,
        py: Python<'_>,
        proxy_id: &str,
        mac: &str,
        rssi: i16,
        service_uuid: u16,
        raw_payload: &[u8],
        now_ms: u64,
    ) -> PyResult<PyObject> {
        let (_status, muts) = self.ingest_ble_adv_with_status_inner(
            py,
            proxy_id,
            mac,
            rssi,
            service_uuid,
            raw_payload,
            now_ms,
        )?;
        mutations_to_py(py, muts)
    }

    #[pyo3(signature = (proxy_id, mac, rssi, service_uuid, raw_payload, now_ms=0))]
    #[allow(clippy::too_many_arguments)]
    pub fn ingest_ble_adv_with_status(
        &self,
        py: Python<'_>,
        proxy_id: &str,
        mac: &str,
        rssi: i16,
        service_uuid: u16,
        raw_payload: &[u8],
        now_ms: u64,
    ) -> PyResult<(u8, PyObject)> {
        let (status, muts) = self.ingest_ble_adv_with_status_inner(
            py,
            proxy_id,
            mac,
            rssi,
            service_uuid,
            raw_payload,
            now_ms,
        )?;
        Ok((status, mutations_to_py(py, muts)?))
    }

    pub fn ingest_ble_adv_batch(
        &self,
        py: Python<'_>,
        items: &Bound<'_, PyAny>,
    ) -> PyResult<PyObject> {
        // Zero-copy fast path for exact list/tuple of exact 6-tuples with exact CPython primitives.
        // Never calls arbitrary Python extract() while holding Mutex; falls back to pre-extracting
        // before locking if any element is not an exact CPython primitive.
        if let Ok(list) = items.downcast_exact::<PyList>() {
            let n = list.len();
            let mut out = Vec::with_capacity(n.min(65536));
            let mut fallback_from: Option<usize> = None;
            {
                let mut core = self.lock_core()?;
                for (idx, entry) in list.iter().enumerate() {
                    if !try_ingest_exact_tuple(&mut core, &entry, &mut out)? {
                        fallback_from = Some(idx);
                        break;
                    }
                }
            }
            if let Some(start_idx) = fallback_from {
                let mut parsed = Vec::with_capacity(n.saturating_sub(start_idx));
                let mut total_bytes = 0usize;
                for idx in start_idx..n {
                    let item = list.get_item(idx)?;
                    let row = extract_adv_entry(&item)?;
                    total_bytes += row.4.len();
                    parsed.push(row);
                }
                self.ingest_parsed_advs(py, &parsed, total_bytes, &mut out)?;
            }
            return mutations_to_py(py, out);
        }

        if let Ok(tup) = items.downcast_exact::<PyTuple>() {
            let n = tup.len();
            let mut out = Vec::with_capacity(n.min(65536));
            let mut fallback_from: Option<usize> = None;
            {
                let mut core = self.lock_core()?;
                for (idx, entry) in tup.iter().enumerate() {
                    if !try_ingest_exact_tuple(&mut core, &entry, &mut out)? {
                        fallback_from = Some(idx);
                        break;
                    }
                }
            }
            if let Some(start_idx) = fallback_from {
                let mut parsed = Vec::with_capacity(n.saturating_sub(start_idx));
                let mut total_bytes = 0usize;
                for idx in start_idx..n {
                    let item = tup.get_borrowed_item(idx)?;
                    let row = extract_adv_entry(&item)?;
                    total_bytes += row.4.len();
                    parsed.push(row);
                }
                self.ingest_parsed_advs(py, &parsed, total_bytes, &mut out)?;
            }
            return mutations_to_py(py, out);
        }

        // General iterable fallback: drain before acquiring core lock
        let iter = items.iter()?;
        let mut parsed: Vec<ParsedAdvTuple> = Vec::new();
        if let Ok(len_hint) = items.len() {
            parsed.reserve(len_hint);
        }
        let mut total_bytes = 0usize;
        for entry in iter {
            let entry = entry?;
            let row = extract_adv_entry(&entry)?;
            total_bytes += row.4.len();
            parsed.push(row);
        }
        let mut out = Vec::new();
        self.ingest_parsed_advs(py, &parsed, total_bytes, &mut out)?;
        mutations_to_py(py, out)
    }

    #[pyo3(signature = (proxy_id, payload, now_ms=0))]
    pub fn ingest_esphome_raw_adv_batch(
        &self,
        py: Python<'_>,
        proxy_id: &str,
        payload: &[u8],
        now_ms: u64,
    ) -> PyResult<PyObject> {
        let muts = if payload.len() < 512 {
            self.lock_core()?
                .ingest_esphome_raw_adv_batch(proxy_id, payload, now_ms)
        } else {
            let p_id = proxy_id.to_string();
            let buf = payload.to_vec();
            py.allow_threads(|| -> PyResult<_> {
                Ok(self
                    .lock_core()?
                    .ingest_esphome_raw_adv_batch(&p_id, &buf, now_ms))
            })?
        };
        mutations_to_py(py, muts)
    }

    #[pyo3(signature = (target_addr, command_dict, now_ms=0, force_flush=true, repeat=1, interval_ms=120))]
    #[allow(clippy::too_many_arguments)]
    pub fn prepare_commands(
        &self,
        py: Python<'_>,
        target_addr: u16,
        command_dict: &Bound<'_, PyDict>,
        now_ms: u64,
        force_flush: bool,
        repeat: u8,
        interval_ms: u16,
    ) -> PyResult<PyObject> {
        let op = dict_opt::<String>(command_dict, intern!(py, "op"))?
            .unwrap_or_else(|| "miot_set".to_string());
        let ack = dict_opt::<bool>(command_dict, intern!(py, "ack"))?.unwrap_or(true);
        let cmd = match op.as_str() {
            "miot_get" => {
                let siid = dict_opt::<u8>(command_dict, intern!(py, "siid"))?.unwrap_or(2);
                let piid = dict_opt::<u8>(command_dict, intern!(py, "piid"))?.unwrap_or(1);
                CommandKind::MiotGet { siid, piid }
            }
            "onoff" => {
                let on = dict_opt::<bool>(command_dict, intern!(py, "on"))?.unwrap_or(true);
                CommandKind::GenOnOff { on, ack }
            }
            "ctl" => {
                let lightness =
                    dict_opt::<u16>(command_dict, intern!(py, "lightness"))?.unwrap_or(32768);
                let temp_k =
                    dict_opt::<u16>(command_dict, intern!(py, "temp_k"))?.unwrap_or(4000);
                CommandKind::LightCtl {
                    lightness,
                    temp_k,
                    ack,
                }
            }
            "hsl" => {
                let rgb24 =
                    dict_opt::<u32>(command_dict, intern!(py, "rgb24"))?.unwrap_or(0xFFFFFF);
                let lightness =
                    dict_opt::<u16>(command_dict, intern!(py, "lightness"))?.unwrap_or(32768);
                CommandKind::LightHsl {
                    rgb24,
                    lightness,
                    ack,
                }
            }
            "miot_set" | "miot_prop" => {
                let siid = dict_opt::<u8>(command_dict, intern!(py, "siid"))?.unwrap_or(2);
                let piid = dict_opt::<u8>(command_dict, intern!(py, "piid"))?.unwrap_or(1);
                let fmt = dict_opt::<String>(command_dict, intern!(py, "fmt"))?.unwrap_or_default();
                let val_obj = match command_dict.get_item(intern!(py, "value"))? {
                    Some(v) => v,
                    None => command_dict
                        .get_item(intern!(py, "val"))?
                        .ok_or_else(|| PyValueError::new_err("missing value"))?,
                };
                let val = crate::py_to_miot_val(&val_obj)?;
                CommandKind::MiotProp {
                    siid,
                    piid,
                    fmt,
                    val,
                    ack,
                }
            }
            other => {
                return Err(PyValueError::new_err(format!("unsupported op: {other}")));
            }
        };

        let mut core = self.lock_core()?;
        if force_flush {
            if !core.coalesce.is_empty() {
                core.coalesce
                    .retain(|(_, entry)| !same_coalesce_slot(target_addr, &cmd, entry.target_addr, &entry.cmd));
            }
            let batch = core
                .build_batch_for_cmd(target_addr, &cmd, repeat, interval_ms)
                .map_err(batch_err_to_py)?;
            drop(core);
            return batch_to_py(py, batch, true);
        }

        if let Some(pos) = core
            .coalesce
            .iter()
            .position(|(_, entry)| same_coalesce_slot(target_addr, &cmd, entry.target_addr, &entry.cmd))
        {
            core.coalesce[pos].1.cmd = cmd;
        } else {
            let slot_key = format_slot_key(target_addr, &cmd);
            core.coalesce.push((
                slot_key,
                CoalescedEntry {
                    target_addr,
                    cmd,
                    first_ms: now_ms,
                },
            ));
        }

        let d = PyDict::new_bound(py);
        d.set_item(intern!(py, "coalesced_pending"), true)?;
        d.set_item(intern!(py, "pdus"), PyList::empty_bound(py))?;
        Ok(d.into())
    }

    #[pyo3(signature = (now_ms, repeat=1, interval_ms=120))]
    pub fn flush_coalesced(
        &self,
        py: Python<'_>,
        now_ms: u64,
        repeat: u8,
        interval_ms: u16,
    ) -> PyResult<PyObject> {
        let batches = self
            .lock_core()?
            .flush_coalesced(now_ms, repeat, interval_ms)
            .map_err(batch_err_to_py)?;
        let out = PyList::empty_bound(py);
        for batch in batches {
            out.append(batch_to_py(py, batch, false)?)?;
        }
        Ok(out.into())
    }

    #[pyo3(signature = (mac_or_did, current_proxy=None, hysteresis_db=5))]
    pub fn resolve_nearest_proxy(
        &self,
        mac_or_did: &str,
        current_proxy: Option<&str>,
        hysteresis_db: i16,
    ) -> PyResult<Option<String>> {
        Ok(self
            .lock_core()?
            .resolve_nearest_proxy(mac_or_did, current_proxy, hysteresis_db))
    }

    pub fn proxy_rssi_map(&self, mac_or_did: &str) -> PyResult<BTreeMapWrapper> {
        Ok(BTreeMapWrapper(self.lock_core()?.proxy_rssi_map(mac_or_did)))
    }

    pub fn diagnostics_snapshot(&self, py: Python<'_>) -> PyResult<PyObject> {
        let diag = self.lock_core()?.diagnostics();
        let cat_counts = catalog_store::counts();
        let cat_stats = catalog_store::stats();
        let d = PyDict::new_bound(py);
        let core_rev = crate::resolved_core_rev();
        let short_rev = &core_rev[..core_rev.len().min(7)];
        d.set_item(
            "core_version",
            format!("{}+core.{short_rev}", env!("CARGO_PKG_VERSION")),
        )?;
        d.set_item("core_rev", core_rev)?;
        d.set_item("abi", "abi3-py312")?;
        d.set_item("catalog_models", cat_counts.total_models)?;
        d.set_item("catalog_bundled_specs", cat_counts.bundled_specs)?;
        d.set_item("catalog_rodata_bytes", catalog_store::rodata_bytes())?;
        d.set_item("catalog_entry_cached_bytes", cat_stats.entry_cached_bytes)?;
        d.set_item("catalog_block_cached_bytes", cat_stats.block_cached_bytes)?;
        d.set_item(
            "catalog_block_allocated_bytes",
            cat_stats.block_allocated_bytes,
        )?;
        d.set_item(
            "catalog_block_cached_entries",
            cat_stats.block_cached_entries,
        )?;
        d.set_item("total_adv_ingested", diag.total_adv_in)?;
        d.set_item("ble_engine_total", diag.ble_engine_total)?;
        d.set_item("ble_engine_duplicates", diag.ble_engine_duplicates)?;
        d.set_item("ble_engine_unique", diag.ble_engine_unique)?;
        let dedup_pct = if diag.ble_engine_total > 0 {
            (diag.ble_engine_duplicates as f64) * 100.0 / (diag.ble_engine_total as f64)
        } else {
            0.0
        };
        d.set_item("dedup_drop_pct", (dedup_pct * 100.0).round() / 100.0)?;
        d.set_item("foreign_nid_drops", diag.foreign_nid_drops)?;
        d.set_item("dirty_state_filtered", diag.dirty_filtered)?;
        d.set_item("mesh_packets_decoded", diag.mesh_ok)?;
        d.set_item("sar_reassembled_count", diag.sar_reassembled)?;
        d.set_item("sar_active_sessions", diag.sar_active_sessions)?;
        d.set_item("mibeacon_decoded", diag.mibeacon_ok)?;
        d.set_item("unique_events", diag.unique_events)?;
        d.set_item("emitted_mutations", diag.emitted_total)?;
        d.set_item("tracked_devices", diag.tracked_devices)?;
        d.set_item("registered_mesh_devices", diag.registered_mesh_devices)?;
        d.set_item(
            "registered_mibeacon_devices",
            diag.registered_mibeacon_devices,
        )?;
        d.set_item("seq_current", diag.seq_current)?;
        d.set_item("seq_watermark", diag.seq_watermark)?;
        d.set_item("network_generation", diag.network_generation)?;
        d.set_item("coalesce_queue_len", diag.coalesce_queue_len)?;

        let proxy_dict = PyDict::new_bound(py);
        for p in diag.proxies {
            let pd = PyDict::new_bound(py);
            pd.set_item("id", p.id)?;
            pd.set_item("online", p.online)?;
            pd.set_item("gatt_online", p.gatt_online)?;
            pd.set_item("adv_tx_capable", p.adv_tx_capable)?;
            proxy_dict.set_item(&p.name, pd)?;
        }
        d.set_item("proxies", proxy_dict)?;

        let rssi_topology = PyDict::new_bound(py);
        for (mac_u64, nearest_proxy, best_rssi) in diag.rssi_topology {
            let mac_lbl = format!("dev_{:04x}", mac_u64 & 0xFFFF);
            let td = PyDict::new_bound(py);
            td.set_item("nearest_proxy", nearest_proxy)?;
            td.set_item("best_rssi", (best_rssi * 10.0).round() / 10.0)?;
            rssi_topology.set_item(mac_lbl, td)?;
        }
        d.set_item("rssi_topology", rssi_topology)?;
        Ok(d.into())
    }
}

impl IntoPy<PyObject> for BTreeMapWrapper {
    fn into_py(self, py: Python<'_>) -> PyObject {
        let d = PyDict::new_bound(py);
        for (k, v) in self.0 {
            let _ = d.set_item(k, v);
        }
        d.into()
    }
}
