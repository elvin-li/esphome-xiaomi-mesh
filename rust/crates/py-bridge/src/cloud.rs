//! GIL-released PyO3 bindings for `xiaomi-cloud-auth`.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::collections::BTreeMap;
use xiaomi_cloud_auth::{
    api_post_rc4, cloud_decrypt_b64, cloud_rc4_crypt, cloud_sign_nonce, cloud_signature,
    encrypt_params_map, finish_sts, make_nonce, origin_tuple, poll_lp_once, start_qr_login,
    strip_json_prefix, validate_cloud_url, RegionEndpoints,
};

#[pyfunction]
pub fn cloud_make_nonce() -> String {
    make_nonce()
}

#[pyfunction]
#[pyo3(name = "cloud_sign_nonce")]
pub fn py_cloud_sign_nonce(ssecurity: &str, nonce: &str) -> PyResult<String> {
    cloud_sign_nonce(ssecurity, nonce).map_err(|e| PyValueError::new_err(e.to_string()))
}

#[pyfunction]
#[pyo3(name = "cloud_signature")]
pub fn py_cloud_signature(
    method: &str,
    path: &str,
    signed_nonce: &str,
    params: Vec<(String, String)>,
) -> String {
    cloud_signature(method, path, signed_nonce, &params)
}

/// Upper bound on cloud RC4/base64 payloads (matches `xiaomi-cloud-auth` HTTP response cap).
const MAX_CLOUD_CRYPTO_BYTES: usize = 2 * 1024 * 1024;
/// Release the Python GIL once cloud crypto payload work reaches this threshold.
const CLOUD_GIL_RELEASE_THRESHOLD: usize = 4 * 1024;

fn decrypt_response_json_inner(signed_nonce: &str, raw_b64: &[u8]) -> PyResult<String> {
    let trimmed = std::str::from_utf8(raw_b64)
        .map_err(|e| PyValueError::new_err(e.to_string()))?
        .trim();
    if trimmed.starts_with('{') || trimmed.starts_with('[') {
        return Ok(trimmed.to_string());
    }
    if let Some(stripped) = trimmed.strip_prefix("&&&START&&&") {
        return Ok(stripped.to_string());
    }
    let plain = cloud_decrypt_b64(signed_nonce, trimmed.as_bytes())
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    let plain_str = std::str::from_utf8(&plain)
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(strip_json_prefix(plain_str).to_string())
}

#[pyfunction]
#[pyo3(name = "cloud_rc4_crypt")]
pub fn py_cloud_rc4_crypt<'py>(
    py: Python<'py>,
    signed_nonce: &str,
    data: &[u8],
) -> PyResult<Bound<'py, pyo3::types::PyBytes>> {
    if data.len() > MAX_CLOUD_CRYPTO_BYTES {
        return Err(PyValueError::new_err(format!(
            "cloud RC4 payload exceeds {MAX_CLOUD_CRYPTO_BYTES} bytes"
        )));
    }
    let out = if data.len() >= CLOUD_GIL_RELEASE_THRESHOLD {
        let sn = signed_nonce.to_string();
        let buf = data.to_vec();
        py.allow_threads(move || cloud_rc4_crypt(&sn, &buf))
    } else {
        cloud_rc4_crypt(signed_nonce, data)
    }
    .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(pyo3::types::PyBytes::new_bound(py, &out))
}

#[pyfunction]
#[pyo3(name = "cloud_encrypt_params")]
pub fn py_cloud_encrypt_params(
    py: Python<'_>,
    method: &str,
    path: &str,
    ssecurity: &str,
    nonce: &str,
    params: Vec<(String, String)>,
) -> PyResult<(BTreeMap<String, String>, String)> {
    let total_bytes = params.iter().fold(0usize, |acc, (k, v)| {
        acc.saturating_add(k.len()).saturating_add(v.len())
    });
    if total_bytes > MAX_CLOUD_CRYPTO_BYTES {
        return Err(PyValueError::new_err(format!(
            "cloud params payload exceeds {MAX_CLOUD_CRYPTO_BYTES} bytes"
        )));
    }
    if total_bytes >= CLOUD_GIL_RELEASE_THRESHOLD {
        let m = method.to_string();
        let p = path.to_string();
        let ssec = ssecurity.to_string();
        let n = nonce.to_string();
        py.allow_threads(move || encrypt_params_map(&m, &p, &ssec, &n, params))
            .map_err(|e| PyValueError::new_err(e.to_string()))
    } else {
        encrypt_params_map(method, path, ssecurity, nonce, params)
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }
}

#[pyfunction]
#[pyo3(name = "cloud_decrypt_response_json")]
pub fn py_cloud_decrypt_response_json(
    py: Python<'_>,
    signed_nonce: &str,
    raw_b64: &[u8],
) -> PyResult<String> {
    if raw_b64.len() > MAX_CLOUD_CRYPTO_BYTES {
        return Err(PyValueError::new_err(format!(
            "cloud response payload exceeds {MAX_CLOUD_CRYPTO_BYTES} bytes"
        )));
    }
    if raw_b64.len() >= CLOUD_GIL_RELEASE_THRESHOLD {
        let sn = signed_nonce.to_string();
        let buf = raw_b64.to_vec();
        py.allow_threads(move || decrypt_response_json_inner(&sn, &buf))
    } else {
        decrypt_response_json_inner(signed_nonce, raw_b64)
    }
}

#[pyfunction]
#[pyo3(name = "cloud_validate_url", signature = (raw_url, allowed_origins=None))]
pub fn py_cloud_validate_url(
    raw_url: &str,
    allowed_origins: Option<Vec<(String, String, u16)>>,
) -> PyResult<String> {
    validate_cloud_url(raw_url, &allowed_origins.unwrap_or_default())
        .map_err(|e| PyValueError::new_err(e.to_string()))
}

#[pyfunction]
#[pyo3(name = "cloud_start_qr_login", signature = (region="cn", account_base=None, api_base=None))]
pub fn py_cloud_start_qr_login(
    py: Python<'_>,
    region: &str,
    account_base: Option<&str>,
    api_base: Option<&str>,
) -> PyResult<PyObject> {
    let reg = region.to_string();
    let ab = account_base.map(ToString::to_string);
    let api = api_base.map(ToString::to_string);
    let res = py
        .allow_threads(move || start_qr_login(&reg, ab.as_deref(), api.as_deref()))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    let d = PyDict::new_bound(py);
    d.set_item("region", res.region)?;
    d.set_item("account_base", res.endpoints.account_base)?;
    d.set_item("api_base", res.endpoints.api_base)?;
    d.set_item("user_agent", res.user_agent)?;
    d.set_item("qr_image_url", res.qr_image_url)?;
    d.set_item("qr_data_uri", res.qr_data_uri)?;
    d.set_item("login_url", res.login_url)?;
    d.set_item("lp", res.lp)?;
    Ok(d.into())
}

#[pyfunction]
#[pyo3(name = "cloud_poll_lp_once", signature = (lp_url, user_agent, timeout_secs=10.0, allowed_origins=None))]
pub fn py_cloud_poll_lp_once(
    py: Python<'_>,
    lp_url: &str,
    user_agent: &str,
    timeout_secs: f64,
    allowed_origins: Option<Vec<(String, String, u16)>>,
) -> PyResult<PyObject> {
    let u = lp_url.to_string();
    let ua = user_agent.to_string();
    let ao = allowed_origins.unwrap_or_default();
    let res = py.allow_threads(move || poll_lp_once(&u, &ua, &ao, timeout_secs));
    let d = PyDict::new_bound(py);
    d.set_item("state", res.state)?;
    d.set_item("location", res.location)?;
    d.set_item("ssecurity", res.ssecurity)?;
    d.set_item("user_id", res.user_id)?;
    d.set_item("c_user_id", res.c_user_id)?;
    d.set_item("notification_url", res.notification_url)?;
    d.set_item("error", res.error)?;
    Ok(d.into())
}

#[pyfunction]
#[pyo3(name = "cloud_finish_sts", signature = (location, user_agent, allowed_origins=None, preferred_hosts=None))]
pub fn py_cloud_finish_sts(
    py: Python<'_>,
    location: &str,
    user_agent: &str,
    allowed_origins: Option<Vec<(String, String, u16)>>,
    preferred_hosts: Option<Vec<String>>,
) -> PyResult<PyObject> {
    let loc = location.to_string();
    let ua = user_agent.to_string();
    let ao = allowed_origins.unwrap_or_default();
    let ph = preferred_hosts.unwrap_or_else(|| vec!["api.io.mi.com".to_string()]);
    let res = py
        .allow_threads(move || finish_sts(&loc, &ua, &ao, &ph))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    let d = PyDict::new_bound(py);
    d.set_item("service_token", res.service_token)?;
    d.set_item("cookies", res.cookies)?;
    Ok(d.into())
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[pyo3(name = "cloud_api_post_rc4", signature = (region, account_base, api_base, user_agent, user_id, c_user_id, ssecurity, service_token, path, payload_json, timeout_secs=12.0))]
pub fn py_cloud_api_post_rc4(
    py: Python<'_>,
    region: &str,
    account_base: Option<&str>,
    api_base: Option<&str>,
    user_agent: &str,
    user_id: &str,
    c_user_id: &str,
    ssecurity: &str,
    service_token: &str,
    path: &str,
    payload_json: &str,
    timeout_secs: f64,
) -> PyResult<String> {
    let ep = RegionEndpoints::for_region(region, account_base, api_base)
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    let ua = user_agent.to_string();
    let uid = user_id.to_string();
    let cuid = c_user_id.to_string();
    let ssec = ssecurity.to_string();
    let st = service_token.to_string();
    let p = path.to_string();
    let body = payload_json.to_string();
    let val = py
        .allow_threads(move || api_post_rc4(&ep, &ua, &uid, &cuid, &ssec, &st, &p, &body, timeout_secs))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(val.to_string())
}

#[pyfunction]
pub fn cloud_origin_tuple(raw_url: &str) -> Option<(String, String, u16)> {
    origin_tuple(raw_url)
}
