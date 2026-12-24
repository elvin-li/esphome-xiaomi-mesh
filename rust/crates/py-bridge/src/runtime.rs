//! Thin PyO3 wrapper delegating all stateful runtime logic to `mesh_proto::runtime_core::MeshRuntimeCore`.
#![allow(unused_imports)]

use crate::py_util::{BytesLike, GIL_RELEASE_ADV_BYTES};
use mesh_proto::runtime_core::{
    mac_str_to_u64, CommandKind, CoalescedEntry, MeshRuntimeCore, MutationValue, NativeMutation,
    PreparedBatchNative, DEFAULT_SEQ_BLOCK_STEP,
};
use pyo3::exceptions::{PyRuntimeError, PyTypeError, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyAny, PyBool, PyBytes, PyDict, PyInt, PyList, PyString, PyTuple};
use std::borrow::Cow;
use std::sync::{Mutex, MutexGuard, TryLockError};

type ParsedAdvTuple = (String, u64, i16, u16, Vec<u8>, u64);

pub(crate) const MAX_ADV_BATCH_RESERVE: usize = 65536;
pub(crate) const INLINE_EXACT_BATCH_LIMIT: usize = 16;
pub(crate) const MAX_COALESCE_QUEUE: usize = 1024;

#[pyclass(module = "xiaomi_mesh_native")]
pub struct MeshRuntime {
    core: Mutex<MeshRuntimeCore>,
}

pub struct BTreeMapWrapper(std::collections::BTreeMap<String, f64>);

fn batch_err_to_py(err: impl std::fmt::Display) -> PyErr {
    let msg = err.to_string();
    if msg.contains("exceeds 32 Mesh segments")
        || msg.contains("payload")
        || msg.contains("failed encoding")
        || msg.contains("65535")
        || msg.contains("too large")
    {
        PyValueError::new_err(msg)
    } else {
        PyRuntimeError::new_err(msg)
    }
}

#[inline]
pub(crate) fn extract_int_strict<'py, T: FromPyObject<'py>>(
    obj: &Bound<'py, PyAny>,
    name: &str,
) -> PyResult<T> {
    if obj.is_instance_of::<PyBool>() {
        return Err(PyTypeError::new_err(format!("{name} cannot be bool")));
    }
    obj.extract::<T>()
}

#[inline]
pub(crate) fn py_int_strict<'py, T: FromPyObject<'py>>(obj: &Bound<'py, PyAny>) -> PyResult<T> {
    extract_int_strict(obj, "integer")
}

#[inline]
pub(crate) fn py_opt_int_strict<'py, T: FromPyObject<'py>>(
    obj: &Bound<'py, PyAny>,
) -> PyResult<Option<T>> {
    if obj.is_none() {
        return Ok(None);
    }
    Ok(Some(extract_int_strict(obj, "integer")?))
}

fn dict_opt<'py, T: FromPyObject<'py>>(
    d: &Bound<'py, PyDict>,
    key: &Bound<'py, PyString>,
) -> PyResult<Option<T>> {
    match d.get_item(key)? {
        Some(v) if !v.is_none() => Ok(Some(v.extract::<T>()?)),
        _ => Ok(None),
    }
}

fn dict_opt_int<'py, T: FromPyObject<'py>>(
    d: &Bound<'py, PyDict>,
    key: &Bound<'py, PyString>,
    name: &str,
) -> PyResult<Option<T>> {
    match d.get_item(key)? {
        Some(v) if !v.is_none() => Ok(Some(extract_int_strict::<T>(&v, name)?)),
        _ => Ok(None),
    }
}

#[inline]
fn same_coalesce_slot(
    target_addr: u16,
    cmd: &CommandKind,
    existing_addr: u16,
    existing_cmd: &CommandKind,
) -> bool {
    if target_addr != existing_addr {
        return false;
    }
    match (cmd, existing_cmd) {
        (CommandKind::MiotGet { siid: s1, piid: p1 }, CommandKind::MiotGet { siid: s2, piid: p2 }) => {
            s1 == s2 && p1 == p2
        }
        (
            CommandKind::MiotProp {
                siid: s1, piid: p1, ..
            },
            CommandKind::MiotProp {
                siid: s2, piid: p2, ..
            },
        ) => s1 == s2 && p1 == p2,
        (CommandKind::GenOnOff { .. }, CommandKind::GenOnOff { .. }) => true,
        (CommandKind::LightCtl { .. }, CommandKind::LightCtl { .. }) => true,
        (CommandKind::LightHsl { .. }, CommandKind::LightHsl { .. }) => true,
        _ => false,
    }
}

fn format_slot_key(target_addr: u16, cmd: &CommandKind) -> String {
    match cmd {
        CommandKind::MiotGet { siid, piid } => format!("{target_addr}:get:{siid}:{piid}"),
        CommandKind::MiotProp { siid, piid, .. } => format!("{target_addr}:set:{siid}:{piid}"),
        CommandKind::GenOnOff { .. } => format!("{target_addr}:onoff"),
        CommandKind::LightCtl { .. } => format!("{target_addr}:ctl"),
        CommandKind::LightHsl { .. } => format!("{target_addr}:hsl"),
    }
}

fn batch_to_py(
    py: Python<'_>,
    batch: PreparedBatchNative,
    with_pending_flag: bool,
) -> PyResult<PyObject> {
    let d = PyDict::new_bound(py);
    if with_pending_flag {
        d.set_item(intern!(py, "coalesced_pending"), false)?;
    }
    d.set_item(intern!(py, "target_addr"), batch.target_addr)?;
    d.set_item(intern!(py, "seq_start"), batch.seq_start)?;
    d.set_item(intern!(py, "need_persist_seq"), batch.need_persist_seq)?;
    d.set_item(intern!(py, "pdus"), batch.pdus)?;
    d.set_item(intern!(py, "route_kind"), batch.route_kind)?;
    d.set_item(intern!(py, "route_proxies"), batch.route_proxies)?;
    d.set_item(intern!(py, "interval_ms"), batch.interval_ms)?;
    d.set_item(intern!(py, "repeat"), batch.repeat)?;
    Ok(d.into())
}

fn mutation_val_to_py(py: Python<'_>, val: MutationValue) -> PyResult<PyObject> {
    Ok(match val {
        MutationValue::Bool(b) => b.into_py(py),
        MutationValue::UInt(u) => u.into_py(py),
        MutationValue::Int(i) => i.into_py(py),
        MutationValue::Float(f) => f.into_py(py),
        MutationValue::Str(s) => s.as_ref().into_py(py),
        MutationValue::Bytes(bs) => hex::encode(&bs).into_py(py),
        MutationValue::SigLight {
            lightness,
            temp_k,
            hue,
            sat,
            rgb24,
            level,
            on,
            extra,
        } => {
            let d = PyDict::new_bound(py);
            if let Some(v) = lightness {
                d.set_item(intern!(py, "lightness"), v)?;
            }
            if let Some(v) = temp_k {
                d.set_item(intern!(py, "temp_k"), v)?;
            }
            if let Some(v) = hue {
                d.set_item(intern!(py, "hue"), v)?;
            }
            if let Some(v) = sat {
                d.set_item(intern!(py, "sat"), v)?;
            }
            if let Some(v) = rgb24 {
                d.set_item(intern!(py, "rgb24"), v)?;
            }
            if let Some(v) = level {
                d.set_item(intern!(py, "level"), v)?;
            }
            if let Some(v) = on {
                d.set_item(intern!(py, "on"), v)?;
            }
            if let Some(ex) = extra {
                d.set_item(intern!(py, "src"), ex.src)?;
                d.set_item(intern!(py, "dst"), ex.dst)?;
                if let Some(v) = ex.present_onoff {
                    d.set_item(intern!(py, "present_onoff"), v)?;
                }
                if let Some(v) = ex.target_onoff {
                    d.set_item(intern!(py, "target_onoff"), v)?;
                }
                if let Some(v) = ex.present_lightness {
                    d.set_item(intern!(py, "present_lightness"), v)?;
                }
                if let Some(v) = ex.target_lightness {
                    d.set_item(intern!(py, "target_lightness"), v)?;
                }
                if let Some(v) = ex.present_temperature {
                    d.set_item(intern!(py, "present_temperature"), v)?;
                }
                if let Some(v) = ex.target_temperature {
                    d.set_item(intern!(py, "target_temperature"), v)?;
                }
                if let Some(v) = ex.present_level {
                    d.set_item(intern!(py, "present_level"), v)?;
                }
                if let Some(v) = ex.target_level {
                    d.set_item(intern!(py, "target_level"), v)?;
                }
                if let Some(v) = ex.delta_uv {
                    d.set_item(intern!(py, "delta_uv"), v)?;
                }
                if let Some(v) = ex.target_delta_uv {
                    d.set_item(intern!(py, "target_delta_uv"), v)?;
                }
                if let Some(v) = ex.remaining_time {
                    d.set_item(intern!(py, "remaining_time"), v)?;
                }
            }
            d.into()
        }
        MutationValue::AccessMessage(msg) => crate::decoded_access_message_to_py(py, *msg)?,
    })
}

fn mutations_to_py(py: Python<'_>, muts: Vec<NativeMutation>) -> PyResult<PyObject> {
    if muts.is_empty() {
        return Ok(PyTuple::empty_bound(py).into());
    }
    let k_source = intern!(py, "source");
    let k_did = intern!(py, "did");
    let k_mac = intern!(py, "mac");
    let k_kind = intern!(py, "kind");
    let k_siid = intern!(py, "siid");
    let k_piid = intern!(py, "piid");
    let k_eiid = intern!(py, "eiid");
    let k_key = intern!(py, "key");
    let k_value = intern!(py, "value");
    let k_component = intern!(py, "component");
    let k_rssi = intern!(py, "rssi");
    let k_proxy_id = intern!(py, "proxy_id");
    let k_nearest_proxy = intern!(py, "nearest_proxy");

    let mut last_did: Option<(std::sync::Arc<str>, Py<PyString>)> = None;
    let mut last_mac: Option<(std::sync::Arc<str>, Py<PyString>)> = None;
    let mut last_proxy: Option<(std::sync::Arc<str>, Py<PyString>)> = None;
    let mut last_nearest: Option<(std::sync::Arc<str>, Py<PyString>)> = None;
    let mut last_key: Option<(Cow<'static, str>, Py<PyString>)> = None;
    let mut last_source: Option<(*const u8, Py<PyString>)> = None;
    let mut last_component: Option<(*const u8, Py<PyString>)> = None;
    let mut last_kind: Option<(Cow<'static, str>, Py<PyString>)> = None;

    let out = PyList::empty_bound(py);
    for m in muts {
        let d = PyDict::new_bound(py);

        let src_ptr = m.source.as_ptr();
        let py_src = match &last_source {
            Some((p, s)) if *p == src_ptr => s.bind(py).clone(),
            _ => {
                let s = PyString::new_bound(py, m.source);
                last_source = Some((src_ptr, s.clone().unbind()));
                s
            }
        };
        d.set_item(k_source, py_src)?;

        let py_did = match &last_did {
            Some((prev, s)) if std::sync::Arc::ptr_eq(prev, &m.did) => s.bind(py).clone(),
            _ => {
                let s = PyString::new_bound(py, m.did.as_ref());
                last_did = Some((std::sync::Arc::clone(&m.did), s.clone().unbind()));
                s
            }
        };
        d.set_item(k_did, py_did)?;

        let py_mac = match &last_mac {
            Some((prev, s)) if std::sync::Arc::ptr_eq(prev, &m.mac) => s.bind(py).clone(),
            _ => {
                let s = PyString::new_bound(py, m.mac.as_ref());
                last_mac = Some((std::sync::Arc::clone(&m.mac), s.clone().unbind()));
                s
            }
        };
        d.set_item(k_mac, py_mac)?;

        let is_raw_ack = matches!(m.kind.as_ref(), "mesh_seg_ack" | "mesh_ind_ack");
        let py_kind = match &last_kind {
            Some((prev, s)) if prev.as_ref() == m.kind.as_ref() => s.bind(py).clone(),
            _ => {
                let s = PyString::new_bound(py, m.kind.as_ref());
                last_kind = Some((m.kind, s.clone().unbind()));
                s
            }
        };
        d.set_item(k_kind, py_kind)?;

        d.set_item(k_siid, m.siid)?;
        d.set_item(k_piid, m.piid)?;
        d.set_item(k_eiid, m.eiid)?;

        let py_key = match &last_key {
            Some((prev, s)) if prev.as_ref() == m.key.as_ref() => s.bind(py).clone(),
            _ => {
                let s = PyString::new_bound(py, m.key.as_ref());
                last_key = Some((m.key, s.clone().unbind()));
                s
            }
        };
        d.set_item(k_key, py_key)?;

        let py_val = match (is_raw_ack, m.value) {
            (true, MutationValue::Bytes(bs)) => PyBytes::new_bound(py, &bs).into(),
            (_, val) => mutation_val_to_py(py, val)?,
        };
        d.set_item(k_value, py_val)?;

        let comp_ptr = m.component.as_ptr();
        let py_comp = match &last_component {
            Some((p, s)) if *p == comp_ptr => s.bind(py).clone(),
            _ => {
                let s = PyString::new_bound(py, m.component);
                last_component = Some((comp_ptr, s.clone().unbind()));
                s
            }
        };
        d.set_item(k_component, py_comp)?;

        d.set_item(k_rssi, m.rssi)?;

        let py_proxy = match &last_proxy {
            Some((prev, s)) if std::sync::Arc::ptr_eq(prev, &m.proxy_id) => s.bind(py).clone(),
            _ => {
                let s = PyString::new_bound(py, m.proxy_id.as_ref());
                last_proxy = Some((std::sync::Arc::clone(&m.proxy_id), s.clone().unbind()));
                s
            }
        };
        d.set_item(k_proxy_id, py_proxy)?;

        match m.nearest_proxy {
            Some(ref np) => {
                let py_np = match &last_nearest {
                    Some((prev, s)) if std::sync::Arc::ptr_eq(prev, np) => s.bind(py).clone(),
                    _ => {
                        let s = PyString::new_bound(py, np.as_ref());
                        last_nearest = Some((std::sync::Arc::clone(np), s.clone().unbind()));
                        s
                    }
                };
                d.set_item(k_nearest_proxy, py_np)?;
            }
            None => d.set_item(k_nearest_proxy, py.None())?,
        }
        out.append(d)?;
    }
    Ok(out.into())
}

#[inline]
fn try_ingest_exact_tuple(
    core: &mut MeshRuntimeCore,
    entry: &Bound<'_, PyAny>,
    remaining_byte_budget: usize,
    out: &mut Vec<NativeMutation>,
) -> PyResult<Option<usize>> {
    let Ok(tuple) = entry.downcast_exact::<PyTuple>() else {
        return Ok(None);
    };
    if tuple.len() != 6 {
        return Err(PyValueError::new_err(
            "expected 6-tuple (proxy_id, mac, rssi, svc_uuid, payload, now_ms)",
        ));
    }
    let p_item = tuple.get_borrowed_item(0)?;
    let Ok(p_str) = p_item.downcast_exact::<PyString>() else {
        return Ok(None);
    };
    let p_id = p_str.to_str()?;

    let mac_item = tuple.get_borrowed_item(1)?;
    let mac_u64 = if let Ok(s) = mac_item.downcast_exact::<PyString>() {
        mac_str_to_u64(s.to_str()?)
    } else if let Ok(i) = mac_item.downcast_exact::<PyInt>() {
        i.extract::<u64>()?
    } else {
        return Ok(None);
    };

    let rssi_item = tuple.get_borrowed_item(2)?;
    let Ok(rssi_int) = rssi_item.downcast_exact::<PyInt>() else {
        return Ok(None);
    };
    let rssi = rssi_int.extract::<i16>()?;

    let uuid_item = tuple.get_borrowed_item(3)?;
    let Ok(uuid_int) = uuid_item.downcast_exact::<PyInt>() else {
        return Ok(None);
    };
    let svc_uuid = uuid_int.extract::<u16>()?;

    let raw_item = tuple.get_borrowed_item(4)?;
    let Ok(raw_bytes) = raw_item.downcast_exact::<PyBytes>() else {
        return Ok(None);
    };
    let payload = raw_bytes.as_bytes();
    if payload.len() >= remaining_byte_budget {
        return Ok(None);
    }

    let now_item = tuple.get_borrowed_item(5)?;
    let Ok(now_int) = now_item.downcast_exact::<PyInt>() else {
        return Ok(None);
    };
    let now_ms = now_int.extract::<u64>()?;

    core.ingest_ble_adv_into(p_id, mac_u64, rssi, svc_uuid, payload, now_ms, out);
    Ok(Some(payload.len()))
}

fn extract_adv_entry(entry: &Bound<'_, PyAny>) -> PyResult<ParsedAdvTuple> {
    let (p_id, mac_any, rssi_any, uuid_any, payload_any, now_any): (
        String,
        Bound<'_, PyAny>,
        Bound<'_, PyAny>,
        Bound<'_, PyAny>,
        Bound<'_, PyAny>,
        Bound<'_, PyAny>,
    ) = entry.extract()?;
    if mac_any.is_instance_of::<PyBool>()
        || rssi_any.is_instance_of::<PyBool>()
        || uuid_any.is_instance_of::<PyBool>()
        || now_any.is_instance_of::<PyBool>()
    {
        return Err(PyTypeError::new_err(
            "BLE advertisement numeric fields cannot be bool",
        ));
    }
    let mac_u64 = if let Ok(s) = mac_any.downcast::<PyString>() {
        mac_str_to_u64(s.to_str()?)
    } else {
        mac_any.extract::<u64>()?
    };
    let rssi = rssi_any.extract::<i16>()?;
    let svc_uuid = uuid_any.extract::<u16>()?;
    let now_ms = now_any.extract::<u64>()?;
    let payload = if let Ok(slice) = payload_any.extract::<&[u8]>() {
        slice.to_vec()
    } else {
        payload_any.extract::<Vec<u8>>()?
    };
    Ok((p_id, mac_u64, rssi, svc_uuid, payload, now_ms))
}

impl MeshRuntime {
    #[inline]
    fn lock_core(&self) -> PyResult<MutexGuard<'_, MeshRuntimeCore>> {
        self.core
            .lock()
            .map_err(|_| PyRuntimeError::new_err("MeshRuntime mutex poisoned"))
    }

    fn ingest_parsed_advs(
        &self,
        py: Python<'_>,
        parsed: &[ParsedAdvTuple],
        total_bytes: usize,
        out: &mut Vec<NativeMutation>,
    ) -> PyResult<()> {
        self.ingest_parsed_advs_with_policy(py, parsed, total_bytes, false, out)
    }

    fn ingest_parsed_advs_with_policy(
        &self,
        py: Python<'_>,
        parsed: &[ParsedAdvTuple],
        total_bytes: usize,
        force_release: bool,
        out: &mut Vec<NativeMutation>,
    ) -> PyResult<()> {
        if parsed.is_empty() {
            return Ok(());
        }
        if !force_release && total_bytes < GIL_RELEASE_ADV_BYTES {
            let mut core = self.lock_core()?;
            for (p_id, mac_u64, rssi, svc_uuid, payload, now_ms) in parsed {
                core.ingest_ble_adv_into(p_id, *mac_u64, *rssi, *svc_uuid, payload, *now_ms, out);
            }
        } else {
            py.allow_threads(|| -> PyResult<()> {
                let mut core = self.lock_core()?;
                for (p_id, mac_u64, rssi, svc_uuid, payload, now_ms) in parsed {
                    core.ingest_ble_adv_into(
                        p_id, *mac_u64, *rssi, *svc_uuid, payload, *now_ms, out,
                    );
                }
                Ok(())
            })?;
        }
        Ok(())
    }

    #[allow(clippy::too_many_arguments)]
    fn ingest_ble_adv_with_status_inner(
        &self,
        py: Python<'_>,
        proxy_id: &str,
        mac: &str,
        rssi: i16,
        service_uuid: u16,
        raw_payload: &BytesLike,
        now_ms: u64,
    ) -> PyResult<(u8, Vec<NativeMutation>)> {
        let mac_u64 = mac_str_to_u64(mac);
        let payload_slice = raw_payload.as_slice();
        if payload_slice.len() < GIL_RELEASE_ADV_BYTES {
            let mut core = self.lock_core()?;
            let muts = core.ingest_ble_adv_inner(
                proxy_id,
                mac_u64,
                rssi,
                service_uuid,
                payload_slice,
                now_ms,
            );
            Ok((core.last_ingest_status(), muts))
        } else {
            py.allow_threads(|| -> PyResult<_> {
                let mut core = self.lock_core()?;
                let muts = core.ingest_ble_adv_inner(
                    proxy_id,
                    mac_u64,
                    rssi,
                    service_uuid,
                    payload_slice,
                    now_ms,
                );
                Ok((core.last_ingest_status(), muts))
            })
        }
    }
}

mod part_1;
#[allow(unused_imports)]
use self::part_1::*;
