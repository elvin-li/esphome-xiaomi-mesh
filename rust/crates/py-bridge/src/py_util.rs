//! Shared zero-copy buffer helper, GIL-release utilities, and borrowed BLE AD parser.

use pyo3::buffer::PyBuffer;
use pyo3::exceptions::PyTypeError;
use pyo3::prelude::*;
use pyo3::types::{PyAny, PyByteArray, PyBytes};
use std::borrow::Cow;
use std::ops::Deref;

pub(crate) const CRYPTO_GIL_RELEASE_THRESHOLD: usize = 4 * 1024;
pub(crate) const GIL_RELEASE_ADV_BYTES: usize = 512;

/// Zero-copy borrow for immutable `bytes` (`PyBytes`), safe snapshot for `bytearray` / buffer objects.
///
/// Always borrow via `as_slice()` inside `py.allow_threads(|| ...)` instead of moving `BytesLike`
/// into the closure, so the strong `Py<PyBytes>` reference is always dropped while the GIL is held.
pub enum BytesLike {
    Bytes(#[allow(dead_code)] Py<PyBytes>, *const u8, usize),
    Owned(Vec<u8>),
}

// SAFETY: `Py<PyBytes>` is Send + Sync and Python `bytes` storage is immutable for its lifetime.
unsafe impl Send for BytesLike {}
unsafe impl Sync for BytesLike {}

impl BytesLike {
    #[inline]
    pub(crate) fn as_slice(&self) -> &[u8] {
        match self {
            Self::Bytes(_, ptr, len) => {
                if *len == 0 {
                    &[]
                } else {
                    // SAFETY: strong ref `Py<PyBytes>` keeps the immutable `PyBytes` buffer alive.
                    unsafe { std::slice::from_raw_parts(*ptr, *len) }
                }
            }
            Self::Owned(v) => v.as_slice(),
        }
    }
}

impl Deref for BytesLike {
    type Target = [u8];

    #[inline]
    fn deref(&self) -> &[u8] {
        self.as_slice()
    }
}

impl<'py> FromPyObject<'py> for BytesLike {
    fn extract_bound(ob: &Bound<'py, PyAny>) -> PyResult<Self> {
        if let Ok(b) = ob.downcast::<PyBytes>() {
            let s = b.as_bytes();
            return Ok(Self::Bytes(b.clone().unbind(), s.as_ptr(), s.len()));
        }
        if let Ok(ba) = ob.downcast::<PyByteArray>() {
            return Ok(Self::Owned(ba.to_vec()));
        }
        if let Ok(buf) = PyBuffer::<u8>::get_bound(ob) {
            return Ok(Self::Owned(buf.to_vec(ob.py())?));
        }
        Err(PyTypeError::new_err(
            "expected bytes, bytearray, or bytes-like buffer",
        ))
    }
}

/// Extract `BytesLike` without copying immutable `PyBytes`, falling back to `Vec<u8>` for integer sequences.
pub(crate) fn extract_bytes_or_seq(ob: &Bound<'_, PyAny>) -> PyResult<BytesLike> {
    if let Ok(bl) = ob.extract::<BytesLike>() {
        return Ok(bl);
    }
    ob.extract::<Vec<u8>>().map(BytesLike::Owned)
}

macro_rules! maybe_allow_threads {
    ($py:expr, $len:expr, $body:expr) => {
        if $len >= $crate::py_util::CRYPTO_GIL_RELEASE_THRESHOLD {
            $py.allow_threads(|| $body)
        } else {
            $body
        }
    };
}

pub(crate) use maybe_allow_threads;

const RELEVANT_SVCS: &[u16] = &[
    0xFE95, 0x1828, 0x1827, 0xFCD2, 0x181C, 0x181E, 0xFDCD, 0x181A, 0xFD3D, 0x181D, 0x181B, 0xFD50,
];
const RELEVANT_LIST_UUIDS: &[u16] = &[0x1828, 0x1827];

/// Zero-copy parsed BLE AD fields borrowing payload slices from the source advertisement buffer.
#[derive(Debug, Default)]
pub(crate) struct ParsedBleAdvRef<'a> {
    pub mesh_message: Vec<&'a [u8]>,
    pub mesh_beacon: Vec<&'a [u8]>,
    pub svc_data_16: Vec<(u16, &'a [u8])>,
    pub uuids_16: Vec<u16>,
    pub mfr_data: Vec<(u16, &'a [u8])>,
    pub local_name: Cow<'a, str>,
    pub relevant: bool,
}

/// Parse raw BLE AD LTV bytes into borrowed slice references (mirrors `mesh_proto::mibeacon::parse_raw_ble_adv`).
pub(crate) fn parse_raw_ble_adv_ref<'a>(
    raw_ad: &'a [u8],
    require_relevant: bool,
) -> Option<ParsedBleAdvRef<'a>> {
    let mut out = ParsedBleAdvRef::default();
    let mut pos = 0usize;
    let n = raw_ad.len();
    while pos < n {
        let ln = raw_ad[pos] as usize;
        pos += 1;
        if ln == 0 || pos + ln > n {
            break;
        }
        let ad_type = raw_ad[pos];
        let body = &raw_ad[pos + 1..pos + ln];
        pos += ln;
        match ad_type {
            0x2A if body.len() >= 14 => {
                out.mesh_message.push(body);
                out.relevant = true;
            }
            0x2B if body.len() >= 14 => {
                let v0 = body[0];
                if (v0 == 0x00 && body.len() >= 17)
                    || (v0 == 0x01 && body.len() >= 22 && body[1] <= 0x03)
                {
                    out.mesh_beacon.push(body);
                } else {
                    out.mesh_message.push(body);
                }
                out.relevant = true;
            }
            0x08 | 0x09 if out.local_name.is_empty() && !body.is_empty() => {
                out.local_name = match std::str::from_utf8(body) {
                    Ok(s) => Cow::Borrowed(s.trim_matches(|c| c == '\0' || c == ' ')),
                    Err(_) => Cow::Owned(
                        String::from_utf8_lossy(body)
                            .trim_matches(|c| c == '\0' || c == ' ')
                            .to_owned(),
                    ),
                };
            }
            0x02 | 0x03 if body.len() >= 2 => {
                for &[b0, b1] in body.as_chunks::<2>().0 {
                    let u16v = u16::from_le_bytes([b0, b1]);
                    if RELEVANT_LIST_UUIDS.contains(&u16v) {
                        out.relevant = true;
                        if !out.uuids_16.contains(&u16v) {
                            out.uuids_16.push(u16v);
                        }
                    } else if !require_relevant && !out.uuids_16.contains(&u16v) {
                        out.uuids_16.push(u16v);
                    }
                }
            }
            0x16 if body.len() >= 2 => {
                let uuid16 = u16::from_le_bytes([body[0], body[1]]);
                if RELEVANT_SVCS.contains(&uuid16) {
                    if let Some(slot) = out.svc_data_16.iter_mut().find(|(u, _)| *u == uuid16) {
                        slot.1 = &body[2..];
                    } else {
                        out.svc_data_16.push((uuid16, &body[2..]));
                    }
                    out.relevant = true;
                }
            }
            0xFF if body.len() >= 2 => {
                let cid = u16::from_le_bytes([body[0], body[1]]);
                if cid == 0x0969 {
                    if let Some(slot) = out.mfr_data.iter_mut().find(|(c, _)| *c == cid) {
                        slot.1 = &body[2..];
                    } else {
                        out.mfr_data.push((cid, &body[2..]));
                    }
                    out.relevant = true;
                }
            }
            _ => {}
        }
    }
    if require_relevant && !out.relevant {
        return None;
    }
    Some(out)
}
