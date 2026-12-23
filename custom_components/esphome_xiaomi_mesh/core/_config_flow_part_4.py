from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('..config_flow', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

def _password_field() -> Any:
    return selector.TextSelector(
        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
    )
def _multiline_field() -> Any:
    return selector.TextSelector(selector.TextSelectorConfig(multiline=True))
def _select_field(
    options: Sequence[str] | Mapping[str, str],
    *,
    translation_key: str | None = None,
) -> Any:
    if isinstance(options, Mapping):
        opts: Any = [selector.SelectOptionDict(value=str(k), label=str(v)) for k, v in options.items()]
        cfg = selector.SelectSelectorConfig(
            options=opts,
            mode=selector.SelectSelectorMode.DROPDOWN,
        )
    else:
        cfg_kwargs: dict[str, Any] = {
            "options": list(options),
            "mode": selector.SelectSelectorMode.DROPDOWN,
        }
        if translation_key:
            cfg_kwargs["translation_key"] = translation_key
        cfg = selector.SelectSelectorConfig(**cfg_kwargs)
    return selector.SelectSelector(cfg)
async def _run_blocking(hass: HomeAssistant, fn: Any, *args: Any, **kwargs: Any) -> Any:
    return await hass.async_add_executor_job(partial(fn, *args, **kwargs))
def _prune_and_drop_qr_session(flow_id: str = "") -> None:
    """Trigger TTL cleanup of expired QR sessions and immediately cancel a replaced flow."""
    _QR_MANAGER.get_session("")
    if flow_id:
        _QR_MANAGER.cancel_session(flow_id)
async def _try_start_qr_session(
    hass: HomeAssistant,
    region: str,
    *,
    replace_flow_id: str = "",
    known_bindkeys: Mapping[str, str] | None = None,
) -> tuple[MiCloudQrSession | None, str]:
    _prune_and_drop_qr_session(replace_flow_id)
    try:
        return (
            await _run_blocking(
                hass,
                _QR_MANAGER.start_session,
                region,
                known_bindkeys=known_bindkeys,
            ),
            "",
        )
    except Exception as exc:
        _LOGGER.warning("Failed to start Mi Cloud QR session (%s): %s", region, exc)
        return None, str(exc)
async def _discover_mdns_cached(hass: HomeAssistant) -> list[Any]:
    global _MDNS_CACHE
    now = time.monotonic()
    cached_at, cached_items = _MDNS_CACHE
    if cached_at > 0.0 and (now - cached_at) < _MDNS_CACHE_TTL_S:
        return list(cached_items)
    try:
        found = list(await hass.async_add_executor_job(discover_esphome_mdns, _MDNS_QUICK_TIMEOUT_S))
    except Exception:
        found = []
    _MDNS_CACHE = (now, found)
    return list(found)
def _apply_proxy_form_input(
    proxies: list[dict[str, Any]],
    user_input: dict[str, Any],
    *,
    default_auto_discover: bool = True,
    hass: HomeAssistant | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Apply remove/add proxy and auto_discover inputs shared by reconfigure & manage_proxies."""
    auto_discover = bool(user_input.get(CONF_AUTO_DISCOVER, default_auto_discover))
    updated = [dict(p) for p in proxies]
    rm_key = str(user_input.get("remove_proxy") or "").strip()
    if rm_key:
        updated = [
            p
            for p in updated
            if f"{str(p.get('host') or '').lower()}:{int(p.get('port') or 6053)}" != rm_key
        ]
    proxy_raw = str(user_input.get("esphome_proxy") or "").strip()
    noise_psk = str(user_input.get("noise_psk") or "").strip()
    proxy_room = str(user_input.get("proxy_room") or "").strip()[:64]
    if proxy_raw:
        host, port = _parse_proxy_host_port(proxy_raw)
        if not noise_psk and hass is not None:
            noise_psk = _resolve_ha_esphome_noise_psk(hass, host, host)
        rec_p: dict[str, Any] = {
            "host": host,
            "port": port,
            "noise_psk": noise_psk,
            "name": host,
            "enabled": True,
        }
        if proxy_room:
            rec_p["room"] = proxy_room
        updated = _merge_proxy_lists(updated, [rec_p])
    return updated, auto_discover
def _parse_command_options(cur: Mapping[str, Any], user_input: Mapping[str, Any]) -> tuple[bool, int]:
    """Parse post-command ACK verification flag and clamped retry count (0..3)."""
    cmd_verify = bool(user_input.get(CONF_COMMAND_VERIFY, cur.get(CONF_COMMAND_VERIFY, True)))
    raw_retries = user_input.get(CONF_COMMAND_RETRIES, cur.get(CONF_COMMAND_RETRIES, 2))
    try:
        cmd_retries = int(raw_retries)
    except (ValueError, TypeError):
        cmd_retries = 2
    return cmd_verify, max(0, min(3, cmd_retries))
def _apply_gateway_form_input(
    gateways: list[dict[str, Any]],
    user_input: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Apply optional LAN Xiaomi Mesh gateway removal/add inputs cleanly."""
    updated = normalize_gateway_list(gateways)
    rm_gw = str(user_input.get("remove_gateway") or "").strip()
    if rm_gw:
        updated = [
            g
            for g in updated
            if str(g.get("ip") or "").strip() != rm_gw and str(g.get("did") or "").strip() != rm_gw
        ]
    gw_ip = str(user_input.get("gateway_ip") or "").strip()
    gw_tok = str(user_input.get("gateway_token") or "").strip().lower()
    if gw_ip or gw_tok:
        if not is_valid_gateway_ip(gw_ip):
            raise ValueError("invalid gateway ip")
        existing = next((g for g in updated if g.get("ip") == gw_ip), None)
        if not gw_tok and existing is not None:
            gw_tok = str(existing.get("token") or "")
        if not is_valid_miio_token(gw_tok):
            raise ValueError("invalid gateway token")
        updated = merge_gateway_lists(
            updated,
            [
                {
                    "did": str(existing.get("did") or "") if existing else "",
                    "name": str(existing.get("name") or gw_ip) if existing else gw_ip,
                    "model": str(existing.get("model") or "") if existing else "",
                    "ip": gw_ip,
                    "token": gw_tok,
                    "enabled": True,
                }
            ],
        )
    return updated
async def _build_proxy_form(
    hass: HomeAssistant,
    cur: dict[str, Any],
    proxies: list[dict[str, Any]],
) -> tuple[vol.Schema, dict[str, str]]:
    """Build proxy management form schema and description placeholders."""
    mdns_found = await _discover_mdns_cached(hass)
    cur_text = (
        ", ".join(
            f"{p['host']}:{int(p.get('port') or 6053)}" + (f" [{p['room']}]" if p.get("room") else "")
            for p in proxies
        )
        if proxies
        else _NONE_DISPLAY
    )
    mdns_text = (
        ", ".join(f"{d.name} ({d.host}:{d.port})" for d in mdns_found[:8])
        if mdns_found
        else _NONE_DISPLAY
    )
    suggested_proxy = f"{mdns_found[0].host}:{mdns_found[0].port}" if (not proxies and mdns_found) else ""
    _, default_retries = _parse_command_options(cur, {})
    gateways = normalize_gateway_list(cur.get(CONF_MESH_GATEWAYS, []))
    fields: dict[Any, Any] = {
        vol.Optional(CONF_AUTO_DISCOVER, default=bool(cur.get(CONF_AUTO_DISCOVER, True))): bool,
        vol.Optional(CONF_AUTO_DISCOVER_BLE, default=bool(cur.get(CONF_AUTO_DISCOVER_BLE, False))): bool,
        vol.Optional(CONF_AUTO_ASSIGN_ROOM, default=bool(cur.get(CONF_AUTO_ASSIGN_ROOM, True))): bool,
        vol.Optional(CONF_AUTO_SELF_HEAL, default=bool(cur.get(CONF_AUTO_SELF_HEAL, True))): bool,
        vol.Optional(CONF_COMMAND_VERIFY, default=bool(cur.get(CONF_COMMAND_VERIFY, True))): bool,
        vol.Optional(CONF_COMMAND_RETRIES, default=default_retries): int,
        vol.Optional("esphome_proxy", default=suggested_proxy): str,
        vol.Optional("proxy_room", default=""): str,
        vol.Optional("noise_psk", default=""): _password_field(),
        vol.Optional("gateway_ip", default=""): str,
        vol.Optional("gateway_token", default=""): _password_field(),
    }
    if proxies:
        rm_choices: dict[str, str] = {"": _NONE_DISPLAY}
        for p in proxies:
            k = f"{str(p['host']).lower()}:{int(p.get('port') or 6053)}"
            rm_choices[k] = f"{p.get('name') or p['host']} ({k})"
        fields[vol.Optional("remove_proxy", default="")] = _select_field(rm_choices)
    if gateways:
        gw_rm_choices: dict[str, str] = {"": _NONE_DISPLAY}
        for gw in gateways:
            gw_ip = str(gw["ip"])
            gw_label = f"{gw.get('name') or gw_ip} ({gw_ip})"
            gw_rm_choices[gw_ip] = gw_label
        fields[vol.Optional("remove_gateway", default="")] = _select_field(gw_rm_choices)
    return vol.Schema(fields), {"configured_proxies": cur_text, "mdns_proxies": mdns_text}
def _qr_description_placeholders(
    sess: MiCloudQrSession | None,
    *,
    region: str,
    detail: str = "",
) -> dict[str, str]:
    parts: list[str] = []
    if sess is not None:
        # Prefer HTTPS QR URL because Home Assistant's Markdown sanitizer strips `data:` image URIs
        img_src = sess.qr_image_url or sess.qr_data_uri
        if img_src:
            parts.append(f"![Xiaomi Account QR]({img_src})")
        links: list[str] = []
        if sess.login_url:
            links.append(f"**[Open Confirmation Link]({sess.login_url})**")
        if sess.qr_image_url:
            links.append(f"[QR Image]({sess.qr_image_url})")
        if links:
            parts.append(" · ".join(links))
    if detail:
        parts.append(f"> {detail}")
    return {"qr_markdown": "\n\n".join(parts), "region": sess.region if sess is not None else region}
def _build_qr_summary_placeholders(
    parsed: Mapping[str, Any],
    summary: Mapping[str, Any],
    warn_msg: str = "",
) -> dict[str, str]:
    mesh_count = len(parsed.get("devices") or ())
    mibeacon_count = len(parsed.get("mibeacon") or ())
    skipped_raw = summary.get("skipped_non_ble_devices", summary.get("skipped_wifi_devices", 0))
    try:
        skipped_count = max(0, int(skipped_raw or 0))
    except (TypeError, ValueError):
        skipped_count = 0
    network_id = str(summary.get("network_id") or "").strip()
    if not network_id and parsed.get("net_key"):
        try:
            network_id = k3(bytes.fromhex(str(parsed["net_key"]))).hex()
        except ValueError:
            network_id = ""
    return {
        "mesh_count": str(mesh_count),
        "mibeacon_count": str(mibeacon_count),
        "skipped_count": str(skipped_count),
        "network_id": network_id or _NONE_DISPLAY,
        "warning": warn_msg or str(summary.get("warning") or "").strip() or _NONE_DISPLAY,
    }
async def _handle_qr_step(
    hass: HomeAssistant,
    *,
    flow_id: str,
    region: str,
    user_input: dict[str, Any] | None,
    allow_region_switch: bool,
    log_prefix: str,
    require_mesh_keys_when_devices_present: bool = False,
    known_bindkeys: Mapping[str, str] | None = None,
) -> tuple[dict[str, Any] | None, str, str, MiCloudQrSession | None, dict[str, str], str, dict[str, str] | None]:
    """Shared QR start/refresh/poll state machine for ConfigFlow and OptionsFlow."""
    errors: dict[str, str] = {}
    detail = ""
    _prune_and_drop_qr_session()
    sess = _QR_MANAGER.get_session(flow_id) if flow_id else None

    if user_input is None:
        if sess is None:
            sess, start_err = await _try_start_qr_session(hass, region, known_bindkeys=known_bindkeys)
            if sess is not None:
                flow_id = sess.flow_id
            else:
                errors["base"] = "cloud_sync_failed"
                detail = start_err
        return None, flow_id, region, sess, errors, detail, None

    req_region = region
    if allow_region_switch:
        cand = str(user_input.get("cloud_region") or region).strip().lower()
        if cand in CLOUD_REGIONS:
            req_region = cand

    rescan = bool(user_input.get("rescan"))
    region_changed = allow_region_switch and req_region != region
    if rescan or region_changed or sess is None:
        was_expired = not rescan and not region_changed and sess is None
        region = req_region
        sess, start_err = await _try_start_qr_session(
            hass, region, replace_flow_id=flow_id, known_bindkeys=known_bindkeys
        )
        if sess is not None:
            flow_id = sess.flow_id
            if was_expired:
                errors["base"] = "qr_expired"
        else:
            flow_id = ""
            errors["base"] = "cloud_sync_failed"
            detail = start_err
        return None, flow_id, region, sess, errors, detail, None

    res = await _run_blocking(hass, _QR_MANAGER.poll_and_extract, flow_id, poll_timeout=8.0)
    state = str(res.get("state") or "")
    if state == "done":
        summary = res.get("summary") if isinstance(res.get("summary"), dict) else {}
        warn_msg = str(summary.get("warning") or "").strip()
        if warn_msg:
            _LOGGER.warning("%s warning (%s): %s", log_prefix, region, warn_msg)
        parsed = _parse_bundle_dict(res["bundle"])
        has_keys = bool(parsed.get("net_key") and parsed.get("app_key"))
        if require_mesh_keys_when_devices_present and parsed.get("devices") and not has_keys:
            detail = warn_msg or (
                "云端已发现 Mesh 设备，但未返回该家庭的 NetKey/AppKey（如当前账号为共享家庭成员，请改用家庭创建者账号扫码或手动导入密钥）。"
            )
            errors["base"] = "cloud_sync_failed"
            sess, start_err = await _try_start_qr_session(
                hass, region, replace_flow_id=flow_id, known_bindkeys=known_bindkeys
            )
            if sess is not None:
                flow_id = sess.flow_id
            else:
                flow_id = ""
                if not detail:
                    detail = start_err
            return None, flow_id, region, sess, errors, detail, None
        qr_summary = _build_qr_summary_placeholders(parsed, summary, warn_msg)
        _prune_and_drop_qr_session(flow_id)
        return parsed, "", region, None, errors, detail, qr_summary
    if state == "pending":
        errors["base"] = "qr_pending"
        detail = str(res.get("warning") or "")
        return None, flow_id, region, sess, errors, detail, None

    err_msg = str(res.get("error") or "")
    if err_msg:
        _LOGGER.warning("%s %s (%s): %s", log_prefix, state, region, err_msg)
        detail = err_msg
    errors["base"] = "qr_expired" if state == "expired" else "cloud_sync_failed"
    sess, start_err = await _try_start_qr_session(
        hass, region, replace_flow_id=flow_id, known_bindkeys=known_bindkeys
    )
    if sess is not None:
        flow_id = sess.flow_id
    else:
        flow_id = ""
        if state == "expired":
            errors["base"] = "cloud_sync_failed"
        if not detail:
            detail = start_err
    return None, flow_id, region, sess, errors, detail, None
def _find_conflicting_entry(
    hass: HomeAssistant | None,
    net_key_hex: str,
    unicast_address: int,
    *,
    exclude_entry_id: str | None = None,
) -> Any | None:
    """Return an existing config entry with matching `(network_id, controller_address)`."""
    if hass is None:
        return None
    target_uid = _compute_controller_unique_id(net_key_hex, unicast_address)
    for other in hass.config_entries.async_entries(DOMAIN):
        if exclude_entry_id and other.entry_id == exclude_entry_id:
            continue
        if other.unique_id == target_uid:
            return other
        merged = {**other.data, **other.options}
        other_nk = str(merged.get(CONF_NET_KEY) or "").strip()
        if not other_nk:
            continue
        other_uni = int(merged.get(CONF_UNICAST_ADDRESS, 1) or 1)
        try:
            other_uid = _compute_controller_unique_id(other_nk, other_uni)
        except ValueError:
            continue
        if other_uid == target_uid:
            return other
    return None
