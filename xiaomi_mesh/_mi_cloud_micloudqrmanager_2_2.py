from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.mi_cloud', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

_load_split_part('_mi_cloud_bundle_fin', globals())

class _MiCloudQrManagerSplitMixin2:
    __slots__ = ()

    def _extract_bundle(
        self,
        *,
        endpoints: CloudRegionEndpoints,
        user_agent: str,
        user_id: str,
        ssecurity: str,
        service_token: str,
        home_id: str | None = None,
        known_bindkeys: Mapping[str, str] | None = None,
        c_user_id: str = "",
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        norm_known_bk: dict[str, str] = {}
        if isinstance(known_bindkeys, Mapping):
            for k, v in known_bindkeys.items():
                bk = _parse_hex_key(v, _HEX24_OR_32_RE)
                if not bk or is_placeholder_beaconkey(bk):
                    continue
                ks = str(k or "").strip()
                if ks:
                    norm_known_bk[normalize_mac(ks) or ks] = bk

        def _call(path: str, payload: dict[str, Any]) -> Any:
            return self._api_post_with_conn(
                endpoints=endpoints,
                user_agent=user_agent,
                user_id=user_id,
                ssecurity=ssecurity,
                service_token=service_token,
                path=path,
                payload=payload,
                c_user_id=c_user_id,
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="micloud") as pool:
            # 1. Fetch Mesh family keys, primary device list, and home list concurrently
            f_ctl = pool.submit(_call, "/v2/blemesh/ctl_info", {})
            f_devs = pool.submit(
                _call,
                "/home/device_list",
                {
                    "getVirtualModel": True,
                    "getHuamiDevices": 1,
                    "get_split_device": True,
                    "get_third_device": True,
                    "support_smart_home": True,
                },
            )
            f_homes = pool.submit(
                _call,
                "/v2/homeroom/gethome",
                {
                    "fg": True,
                    "fetch_share": True,
                    "fetch_share_dev": True,
                    "limit": 300,
                    "app_ver": 7,
                },
            )

            net_key = ""
            app_key = ""
            iv_index = 0
            ctl_err = ""
            primary_net_id = ""
            primary_app_id = ""
            netkey_map: dict[str, tuple[str, str]] = {}
            appkey_map: dict[str, tuple[str, str]] = {}
            try:
                ctl = f_ctl.result()
            except Exception as exc:
                ctl = None
                ctl_err = str(exc)[:120]
            if isinstance(ctl, dict):
                net_key = _extract_ctl_key(
                    ctl,
                    "primary_netkey",
                    ("net_key", "netkey"),
                    ("net_keys", "netkey_list", "list", "keys", "ctl_netkey"),
                )
                app_key = _extract_ctl_key(
                    ctl,
                    "ctl_appkey",
                    ("app_key", "appkey"),
                    ("app_keys", "appkey_list", "list", "keys", "ctl_appkey"),
                )
                iv_index = _parse_iv_index(ctl.get("iv_index"))
                pn_obj = ctl.get("primary_netkey")
                ca_obj = ctl.get("ctl_appkey")
                if isinstance(pn_obj, dict):
                    primary_net_id = _norm_key_id(pn_obj.get("id") or pn_obj.get("netkey_id") or pn_obj.get("net_id"))
                if isinstance(ca_obj, dict):
                    primary_app_id = _norm_key_id(ca_obj.get("id") or ca_obj.get("appkey_id") or ca_obj.get("app_id"))
                netkey_map = _collect_key_map(
                    ctl.get("net_keys") or ctl.get("netkey_list") or ctl.get("ctl_netkey"),
                    primary_obj=pn_obj,
                )
                appkey_map = _collect_key_map(
                    ctl.get("app_keys") or ctl.get("appkey_list") or ctl.get("ctl_appkey"),
                    primary_obj=ca_obj,
                    bind_field="bind_id",
                )

            # 2. Merge account devices + multi-home / shared-home devices + virtual multi-gang children
            target_home_id = str(home_id).strip() if home_id is not None else ""
            raw_rows: list[dict[str, Any]] = []
            seen_raw_dids: set[str] = set()
            owned_home_dids: set[str] = set()
            shared_home_dids: dict[str, str] = {}
            dev_list_shared_dids: set[str] = set()
            did_home_id: dict[str, str] = {}
            home_dids: dict[str, set[str]] = {}
            homes_meta: list[tuple[str, str, bool]] = []
            did_room_name: dict[str, str] = {}
            known_rooms: list[str] = []
            seen_rooms: set[str] = set()
            uid_norm = str(user_id or "").strip()

            def _append_rows(
                items: Any,
                *,
                home_is_shared: bool | None = None,
                home_name: str = "",
                hm_id: str = "",
            ) -> None:
                if not isinstance(items, list):
                    return
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    did_s = str(item.get("did") or "").strip()
                    if did_s:
                        if hm_id:
                            home_dids.setdefault(hm_id, set()).add(did_s)
                            did_home_id.setdefault(did_s, hm_id)
                        item_uid = str(item.get("uid") or "").strip()
                        item_shared = bool(item.get("isShared") or item.get("share_flag"))
                        if home_is_shared is True:
                            shared_home_dids.setdefault(did_s, home_name)
                        elif home_is_shared is False:
                            if not item_shared:
                                owned_home_dids.add(did_s)
                            else:
                                shared_home_dids.setdefault(did_s, home_name)
                        elif item_shared or (uid_norm and item_uid and item_uid != uid_norm):
                            dev_list_shared_dids.add(did_s)
                    if did_s and did_s in seen_raw_dids:
                        continue
                    if did_s:
                        seen_raw_dids.add(did_s)
                    raw_rows.append(item)

            dev_list_err: Exception | None = None
            try:
                dev_res = f_devs.result()
                _append_rows(dev_res.get("list") if isinstance(dev_res, dict) else None)
            except Exception as exc:
                dev_list_err = exc

            try:
                homes_res = f_homes.result()
                home_list = homes_res.get("homelist") if isinstance(homes_res, dict) else None
                if isinstance(home_list, list):
                    home_futs: list[tuple[str, str, bool, concurrent.futures.Future[Any]]] = []
                    for hm in home_list[:12]:
                        if not isinstance(hm, dict):
                            continue
                        hid = hm.get("id")
                        owner = hm.get("uid")
                        if not hid or not owner:
                            continue
                        hid_s = str(hid).strip()
                        hm_name = str(hm.get("name") or "").strip()
                        is_shared_hm = bool(uid_norm and str(owner).strip() != uid_norm)
                        homes_meta.append((hid_s, hm_name, is_shared_hm))
                        home_dids.setdefault(hid_s, set())
                        for rm in hm.get("roomlist") or ():
                            if not isinstance(rm, dict):
                                continue
                            rname = str(rm.get("name") or "").strip()[:64]
                            if not rname:
                                continue
                            if not target_home_id or target_home_id == hid_s:
                                if rname not in seen_rooms:
                                    seen_rooms.add(rname)
                                    known_rooms.append(rname)
                            for rdid in rm.get("dids") or ():
                                rdid_s = str(rdid or "").strip()
                                if not rdid_s:
                                    continue
                                home_dids[hid_s].add(rdid_s)
                                if not target_home_id or target_home_id == hid_s:
                                    did_room_name.setdefault(rdid_s, rname)
                                    if (ms := _SPLIT_DID_RE.match(rdid_s)) is not None:
                                        did_room_name.setdefault(ms.group(1), rname)
                        try:
                            owner_int = int(owner)
                            hid_int = int(hid)
                        except (TypeError, ValueError):
                            continue
                        home_futs.append(
                            (
                                hid_s,
                                hm_name,
                                is_shared_hm,
                                pool.submit(
                                    _call,
                                    "/v2/home/home_device_list",
                                    {
                                        "home_owner": owner_int,
                                        "home_id": hid_int,
                                        "limit": 200,
                                        "get_split_device": True,
                                        "support_smart_home": True,
                                    },
                                ),
                            )
                        )
                    for hid_s, hm_name, is_shared_hm, hf in home_futs:
                        with contextlib.suppress(Exception):
                            hdevs = hf.result()
                            _append_rows(
                                (hdevs.get("list") if isinstance(hdevs.get("list"), list) else hdevs.get("device_info"))
                                if isinstance(hdevs, dict) else None,
                                home_is_shared=is_shared_hm,
                                home_name=hm_name,
                                hm_id=hid_s,
                            )
            except Exception:
                pass

            if target_home_id and homes_meta and target_home_id not in home_dids:
                raise MiCloudError(f"未找到指定的米家家庭 (home_id={target_home_id})")

            if not raw_rows and dev_list_err is not None and not (net_key and app_key):
                raise MiCloudError(f"拉取米家设备列表失败: {dev_list_err}") from dev_list_err

            split_nums: dict[str, set[int]] = {}
            split_names_by_did: dict[str, dict[str, str]] = {}
            real_rows: list[dict[str, Any]] = []
            for r in raw_rows:
                did = str(r.get("did") or "").strip()
                if not did:
                    continue
                m_split = _SPLIT_DID_RE.match(did)
                if m_split:
                    parent_did = m_split.group(1)
                    siid = int(m_split.group(2))
                    split_nums.setdefault(parent_did, set()).add(siid)
                    gang_name = str(r.get("name") or "").strip()[:64]
                    if gang_name:
                        split_names_by_did.setdefault(parent_did, {})[str(siid)] = gang_name
                    continue
                real_rows.append(r)

            if target_home_id and target_home_id in home_dids:
                allowed_dids = home_dids[target_home_id]
                real_rows = [r for r in real_rows if str(r.get("did") or "").strip() in allowed_dids]

            split_gangs: dict[str, int] = {
                p_did: (
                    len(nums)
                    if (len(nums) >= 2 and min(nums) >= 2 and max(nums) - len(nums) >= 1 and 1 not in nums and max(nums) > 3)
                    else max(nums)
                )
                for p_did, nums in split_nums.items()
                if nums
            }

            # 3. Classify Mesh & MiBeacon rows and fan out per-device detail RPCs concurrently
            mesh_work: list[tuple[int, dict[str, Any], str]] = []
            mibeacon_work: list[tuple[int, dict[str, Any], str, str]] = []
            placeholder_bkey_idx: set[int] = set()
            for idx, r in enumerate(real_rows):
                did = str(r.get("did") or "").strip()
                mac = normalize_mac(str(r.get("mac") or ""))
                if _is_mesh_device(r) and len(mesh_work) < _MAX_DEVICES_DETAIL:
                    mesh_work.append((idx, r, did))
                elif _is_mibeacon_device(r) and mac and len(mibeacon_work) < _MAX_DEVICES_DETAIL:
                    extra = r.get("extra") if isinstance(r.get("extra"), dict) else {}
                    raw_cand = (
                        r.get("beaconkey")
                        or r.get("bindkey")
                        or extra.get("beaconkey")
                        or extra.get("bindkey")
                    )
                    bkey = _parse_hex_key(raw_cand, _HEX24_OR_32_RE)
                    if is_placeholder_beaconkey(bkey):
                        placeholder_bkey_idx.add(idx)
                        bkey = ""
                    if not bkey and norm_known_bk:
                        bkey = norm_known_bk.get(mac) or norm_known_bk.get(did) or ""
                    mibeacon_work.append((idx, r, did, bkey))

            qdev_futs: dict[int, concurrent.futures.Future[Any]] = {
                idx: pool.submit(_call, "/v2/blemesh/query_dev", {"did": did})
                for idx, _r, did in mesh_work
            }

            need_bkey = [
                (idx, r, did, _extract_row_pdid(r) or 1)
                for idx, r, did, bkey in mibeacon_work
                if not bkey
            ]
            bkey_results: dict[int, str] = {}
            bkey_aborted = False
            bkey_futs: dict[int, concurrent.futures.Future[Any]] = {}

            def _ingest_bkey_resp(idx: int, bk: Any) -> str:
                if not isinstance(bk, dict):
                    return ""
                raw_bk = _parse_hex_key(bk.get("beaconkey"), _HEX24_OR_32_RE)
                if is_placeholder_beaconkey(raw_bk):
                    placeholder_bkey_idx.add(idx)
                    return ""
                if raw_bk:
                    placeholder_bkey_idx.discard(idx)
                return raw_bk

            if need_bkey:
                first_idx, _first_r, first_did, first_pdid = need_bkey[0]
                try:
                    bk0 = _call("/v2/device/blt_get_beaconkey", {"did": first_did, "pdid": first_pdid})
                    bkey_results[first_idx] = _ingest_bkey_resp(first_idx, bk0)
                except MiCloudError as exc:
                    if exc.status in (401, 403, 404) or exc.code in (401, 403, 404):
                        bkey_aborted = True
                    else:
                        bkey_results[first_idx] = ""
                except Exception:
                    bkey_results[first_idx] = ""

                if not bkey_aborted:
                    bkey_futs = {
                        idx: pool.submit(_call, "/v2/device/blt_get_beaconkey", {"did": did, "pdid": q_pdid})
                        for idx, _r, did, q_pdid in need_bkey[1:]
                    }

            qdev_results: dict[int, dict[str, Any]] = {}
            needed_pdids: set[int] = set()
            for idx, r, did in mesh_work:
                qdev: dict[str, Any] = {}
                with contextlib.suppress(Exception):
                    qd = qdev_futs[idx].result()
                    qdev = _unwrap_qdev(qd, did)
                qdev_results[idx] = qdev
                pdid = _extract_row_pdid(r)
                if pdid <= 0 and isinstance(qdev.get("pdid"), int):
                    pdid = int(qdev["pdid"])
                if pdid > 0:
                    needed_pdids.add(pdid)

            def _did_is_shared(did_s: str) -> bool:
                return (did_s in shared_home_dids or did_s in dev_list_shared_dids) and did_s not in owned_home_dids

            # Reconcile secondary NetKey / AppKey references from query_dev (appkey_id_list)
            pair_counts: Counter[tuple[str, str]] = Counter()
            canon_pair_rep: dict[tuple[str, str], tuple[str, str]] = {}
            owned_home_pairs: dict[str, set[tuple[str, str]]] = {}
            home_net_ids: dict[str, set[str]] = {}
            dev_qdev_net_ids: dict[int, list[str]] = {}
            own_mesh_work = [(idx, r, did) for idx, r, did in mesh_work if not _did_is_shared(did)]
            key_scope_work = own_mesh_work or mesh_work
            for idx, _r, did in key_scope_work:
                ak_list = qdev_results.get(idx, {}).get("appkey_id_list")
                if not isinstance(ak_list, list):
                    continue
                is_own = not _did_is_shared(did)
                hm_id = did_home_id.get(did, "")
                dev_nids: list[str] = []
                for entry in ak_list:
                    if not isinstance(entry, dict):
                        continue
                    raw_nid = entry["net_id"] if "net_id" in entry and entry["net_id"] is not None else entry.get("netkey_id")
                    raw_aid = entry["app_id"] if "app_id" in entry and entry["app_id"] is not None else entry.get("appkey_id")
                    nid_s = _norm_key_id(raw_nid)
                    aid_s = _norm_key_id(raw_aid)
                    if nid_s:
                        dev_nids.append(nid_s)
                    if nid_s or aid_s:
                        cpair = (_canon_key_id(nid_s), _canon_key_id(aid_s))
                        canon_pair_rep.setdefault(cpair, (nid_s, aid_s))
                        pair_counts[cpair] += 1
                        if is_own and hm_id:
                            owned_home_pairs.setdefault(hm_id, set()).add(cpair)
                            if nid_s:
                                home_net_ids.setdefault(hm_id, set()).add(_canon_key_id(nid_s))
                if dev_nids:
                    dev_qdev_net_ids[idx] = dev_nids

            if pair_counts:
                top_cpair = pair_counts.most_common(1)[0][0]
                target_net_id, target_app_id = canon_pair_rep[top_cpair]
            else:
                target_net_id, target_app_id = ("", "")

            selected_net_id = primary_net_id
            differs_from_primary = bool(
                (target_net_id and not _same_key_id(target_net_id, primary_net_id))
                or (target_app_id and not _same_key_id(target_app_id, primary_app_id))
            )
            if not (net_key and app_key) or differs_from_primary:
                need_net_rpc = (not net_key) or (
                    bool(target_net_id) and _lookup_mapped_key(netkey_map, target_net_id) is None
                )
                need_app_rpc = (not app_key) or (
                    bool(target_app_id) and _lookup_mapped_key(appkey_map, target_app_id) is None
                )
                if need_net_rpc:
                    with contextlib.suppress(Exception):
                        n_res = _call("/v2/blemesh/ctl_netkey_get", {"offset": 0, "limit": 20})
                        if isinstance(n_res, dict):
                            net_items = (
                                n_res.get("netkey_list")
                                or n_res.get("net_keys")
                                or n_res.get("list")
                                or n_res.get("keys")
                                or n_res.get("ctl_netkey")
                            )
                            netkey_map.update(_collect_key_map(net_items))
                if need_app_rpc:
                    with contextlib.suppress(Exception):
                        a_res = _call("/v2/blemesh/ctl_appkey_get", {"offset": 0, "limit": 20})
                        if isinstance(a_res, dict):
                            app_items = (
                                a_res.get("appkey_list")
                                or a_res.get("app_keys")
                                or a_res.get("list")
                                or a_res.get("keys")
                                or a_res.get("ctl_appkey")
                            )
                            appkey_map.update(_collect_key_map(app_items, bind_field="bind_id"))

                cand_nk = ""
                cand_ak = ""
                cand_nid = ""
                if target_net_id:
                    nk_pair = _lookup_mapped_key(netkey_map, target_net_id)
                    if nk_pair is not None:
                        cand_nk = nk_pair[0]
                        cand_nid = target_net_id
                elif netkey_map:
                    first_nid, first_n_pair = next(iter(netkey_map.items()))
                    cand_nk = first_n_pair[0]
                    cand_nid = primary_net_id if first_nid == "primary" else first_nid
                elif net_key:
                    cand_nk = net_key
                    cand_nid = primary_net_id

                if target_app_id:
                    ak_pair = _lookup_mapped_key(appkey_map, target_app_id)
                    if ak_pair is not None:
                        cand_ak = ak_pair[0]
                if not cand_ak and target_net_id:
                    for ak_hex, bind_id in appkey_map.values():
                        if _same_key_id(bind_id, target_net_id):
                            cand_ak = ak_hex
                            break
                if not cand_ak and not target_app_id:
                    if appkey_map:
                        cand_ak = next(iter(appkey_map.values()))[0]
                    elif app_key:
                        cand_ak = app_key

                if cand_nk and cand_ak:
                    net_key = cand_nk
                    app_key = cand_ak
                    if cand_nid:
                        selected_net_id = cand_nid

            model_futs: dict[int, concurrent.futures.Future[Any]] = {
                pdid: pool.submit(_call, "/v2/blemesh/query_model", {"pdid": pdid})
                for pdid in sorted(needed_pdids)
            }
            model_ele_cache: dict[int, int] = {}
            for pdid, mf in model_futs.items():
                model_ele_n = 0
                with contextlib.suppress(Exception):
                    qm = mf.result()
                    elems = qm.get("elements") if isinstance(qm, dict) else None
                    if isinstance(elems, list) and 1 <= len(elems) <= 16:
                        model_ele_n = len(elems)
                model_ele_cache[pdid] = model_ele_n

            for idx, bf in bkey_futs.items():
                fetched = ""
                try:
                    fetched = _ingest_bkey_resp(idx, bf.result())
                except MiCloudError as exc:
                    if exc.status in (401, 403, 404) or exc.code in (401, 403, 404):
                        bkey_aborted = True
                except Exception:
                    pass
                bkey_results[idx] = fetched

            retry_bkey_futs: dict[int, concurrent.futures.Future[Any]] = {}
            if not bkey_aborted:
                for idx, _r, did, q_pdid in need_bkey:
                    if bkey_results.get(idx):
                        continue
                    if q_pdid > 1:
                        retry_bkey_futs[idx] = pool.submit(
                            _call, "/v2/device/blt_get_beaconkey", {"did": did, "pdid": 1}
                        )
                for idx, rf in retry_bkey_futs.items():
                    with contextlib.suppress(Exception):
                        fetched = _ingest_bkey_resp(idx, rf.result())
                        if fetched:
                            bkey_results[idx] = fetched

            mesh_idx_set = {idx for idx, _r, _did in mesh_work}
            mibeacon_init = {idx: bkey for idx, _r, _did, bkey in mibeacon_work}

            owned_homes_with_pairs = [hm_id for hm_id, ps in owned_home_pairs.items() if ps]
            all_owned_pairs = {p for ps in owned_home_pairs.values() for p in ps} | set(pair_counts.keys())
            multi_mesh_networks = bool(
                not target_home_id
                and len(owned_homes_with_pairs) >= 2
                and len(all_owned_pairs) >= 2
            )
            key_mismatch = bool(
                own_mesh_work
                and target_net_id
                and net_key
                and not _same_key_id(selected_net_id, target_net_id)
            )
            can_filter_other_net = bool(
                not target_home_id
                and net_key
                and selected_net_id
                and (not target_net_id or _same_key_id(selected_net_id, target_net_id))
            )

            mesh_devices: list[dict[str, Any]] = []
            mibeacon_devices: list[dict[str, Any]] = []
            mesh_gateways: list[dict[str, Any]] = []
            seen_gw_ips: set[str] = set()
            placeholder_bkey_labels: list[str] = []
            imported_mesh_dids: set[str] = set()
            imported_mb_cloud_dids: set[str] = set()
            other_net_filtered: list[str] = []
            skipped_items: list[dict[str, str]] = []
            skipped_by_kind: Counter[str] = Counter()
            skipped_models_seen: set[str] = set()
            skipped_models: list[str] = []

            def _record_skipped(row: dict[str, Any]) -> None:
                r_did = str(row.get("did") or "").strip()
                r_name = str(row.get("name") or "").strip() or r_did
                r_model = str(row.get("model") or "").strip()[:64]
                kind = _classify_skipped_kind(row)
                skipped_by_kind[kind] += 1
                if r_model and r_model not in skipped_models_seen and len(skipped_models) < 50:
                    skipped_models_seen.add(r_model)
                    skipped_models.append(r_model)
                skipped_items.append({"did": r_did, "name": r_name[:64], "model": r_model, "kind": kind})

            for idx, r in enumerate(real_rows):
                did = str(r.get("did") or "").strip()
                model = str(r.get("model") or "").strip()
                name = str(r.get("name") or "").strip()
                urn = str(r.get("spec_type") or r.get("urn") or "").strip()
                mac = normalize_mac(str(r.get("mac") or ""))
                pdid = _extract_row_pdid(r)
                row_room = (did_room_name.get(did) or str(r.get("room_name") or r.get("room") or "")).strip()[:64]
                if row_room and row_room not in seen_rooms:
                    seen_rooms.add(row_room)
                    known_rooms.append(row_room)

                local_ip = str(r.get("localip") or "").strip()
                miio_token = str(r.get("token") or "").strip().lower()
                if (
                    is_ble_mesh_gateway_model(model)
                    and is_valid_gateway_ip(local_ip)
                    and is_valid_miio_token(miio_token)
                    and local_ip not in seen_gw_ips
                ):
                    seen_gw_ips.add(local_ip)
                    mesh_gateways.append(
                        {
                            "did": did[:64],
                            "name": (name or model or local_ip)[:64],
                            "model": model[:64],
                            "ip": local_ip,
                            "token": miio_token,
                            "enabled": True,
                        }
                    )

                if idx in mesh_idx_set:
                    if is_ble_mesh_gateway_model(model):
                        _record_skipped(r)
                        continue
                    qdev = qdev_results.get(idx, {})
                    if not mac:
                        mac = normalize_mac(str(qdev.get("mac") or ""))
                    if pdid <= 0 and isinstance(qdev.get("pdid"), int):
                        pdid = int(qdev["pdid"])

                    pri = 0
                    for k_addr in ("pri_address", "unicast_address", "uni_address", "address", "addr"):
                        pri = _parse_unicast(qdev.get(k_addr, r.get(k_addr)))
                        if pri > 0:
                            break
                    if pri == 0x0001 or (0x7F00 <= pri <= 0x7FFF):
                        # 0x0001 and 0x7F00..0x7FFF are SIG Mesh / Mi Home provisioner addresses, never child sub-devices.
                        pri = 0

                    dkey = _extract_mesh_key_hex(qdev.get("dev_key") or qdev.get("device_key"))
                    raw_pid = _norm_pid(r.get("pid"))
                    has_ak_list = bool(isinstance(qdev.get("appkey_id_list"), list) and qdev.get("appkey_id_list"))
                    confirmed_mesh = (
                        raw_pid in ("16", "21")
                        or bool(urn and _MESH_URN_RE.search(urn))
                        or bool(dkey)
                        or has_ak_list
                    )
                    if pri == 0 and not (mac and confirmed_mesh):
                        _record_skipped(r)
                        continue

                    dev_nids = dev_qdev_net_ids.get(idx, [])
                    if (
                        can_filter_other_net
                        and not _did_is_shared(did)
                        and dev_nids
                        and not any(_same_key_id(nid_s, selected_net_id) for nid_s in dev_nids)
                    ):
                        other_net_filtered.append(name or did)
                        continue

                    split_n = split_gangs.get(did, 0)
                    model_ele_n = model_ele_cache.get(pdid, 0) if pdid > 0 else 0
                    ele_num = _infer_ele_num(model, split_count=split_n, model_ele_count=model_ele_n)
                    cat = _infer_mesh_category(model, urn)
                    mesh_rec: dict[str, Any] = {
                        "did": did,
                        "name": (name or (f"Mesh {mac[-5:]}" if mac else f"Mesh 0x{pri:04X}"))[:64],
                        "mac": mac,
                        "pdid": pdid,
                        "model": model[:64],
                        "urn": urn[:128],
                        "pri_address": pri,
                        "ele_num": ele_num,
                        "category": cat,
                        "proto": "auto",
                        "dev_key": dkey,
                    }
                    if row_room:
                        mesh_rec["room"] = row_room
                    s_names = split_names_by_did.get(did)
                    if s_names:
                        mesh_rec["split_names"] = dict(sorted(s_names.items(), key=lambda kv: int(kv[0])))
                    extra_obj = r.get("extra") if isinstance(r.get("extra"), dict) else {}
                    raw_members = (
                        qdev.get("members")
                        or qdev.get("group_members")
                        or r.get("members")
                        or r.get("group_members")
                        or r.get("child_dids")
                        or extra_obj.get("members")
                        or extra_obj.get("group_members")
                    )
                    if isinstance(raw_members, (list, tuple)):
                        member_list: list[str] = []
                        seen_m: set[str] = set()
                        for item in raw_members:
                            mdid = (
                                str(item.get("did") or "").strip()
                                if isinstance(item, dict)
                                else str(item or "").strip()
                            )
                            if mdid and mdid != did and mdid not in seen_m:
                                seen_m.add(mdid)
                                member_list.append(mdid)
                        if member_list:
                            mesh_rec["members"] = member_list
                    mesh_devices.append(mesh_rec)
                    imported_mesh_dids.add(did)
                    # Dual-mode Mesh + MiBeacon sensor (if non-placeholder beaconkey returned)
                    bkey = _parse_hex_key(qdev.get("beaconkey") or r.get("beaconkey"), _HEX24_OR_32_RE)
                    if not bkey and norm_known_bk and mac:
                        bkey = norm_known_bk.get(mac) or norm_known_bk.get(did) or ""
                    if bkey and not is_placeholder_beaconkey(bkey) and mac and len(mibeacon_devices) < _MAX_DEVICES_DETAIL:
                        mibeacon_devices.append(_make_mibeacon_entry(mac, name, bkey, model, room=row_room))
                        imported_mb_cloud_dids.add(did)
                elif idx in mibeacon_init and mac and len(mibeacon_devices) < _MAX_DEVICES_DETAIL:
                    bkey = mibeacon_init[idx] or bkey_results.get(idx, "")
                    if is_placeholder_beaconkey(bkey):
                        placeholder_bkey_idx.add(idx)
                        bkey = ""
                    if not bkey and idx in placeholder_bkey_idx:
                        label = name or mac
                        if model:
                            label = f"{label} ({model})"
                        placeholder_bkey_labels.append(label)
                    mibeacon_devices.append(_make_mibeacon_entry(mac, name, bkey, model, room=row_room))
                    imported_mb_cloud_dids.add(did)
                else:
                    _record_skipped(r)

        return _finalize_cloud_bundle(locals())
