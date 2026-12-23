from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.mi_cloud', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

def _finalize_cloud_bundle(_ns: dict) -> dict:
    endpoints = _ns['endpoints']
    net_key = _ns['net_key']
    app_key = _ns['app_key']
    iv_index = _ns['iv_index']
    ctl_err = _ns['ctl_err']
    skipped_items = _ns['skipped_items']
    skipped_by_kind = _ns['skipped_by_kind']
    mesh_devices = _ns['mesh_devices']
    mibeacon_devices = _ns['mibeacon_devices']
    imported_mesh_dids = _ns['imported_mesh_dids']
    imported_mb_cloud_dids = _ns['imported_mb_cloud_dids']
    home_dids = _ns['home_dids']
    home_net_ids = _ns['home_net_ids']
    homes_meta = _ns['homes_meta']
    target_home_id = _ns['target_home_id']
    known_rooms = _ns['known_rooms']
    mesh_gateways = _ns['mesh_gateways']
    placeholder_bkey_labels = _ns['placeholder_bkey_labels']
    user_id = _ns['user_id']
    _did_is_shared = _ns['_did_is_shared']
    bkey_aborted = _ns['bkey_aborted']
    key_mismatch = _ns['key_mismatch']
    multi_mesh_networks = _ns['multi_mesh_networks']
    other_net_filtered = _ns['other_net_filtered']
    real_rows = _ns['real_rows']
    selected_net_id = _ns['selected_net_id']
    skipped_models = _ns['skipped_models']
    target_net_id = _ns['target_net_id']

    if not (net_key and app_key) and not mibeacon_devices and not mesh_devices:
        detail = f"（ctl_info: {ctl_err}）" if ctl_err else ""
        skip_note = ""
        if skipped_items:
            prev_labels = [
                f"{it['name']} ({it['model']})" if it["model"] else it["name"] for it in skipped_items[:4]
            ]
            prev_txt = "、".join(prev_labels)
            if len(skipped_items) > 4:
                prev_txt += f" 等 {len(skipped_items)} 台"
            skip_note = f"（已跳过 {len(skipped_items)} 台非蓝牙设备，如 {prev_txt}）"
        raise MiCloudError(
            f"当前账号（{endpoints.region} 区）下未找到蓝牙 Mesh 密钥（NetKey/AppKey）或蓝牙设备{detail}{skip_note}；"
            "请确认开关已在米家 App 用手机蓝牙配网完成且区域选择正确"
        )

    mesh_own_cnt = sum(1 for d in mesh_devices if not _did_is_shared(str(d.get("did") or "")))
    mesh_shared_cnt = len(mesh_devices) - mesh_own_cnt
    network_id_hex = k3(bytes.fromhex(net_key)).hex() if net_key else ""
    mb_with_key = sum(1 for d in mibeacon_devices if d.get("beaconkey"))
    mb_without_key = len(mibeacon_devices) - mb_with_key
    skipped_wifi_cnt = int(skipped_by_kind.get("wifi", 0))
    skipped_total_cnt = len(skipped_items)
    skipped_other_cnt = skipped_total_cnt - skipped_wifi_cnt

    homes_summary = [
        {
            "id": hid_s,
            "name": hm_name,
            "shared": is_shared_hm,
            "mesh_devices": sum(1 for d_s in home_dids.get(hid_s, ()) if d_s in imported_mesh_dids),
            "mibeacon_devices": sum(1 for d_s in home_dids.get(hid_s, ()) if d_s in imported_mb_cloud_dids),
            "selected": (target_home_id == hid_s) if target_home_id else (not is_shared_hm),
            **({"net_ids": sorted(home_net_ids[hid_s])} if home_net_ids.get(hid_s) else {}),
        }
        for hid_s, hm_name, is_shared_hm in homes_meta
    ]

    bundle: dict[str, Any] = {
        "mesh": {
            "iv_index": iv_index,
            "unicast_address": 0x7E88,
            "devices": mesh_devices,
        },
        "mibeacon": {"devices": mibeacon_devices},
    }
    if known_rooms:
        bundle["rooms"] = known_rooms
    if mesh_gateways:
        bundle["mesh_gateways"] = mesh_gateways
    if net_key and app_key:
        bundle["mesh"]["net_key"] = net_key
        bundle["mesh"]["app_key"] = app_key

    summary: dict[str, Any] = {
        "region": endpoints.region,
        "has_mesh_keys": bool(net_key and app_key),
        "network_id": network_id_hex,
        "iv_index": iv_index,
        "mesh_devices": len(mesh_devices),
        "own_mesh_devices": mesh_own_cnt,
        "shared_mesh_devices": mesh_shared_cnt,
        "mibeacon_devices": len(mibeacon_devices),
        "mibeacon_with_key": mb_with_key,
        "mibeacon_without_key": mb_without_key,
        "rooms_count": len(known_rooms),
        "mesh_gateways_count": len(mesh_gateways),
        "total_cloud_devices": len(real_rows),
        "skipped_wifi_devices": skipped_wifi_cnt,
        "skipped_other_devices": skipped_other_cnt,
        "skipped_non_ble_devices": skipped_total_cnt,
        "homes": homes_summary,
        "multi_mesh_networks": multi_mesh_networks,
        "classification": {
            "imported_mesh": len(mesh_devices),
            "imported_ble": len(mibeacon_devices),
            "skipped_non_ble": {
                "count": skipped_total_cnt,
                "by_kind": dict(skipped_by_kind),
                "models": skipped_models,
                "examples": skipped_items[:8],
            },
        },
    }
    if target_home_id:
        summary["home_id"] = target_home_id

    warnings: list[str] = []
    if not (net_key and app_key) and mesh_devices:
        if mesh_shared_cnt > 0 and mesh_own_cnt == 0:
            warnings.append(
                f"已提取 {mesh_shared_cnt} 台他人共享家庭的 Mesh 设备，但米家云端仅向家庭创建者（房主）账号返回 NetKey/AppKey；"
                "请改用家庭创建者账号扫码提取，或从原家庭导出导入真实 NetKey/AppKey"
            )
        else:
            warnings.append(
                f"已提取 {len(mesh_devices)} 台 Mesh 设备，但云端未返回 NetKey/AppKey"
                + (f"（{ctl_err}）" if ctl_err else "")
                + "；请在设备配置中导入家庭 NetKey/AppKey"
            )
    elif mesh_shared_cnt > 0 and mesh_own_cnt == 0:
        warnings.append(
            f"检测到的 {mesh_shared_cnt} 台 Mesh 设备来自他人共享家庭；米家云端仅向家庭创建者（房主）账号返回该家庭真实的 NetKey/AppKey，"
            f"当前账号提取的密钥（NetworkID: {network_id_hex or '--'}）可能与实际开关不匹配，请使用家庭创建者账号扫码提取"
        )
    elif mesh_shared_cnt > 0 and mesh_own_cnt > 0:
        warnings.append(
            f"其中 {mesh_shared_cnt} 台 Mesh 设备来自他人共享家庭（仅家庭创建者账号可提取该共享家庭的 NetKey/AppKey），"
            f"本账号自身 {mesh_own_cnt} 台设备不受影响"
        )

    if multi_mesh_networks:
        filt_note = f"，已过滤 {len(other_net_filtered)} 台绑定到其他 net_id 的设备" if other_net_filtered else ""
        warnings.append(
            f"检测到多个自有家庭拥有独立的 Mesh 网络（当前选用 net_id={selected_net_id or target_net_id or '--'}）{filt_note}；"
            "如需提取其他家庭，请在同步时指定 home_id"
        )
    elif other_net_filtered:
        warnings.append(
            f"已过滤 {len(other_net_filtered)} 台绑定到其他 net_id 的自有 Mesh 设备（当前密钥 net_id={selected_net_id or '--'}），"
            "可指定 home_id 单独提取"
        )

    if key_mismatch:
        warnings.append(
            f"云端返回的 NetKey ID（{selected_net_id or '--'}）与自有 Mesh 设备报告的 net_id（{target_net_id}）不一致，"
            "可能导致部分设备无法加解密"
        )

    if bkey_aborted:
        warnings.append("MiBeacon 密钥接口返回 401/403/404，已中止其余设备 BeaconKey 并发拉取")

    if placeholder_bkey_labels:
        summary["placeholder_beaconkey_devices"] = placeholder_bkey_labels
        preview = "、".join(placeholder_bkey_labels[:4])
        if len(placeholder_bkey_labels) > 4:
            preview += f" 等 {len(placeholder_bkey_labels)} 台"
        warnings.append(
            f"云端对 {preview} 返回了全 f 占位符 BeaconKey（常见于部分高安全蓝牙门锁或共享设备），已自动置空；"
            "请从已绑定的多模网关本地缓存、抓包工具或房主账号获取真实 32 位 Hex 密钥后，在 MiBeacon 设备配置中手动填入"
            "（后续重新扫码同步会自动保留已填入的真实密钥）"
        )

    if warnings:
        summary["warning"] = "；".join(warnings)
    return bundle, summary
