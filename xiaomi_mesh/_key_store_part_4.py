from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.key_store', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

def parse_import_bundle(payload: dict) -> dict:
    """Parse XiaomiHub / Gateway3 / native JSON export into normalized mesh + mibeacon updates.

    Accepts multiple community formats:
      - Native: `{"net_key": "...", "app_key": "...", "iv_index": 0, "devices": [...]}`
      - Xiaomi `_sync.ble_mesh_ctl_info`: `{"primary_netkey": {"key": "..."}, "ctl_appkey": {"key": "..."}, "iv_index": "00000000", "uni_address": 1}`
      - Gateway3 / MiCloud bindkey list: `{"mibeacon": [{"mac": "...", "beaconkey": "...", "name": "..."}]}`
    """
    if not isinstance(payload, dict):
        raise ValueError("import payload must be a JSON object")

    mesh_out: dict = {}
    src_mesh = payload.get("mesh") if isinstance(payload.get("mesh"), dict) else payload

    # Extract NetKey & AppKey (native, Xiaomi _sync.ble_mesh_ctl_info, or Gateway3/SIG JSON format)
    nk = _extract_bundle_key(src_mesh, "primary_netkey", ("net_key", "netkey"), "net_keys")
    ak = _extract_bundle_key(src_mesh, "ctl_appkey", ("app_key", "appkey"), "app_keys")

    if nk:
        if not _HEX32_RE.fullmatch(nk):
            raise ValueError("net_key must be 32 hex characters (16 bytes)")
        mesh_out["net_key"] = nk.lower()
    if ak:
        if not _HEX32_RE.fullmatch(ak):
            raise ValueError("app_key must be 32 hex characters (16 bytes)")
        mesh_out["app_key"] = ak.lower()

    if "iv_index" in src_mesh and src_mesh["iv_index"] is not None:
        mesh_out["iv_index"] = _parse_iv_index(src_mesh["iv_index"])

    for uni_key in ("unicast_address", "uni_address"):
        if uni_key in src_mesh and src_mesh[uni_key] is not None:
            uni = parse_address(src_mesh[uni_key], allow_group=False)
            if not (1 <= uni <= 0x7FFF):
                raise ValueError("unicast_address must be in 0x0001..0x7FFF")
            mesh_out["unicast_address"] = uni
            break

    # Extract Mesh devices (supports both unicast-addressed and MAC-first pri_address=0 entries)
    raw_devs = src_mesh.get("devices") if isinstance(src_mesh.get("devices"), list) else []
    parsed_mesh_devs: list[dict] = []
    for item in raw_devs:
        if not isinstance(item, dict):
            continue
        mac = normalize_mac(str(item.get("mac") or ""))
        addr_raw = None
        for k_addr in ("pri_address", "unicast_address", "uni_address", "addr", "address"):
            if item.get(k_addr) is not None:
                addr_raw = item.get(k_addr)
                break
        if (
            addr_raw is None
            or (isinstance(addr_raw, str) and not addr_raw.strip())
            or (addr_raw == 0 and not isinstance(addr_raw, bool))
            or (isinstance(addr_raw, str) and addr_raw.strip().lower() in _ZERO_ADDR_STRS)
        ):
            pri = 0
        elif isinstance(addr_raw, bool):
            continue
        else:
            pri = parse_address(addr_raw, allow_group=True)
            if pri == 0:
                continue
        if pri == 0 and not mac:
            continue
        is_grp = is_group_address(pri)
        default_did = f"mesh_{pri:04x}" if pri > 0 else f"mesh_{mac.replace(':', '').lower()}"
        default_name = f"Group 0x{pri:04X}" if is_grp else (f"Mesh 0x{pri:04X}" if pri > 0 else f"Mesh {mac[-5:]}")
        did = str(item.get("did") or default_did).strip()
        name = str(item.get("name") or default_name).strip()[:64]
        cat = _norm_category(item.get("category"))
        ele_num = 1 if is_grp else _clamp_ele_num(item.get("ele_num"), 1)
        pdid = _safe_nonneg_int(item.get("pdid"))
        dkey = str(item.get("dev_key") or item.get("device_key") or "").strip().lower()
        if dkey and not _HEX32_RE.fullmatch(dkey):
            dkey = ""
        proto = _norm_proto(item.get("proto"))
        rec: dict[str, Any] = {
            "did": did,
            "name": name,
            "mac": mac,
            "pdid": pdid,
            "model": str(item.get("model") or "").strip()[:64],
            "urn": str(item.get("urn") or item.get("spec_type") or "").strip()[:128],
            "pri_address": pri,
            "ele_num": ele_num,
            "mesh_type": _safe_nonneg_int(item.get("mesh_type")),
            "category": cat,
            "proto": proto,
            "dev_key": dkey,
        }
        room_s = str(item.get("room") or item.get("room_name") or "").strip()[:64]
        if room_s:
            rec["room"] = room_s
        s_names = _norm_split_names(item.get("split_names"))
        if s_names:
            rec["split_names"] = s_names
        r_prefs = _norm_restore_prefs(item.get("restore_prefs"))
        if r_prefs:
            rec["restore_prefs"] = r_prefs
        if is_grp:
            members = _norm_member_dids(item.get("members") or item.get("member_dids"))
            if members:
                rec["members"] = members
        parsed_mesh_devs.append(rec)
    if parsed_mesh_devs:
        bundle_conflicts = find_device_routing_conflicts(
            parsed_mesh_devs,
            controller_addr=int(mesh_out.get("unicast_address") or 0),
        )
        if bundle_conflicts:
            raise ValueError("Bundle device routing conflicts: " + "; ".join(bundle_conflicts))
        mesh_out["devices"] = parsed_mesh_devs

    # Extract MiBeacon devices / bindkeys
    raw_mb = []
    if isinstance(payload.get("mibeacon"), dict) and isinstance(payload["mibeacon"].get("devices"), list):
        raw_mb = payload["mibeacon"]["devices"]
    elif isinstance(payload.get("mibeacon"), list):
        raw_mb = payload["mibeacon"]
    elif isinstance(payload.get("bindkeys"), list):
        raw_mb = payload["bindkeys"]

    parsed_mb: list[dict] = []
    for item in raw_mb:
        if not isinstance(item, dict):
            continue
        mac = normalize_mac(str(item.get("mac") or ""))
        if not mac:
            continue
        key = str(item.get("beaconkey") or item.get("bindkey") or item.get("key") or "").strip().lower()
        if key and not _HEX24_OR_32_RE.fullmatch(key):
            raise ValueError(f"invalid beaconkey for {mac}: expected 24 or 32 hex chars")
        if is_placeholder_beaconkey(key):
            key = ""
        mb_item = {
            "mac": mac,
            "name": str(item.get("name") or f"MiBeacon {mac[-5:]}").strip()[:64],
            "beaconkey": key,
            "did": str(item.get("did") or f"ble_{mac.replace(':', '').lower()}").strip(),
            "model": str(item.get("model") or "").strip()[:64],
        }
        mb_room = str(item.get("room") or item.get("room_name") or "").strip()[:64]
        if mb_room:
            mb_item["room"] = mb_room
        parsed_mb.append(mb_item)

    out: dict = {}
    if mesh_out:
        out["mesh"] = mesh_out
    if parsed_mb:
        out["mibeacon"] = {"devices": parsed_mb}
    gws = normalize_gateway_list(payload.get("mesh_gateways"))
    if gws:
        out["mesh_gateways"] = gws
    return out
