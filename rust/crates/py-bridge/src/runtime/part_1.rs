#![allow(unused_imports)]
use super::*;


#[pymethods]
impl MeshRuntime {
    #[new]
    #[pyo3(signature = (dedup_capacity=2048))]
    pub fn new(
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<usize>")] dedup_capacity: usize,
    ) -> Self {
        Self {
            core: Mutex::new(MeshRuntimeCore::new(dedup_capacity)),
        }
    }

    #[pyo3(signature = (net_key, app_key, iv_index=0, unicast_address=0x7E88, seq=1, committed_watermark=None))]
    pub fn configure(
        &self,
        net_key: &[u8],
        app_key: &[u8],
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u32>")] iv_index: u32,
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] unicast_address: u16,
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u32>")] seq: u32,
        #[pyo3(from_py_with = "crate::runtime::py_opt_int_strict::<u32>")]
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
    pub fn reserve_seq_block(
        &self,
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u32>")] block_size: u32,
    ) -> PyResult<(u32, u32)> {
        Ok(self.lock_core()?.reserve_seq_block(block_size))
    }

    pub fn commit_seq_watermark(
        &self,
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u32>")] persisted_ceiling: u32,
    ) -> PyResult<u32> {
        self.lock_core()?
            .commit_seq_watermark(persisted_ceiling)
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    #[pyo3(signature = (did, pri_address, mac="", model="", category="switch", dev_key=None, rules=None))]
    #[allow(clippy::too_many_arguments)]
    pub fn register_mesh_device(
        &self,
        did: &str,
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] pri_address: u16,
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
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<i16>")] rssi: i16,
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] service_uuid: u16,
        raw_payload: &[u8],
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u64>")] now_ms: u64,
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
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<i16>")] rssi: i16,
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] service_uuid: u16,
        raw_payload: &[u8],
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u64>")] now_ms: u64,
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
        // Zero-copy fast path for small, uncontended exact lists/tuples of exact 6-tuples.
        // Large batches, contended locks, and payloads >= GIL_RELEASE_ADV_BYTES extract first
        // and run inside `py.allow_threads` to avoid stalling Python threads on `self.core`.
        if let Ok(list) = items.downcast_exact::<PyList>() {
            let n = list.len();
            let mut out = Vec::with_capacity(n.min(MAX_ADV_BATCH_RESERVE));
            let mut fallback_from: Option<usize> = None;
            let mut force_release = n > INLINE_EXACT_BATCH_LIMIT;
            if !force_release {
                match self.core.try_lock() {
                    Ok(mut core) => {
                        let mut inline_bytes = 0usize;
                        for (idx, entry) in list.iter().enumerate() {
                            let budget = GIL_RELEASE_ADV_BYTES.saturating_sub(inline_bytes);
                            match try_ingest_exact_tuple(&mut core, &entry, budget, &mut out)? {
                                Some(len) => inline_bytes += len,
                                None => {
                                    fallback_from = Some(idx);
                                    break;
                                }
                            }
                        }
                    }
                    Err(TryLockError::WouldBlock) => {
                        force_release = true;
                        fallback_from = Some(0);
                    }
                    Err(TryLockError::Poisoned(_)) => {
                        return Err(PyRuntimeError::new_err("MeshRuntime mutex poisoned"));
                    }
                }
            } else {
                fallback_from = Some(0);
            }
            if let Some(start_idx) = fallback_from {
                let mut parsed =
                    Vec::with_capacity(n.saturating_sub(start_idx).min(MAX_ADV_BATCH_RESERVE));
                let mut total_bytes = 0usize;
                for idx in start_idx..n {
                    let item = list.get_item(idx)?;
                    let row = extract_adv_entry(&item)?;
                    total_bytes += row.4.len();
                    parsed.push(row);
                }
                self.ingest_parsed_advs_with_policy(
                    py,
                    &parsed,
                    total_bytes,
                    force_release,
                    &mut out,
                )?;
            }
            return mutations_to_py(py, out);
        }

        if let Ok(tup) = items.downcast_exact::<PyTuple>() {
            let n = tup.len();
            let mut out = Vec::with_capacity(n.min(MAX_ADV_BATCH_RESERVE));
            let mut fallback_from: Option<usize> = None;
            let mut force_release = n > INLINE_EXACT_BATCH_LIMIT;
            if !force_release {
                match self.core.try_lock() {
                    Ok(mut core) => {
                        let mut inline_bytes = 0usize;
                        for (idx, entry) in tup.iter().enumerate() {
                            let budget = GIL_RELEASE_ADV_BYTES.saturating_sub(inline_bytes);
                            match try_ingest_exact_tuple(&mut core, &entry, budget, &mut out)? {
                                Some(len) => inline_bytes += len,
                                None => {
                                    fallback_from = Some(idx);
                                    break;
                                }
                            }
                        }
                    }
                    Err(TryLockError::WouldBlock) => {
                        force_release = true;
                        fallback_from = Some(0);
                    }
                    Err(TryLockError::Poisoned(_)) => {
                        return Err(PyRuntimeError::new_err("MeshRuntime mutex poisoned"));
                    }
                }
            } else {
                fallback_from = Some(0);
            }
            if let Some(start_idx) = fallback_from {
                let mut parsed =
                    Vec::with_capacity(n.saturating_sub(start_idx).min(MAX_ADV_BATCH_RESERVE));
                let mut total_bytes = 0usize;
                for idx in start_idx..n {
                    let item = tup.get_borrowed_item(idx)?;
                    let row = extract_adv_entry(&item)?;
                    total_bytes += row.4.len();
                    parsed.push(row);
                }
                self.ingest_parsed_advs_with_policy(
                    py,
                    &parsed,
                    total_bytes,
                    force_release,
                    &mut out,
                )?;
            }
            return mutations_to_py(py, out);
        }

        // General iterable fallback: drain before acquiring core lock
        let iter = items.iter()?;
        let mut parsed: Vec<ParsedAdvTuple> = Vec::new();
        if let Ok(len_hint) = items.len() {
            parsed.reserve(len_hint.min(MAX_ADV_BATCH_RESERVE));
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
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u64>")] now_ms: u64,
    ) -> PyResult<PyObject> {
        let muts = if payload.len() < GIL_RELEASE_ADV_BYTES {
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
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] target_addr: u16,
        command_dict: &Bound<'_, PyDict>,
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u64>")] now_ms: u64,
        force_flush: bool,
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] repeat: u8,
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] interval_ms: u16,
    ) -> PyResult<PyObject> {
        let op = dict_opt::<String>(command_dict, intern!(py, "op"))?
            .unwrap_or_else(|| "miot_set".to_string());
        let ack = dict_opt::<bool>(command_dict, intern!(py, "ack"))?.unwrap_or(true);
        let cmd = match op.as_str() {
            "miot_get" => {
                let siid = dict_opt_int::<u8>(command_dict, intern!(py, "siid"), "siid")?.unwrap_or(2);
                let piid = dict_opt_int::<u8>(command_dict, intern!(py, "piid"), "piid")?.unwrap_or(1);
                CommandKind::MiotGet { siid, piid }
            }
            "onoff" => {
                let on = dict_opt::<bool>(command_dict, intern!(py, "on"))?.unwrap_or(true);
                CommandKind::GenOnOff { on, ack }
            }
            "ctl" => {
                let lightness =
                    dict_opt_int::<u16>(command_dict, intern!(py, "lightness"), "lightness")?
                        .unwrap_or(32768);
                let temp_k = dict_opt_int::<u16>(command_dict, intern!(py, "temp_k"), "temp_k")?
                    .unwrap_or(4000);
                CommandKind::LightCtl {
                    lightness,
                    temp_k,
                    ack,
                }
            }
            "hsl" => {
                let rgb24 = dict_opt_int::<u32>(command_dict, intern!(py, "rgb24"), "rgb24")?
                    .unwrap_or(0xFFFFFF);
                let lightness =
                    dict_opt_int::<u16>(command_dict, intern!(py, "lightness"), "lightness")?
                        .unwrap_or(32768);
                CommandKind::LightHsl {
                    rgb24,
                    lightness,
                    ack,
                }
            }
            "miot_set" | "miot_prop" => {
                let siid = dict_opt_int::<u8>(command_dict, intern!(py, "siid"), "siid")?.unwrap_or(2);
                let piid = dict_opt_int::<u8>(command_dict, intern!(py, "piid"), "piid")?.unwrap_or(1);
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
            if core.coalesce.len() >= MAX_COALESCE_QUEUE {
                return Err(PyRuntimeError::new_err(format!(
                    "coalesce queue exceeded limit ({MAX_COALESCE_QUEUE})"
                )));
            }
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
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u64>")] now_ms: u64,
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u8>")] repeat: u8,
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<u16>")] interval_ms: u16,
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
        #[pyo3(from_py_with = "crate::runtime::py_int_strict::<i16>")] hysteresis_db: i16,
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
