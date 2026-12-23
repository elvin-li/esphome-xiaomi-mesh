from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.mesh_crypto', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _MeshEngineSplitMixin4:
    __slots__ = ()

    def resolve_decoded_event_with_meta(
        self,
        evt: dict,
        now: float,
    ) -> tuple[MeshDevice | None, list[dict], dict | None, bool, tuple[str, ...]]:
        """Translate a decoded Mesh Access event and report `(dev, props, ev_out, meta_changed, removed_dids)`."""
        kind = str(evt.get("kind") or "")
        if kind.startswith("cfg_"):
            return None, [], None, False, ()
        src = evt.get("src")
        if not isinstance(src, int):
            return None, [], None, False, ()
        adv_mac = normalize_mac(str(evt.get("adv_mac") or ""))
        meta_changed = False
        removed_orphans: list[str] = []
        entry = self.addr_to_dev.get(src)
        if entry is None:
            is_prov = self.is_provisioner_address(src)
            # Bind a pending MAC-registered node or merge an adjacent switch element.
            mac_dev = self.devices_by_mac.get(adv_mac) if (adv_mac and not is_prov) else None
            if mac_dev is not None and mac_dev.pri_address == 0:
                mac_dev.pri_address = src
                mac_dev.factory_reset_pending = False
                mac_dev.last_seen = now
                self.register_device(mac_dev)
                dev, elem_idx = mac_dev, 0
                meta_changed = True
            elif (
                mac_dev is not None
                and mac_dev.saved
                and not mac_dev.is_group
                and mac_dev.factory_reset_pending
            ):
                ok_reb, reb_orphans = self.rebind_device_unicast_in_place(mac_dev, src)
                if ok_reb:
                    removed_orphans.extend(reb_orphans)
                    mac_dev.last_seen = now
                    dev, elem_idx = mac_dev, 0
                    meta_changed = True
                else:
                    mac_dev = None
            elif (
                mac_dev is not None
                and mac_dev.pri_address > 0
                and mac_dev.category in ("switch", "plug")
                and kind in ("gen_onoff_status", "miot_status", "miot_event")
            ):
                cur_lo = mac_dev.pri_address
                real_hi = max(mac_dev.seen_addrs) if mac_dev.seen_addrs else cur_lo
                new_lo = min(cur_lo, src)
                new_hi = max(real_hi, src)
                new_ele = max(mac_dev.ele_num, new_hi - new_lo + 1)
                span_hi = new_lo + new_ele - 1
                can_merge = new_ele <= 4 and span_hi <= 0x7FFF
                if can_merge:
                    for a in range(new_lo, span_hi + 1):
                        occ = self.addr_to_dev.get(a)
                        if (
                            occ is not None
                            and occ[0].did != mac_dev.did
                            and (occ[0].saved or (occ[0].mac and occ[0].mac != adv_mac))
                        ):
                            can_merge = False
                            break
                if can_merge:
                    # Clean up any stray unsaved duplicates inside the merged address block
                    for a in range(new_lo, span_hi + 1):
                        occ = self.addr_to_dev.get(a)
                        if occ is not None and occ[0].did != mac_dev.did and not occ[0].saved:
                            orphan_did = occ[0].did
                            if self.remove_device(orphan_did):
                                removed_orphans.append(orphan_did)
                    shift = cur_lo - new_lo
                    if shift > 0 and mac_dev.learned_rules:
                        shifted_rules: dict[tuple[int, int], MeshSpecRule] = {}
                        c5_keys: set[tuple[int, int]] = set()
                        for k, rr in mac_dev.learned_rules.items():
                            if rr.notify == "C5":
                                shifted_rules[k] = rr
                                c5_keys.add(k)
                        shifted_sig_keys: dict[tuple[int, int], tuple[int, int]] = {}
                        for (rs, rp), rr in mac_dev.learned_rules.items():
                            if (rs, rp) not in c5_keys:
                                ns = rs + shift
                                if (ns, rp) not in c5_keys:
                                    shifted_rules[(ns, rp)] = MeshSpecRule(
                                        siid=ns,
                                        piid=rp,
                                        fmt=rr.fmt,
                                        index=rr.index + shift,
                                        notify=rr.notify,
                                        name=rr.name,
                                    )
                                    shifted_sig_keys[(rs, rp)] = (ns, rp)
                        mac_dev.learned_rules = shifted_rules
                        if shifted_sig_keys and mac_dev.last_values:
                            mac_dev.last_values = {
                                shifted_sig_keys.get(vk, vk): vv for vk, vv in mac_dev.last_values.items()
                            }
                    mac_dev.pri_address = new_lo
                    mac_dev.ele_num = max(mac_dev.ele_num, new_ele)
                    mac_dev.last_seen = now
                    self.register_device(mac_dev)
                    dev, elem_idx = mac_dev, src - mac_dev.pri_address
                    meta_changed = True
                else:
                    mac_dev = None
            if mac_dev is None or (mac_dev.pri_address != 0 and src not in self.addr_to_dev):
                if is_prov:
                    return None, [], None, meta_changed, tuple(removed_orphans)
                # Auto-discover unknown Mesh node in our own network, stripping relay-hop MACs
                eff_mac = adv_mac
                if eff_mac:
                    owner = self.devices_by_mac.get(eff_mac)
                    if owner is not None and owner.pri_address > 0:
                        eff_mac = ""
                auto_did = f"mesh_{src:04x}"
                if kind == "light_hsl_status":
                    inferred_cat = "rgb_light"
                elif kind in ("ctl_status", "ctl_temp_status"):
                    inferred_cat = "cct_light"
                elif kind == "lightness_status":
                    inferred_cat = "light"
                elif kind == "miot_event":
                    inferred_cat = "sensor"
                else:
                    inferred_cat = "switch"
                label = f"Mesh {eff_mac[-5:]}" if eff_mac else f"Mesh 0x{src:04X}"
                dev = self.register_device(
                    MeshDevice(
                        did=auto_did,
                        name=label,
                        mac=eff_mac,
                        pri_address=src,
                        ele_num=1,
                        category=inferred_cat,
                        saved=False,
                        last_seen=now,
                    )
                )
                elem_idx = 0
                meta_changed = True
        else:
            dev, elem_idx = entry
            dev.last_seen = now
            if dev.factory_reset_pending:
                dev.factory_reset_pending = False
                self.topology_version += 1
                meta_changed = True
            if adv_mac and not dev.mac and adv_mac not in self.devices_by_mac:
                dev.mac = adv_mac
                self.devices_by_mac[adv_mac] = dev
                self._registered_spans[dev.did] = (
                    dev.pri_address,
                    max(1, min(16, dev.ele_num)),
                    adv_mac,
                )
                self.topology_version += 1
                meta_changed = True

        dev.seen_addrs.add(src)
        adv_rssi = evt.get("adv_rssi")
        if isinstance(adv_rssi, int) and not isinstance(adv_rssi, bool) and -127 <= adv_rssi <= 0:
            dev.last_rssi = adv_rssi
        bearer_val = evt.get("bearer")
        if bearer_val:
            dev.last_bearer = str(bearer_val)
        proxy_val = evt.get("proxy")
        if proxy_val:
            dev.last_proxy = str(proxy_val)
        props: list[dict] = []
        ev_out: dict | None = None

        def _ensure_learned_rule(
            key: tuple[int, int],
            s_id: int,
            p_id: int,
            fmt: str,
            index: int,
            notify: str,
            name: str,
        ) -> None:
            nonlocal meta_changed
            cur = dev.learned_rules.get(key)
            if (
                cur is not None
                and cur.siid == s_id
                and cur.piid == p_id
                and cur.fmt == fmt
                and cur.index == index
                and cur.notify == notify
                and cur.name == name
            ):
                return
            dev.learned_rules[key] = MeshSpecRule(
                siid=s_id,
                piid=p_id,
                fmt=fmt,
                index=index,
                notify=notify,
                name=name,
            )
            meta_changed = True

        def _apply_sig_prop(
            notify: str,
            default_piid: int,
            fmt: str,
            name: str,
            raw_val: object,
            *,
            alt_notify: str = "",
            is_lightness: bool = False,
            write_value: bool = True,
            preserve_nonzero_index: bool = False,
            has_target: bool = False,
        ) -> None:
            nonlocal meta_changed
            notify_u = notify.upper()
            if not dev.learned_proto:
                dev.learned_proto = "sig"
                meta_changed = True
            rule = self.rules_by_notify.get((dev.pdid, elem_idx, notify_u))
            if rule is None and alt_notify:
                rule = self.rules_by_notify.get((dev.pdid, elem_idx, alt_notify.upper()))
            if rule is not None:
                s_id = rule.siid
                p_id = rule.piid
            elif (sig_target := _single_light_sig_target(dev, notify_u, default_piid)) is not None:
                s_id, p_id = sig_target
                stale_key = (2 + elem_idx, default_piid)
                if stale_key != (s_id, p_id):
                    if stale_key in dev.learned_rules:
                        dev.learned_rules.pop(stale_key, None)
                        meta_changed = True
                    dev.last_values.pop(stale_key, None)
                eff_idx = elem_idx
                if preserve_nonzero_index and elem_idx == 0:
                    cur_rule = dev.learned_rules.get((s_id, p_id))
                    if cur_rule is not None and cur_rule.notify == notify_u and cur_rule.index > 0:
                        eff_idx = cur_rule.index
                _ensure_learned_rule((s_id, p_id), s_id, p_id, fmt, eff_idx, notify_u, name)
            else:
                s_id = 2 + elem_idx
                p_id = default_piid
                eff_idx = elem_idx
                if preserve_nonzero_index and elem_idx == 0:
                    cur_rule = dev.learned_rules.get((s_id, p_id))
                    if cur_rule is not None and cur_rule.notify == notify_u and cur_rule.index > 0:
                        eff_idx = cur_rule.index
                _ensure_learned_rule((s_id, p_id), s_id, p_id, fmt, eff_idx, notify_u, name)
            eff_fmt = rule.fmt if rule is not None else fmt
            if is_lightness:
                raw_int = int(raw_val or 0)  # type: ignore[arg-type]
                pct_scale = False
                if eff_fmt in ("uint8", "") and kind in ("lightness_status", "ctl_status"):
                    lkey = (dev.did, s_id, p_id)
                    now_mono = time.monotonic()
                    tx_rec = self._sig_lightness_u16_tx_ts.get(lkey)
                    recent_u16_tx = tx_rec is not None and (now_mono - tx_rec[0]) <= 15.0
                    if tx_rec is not None and not recent_u16_tx:
                        self._sig_lightness_u16_tx_ts.pop(lkey, None)
                    pct_scale = self._uses_pct_sig_lightness(dev, s_id, p_id)
                    if pct_scale:
                        is_echo_reply = (
                            recent_u16_tx
                            and evt.get("dst") == self.unicast_address
                            and abs(raw_int - tx_rec[1]) <= 1
                        )
                        if (
                            raw_int > 100
                            and not _is_pct_sig_lightness_model(dev.model)
                            and not is_echo_reply
                        ):
                            self._sig_lightness_pct_seen.discard(lkey)
                            self._sig_lightness_u16_seen.add(lkey)
                            if dev.sig_lightness_scale:
                                dev.sig_lightness_scale = ""
                                meta_changed = True
                            pct_scale = False
                            _LOGGER.debug(
                                "Reverted auto-detected 0..100 SIG lightness scale for %s (%s) on %d:%d after raw=%d (src=0x%04X)",
                                dev.did,
                                dev.model,
                                s_id,
                                p_id,
                                raw_int,
                                src,
                            )
                    else:
                        is_echo_reply = (
                            recent_u16_tx
                            and evt.get("dst") == self.unicast_address
                            and abs(raw_int - tx_rec[1]) <= 1
                        )
                        if raw_int > 100:
                            if is_echo_reply:
                                self._sig_lightness_u16_tx_ts[lkey] = (tx_rec[0], tx_rec[1], True)
                            else:
                                self._sig_lightness_u16_seen.add(lkey)
                        elif not has_target and 1 <= raw_int <= 100:
                            if (
                                recent_u16_tx
                                and lkey not in self._sig_lightness_u16_seen
                                and (tx_rec[2] or evt.get("dst") != self.unicast_address)
                            ):
                                self._sig_lightness_u16_tx_ts.pop(lkey, None)
                                self._sig_lightness_u16_seen.discard(lkey)
                                self._sig_lightness_pct_seen.add(lkey)
                                if dev.sig_lightness_scale != "pct":
                                    dev.sig_lightness_scale = "pct"
                                    meta_changed = True
                                pct_scale = True
                                _LOGGER.debug(
                                    "Detected 0..100 SIG lightness scale for %s (%s) on %d:%d after raw=%d (src=0x%04X)",
                                    dev.did,
                                    dev.model,
                                    s_id,
                                    p_id,
                                    raw_int,
                                    src,
                                )
                            else:
                                prev_val = dev.last_values.get((s_id, p_id))
                                has_higher_prev = (
                                    isinstance(prev_val, (int, float))
                                    and not isinstance(prev_val, bool)
                                    and prev_val > 1
                                )
                                if has_higher_prev and (
                                    lkey in self._sig_lightness_u16_seen
                                    or evt.get("dst") != self.unicast_address
                                ):
                                    _LOGGER.debug(
                                        "Ignoring spurious tiny 0x824E/0x8260 lightness=%d (%s) for %s (src=0x%04X dst=0x%04X prev=%r)",
                                        raw_int,
                                        kind,
                                        dev.did,
                                        src,
                                        int(evt.get("dst") or 0),
                                        prev_val,
                                    )
                                    return
                eff_val = _lightness_to_spec(raw_int, eff_fmt, pct_scale=pct_scale)
            else:
                eff_val = raw_val
            if write_value or (s_id, p_id) not in dev.last_values:
                dev.last_values[(s_id, p_id)] = eff_val
            props.append({"did": dev.did, "siid": s_id, "piid": p_id, "value": dev.last_values[(s_id, p_id)], "src": src})

        if kind == "miot_status":
            siid = evt.get("siid")
            piid = evt.get("piid")
            raw_b = evt.get("_raw_data")
            raw = (
                raw_b
                if type(raw_b) is bytes
                else (bytes(raw_b) if isinstance(raw_b, bytearray) else bytes.fromhex(str(evt.get("data_hex") or "")))
            )
            if isinstance(siid, int) and isinstance(piid, int) and raw:
                spec_prop = dev.spec.get_property(siid, piid) if dev.spec is not None else None
                is_primary_spec = spec_prop is None or spec_prop.entity_kind == "primary"
                known_rule = self.rules_by_pdid.get(dev.pdid, {}).get((siid, piid))
                prev_learned = dev.learned_rules.get((siid, piid))
                inferred_fmt = spec_prop.fmt if (spec_prop is not None and spec_prop.fmt) else ""
                if known_rule is None and not inferred_fmt:
                    m_type = evt.get("miot_type")
                    if m_type == MIOT_TYPE_BOOL:
                        inferred_fmt = "bool"
                    elif m_type == MIOT_TYPE_FLOAT:
                        inferred_fmt = "float"
                    elif m_type == MIOT_TYPE_NUMBER and len(raw) == 4:
                        inferred_fmt = (
                            "int32" if (raw[3] & 0x80) and raw != b"\xff\xff\xff\xff" else "uint32"
                        )
                    elif len(raw) == 1:
                        inferred_fmt = (
                            "bool" if (piid == 1 and raw[0] in (0, 1) and dev.category != "curtain") else "uint8"
                        )
                    elif len(raw) == 2:
                        inferred_fmt = "uint16"
                    elif len(raw) == 4:
                        if prev_learned is not None and prev_learned.fmt == "float" and raw == b"\x00\x00\x00\x00":
                            inferred_fmt = "float"
                        elif piid == 1 and dev.category != "curtain" and raw[0] in (0, 1) and raw[1] == 0 and raw[2] == 0 and raw[3] == 0:
                            inferred_fmt = "bool"
                        elif _looks_like_ieee_float(raw):
                            inferred_fmt = "float"
                        else:
                            inferred_fmt = "uint32"
                    else:
                        inferred_fmt = "bool" if (piid == 1 and dev.category != "curtain") else ""
                eff_fmt = known_rule.fmt if known_rule is not None else inferred_fmt
                if not dev.saved and dev.spec is None:
                    if eff_fmt == "float":
                        if dev.category == "switch":
                            dev.category = "sensor"
                            meta_changed = True
                    elif siid == 2 and piid == 4:
                        if dev.category in ("switch", "light", "cct_light"):
                            dev.category = "rgb_light"
                            meta_changed = True
                    elif siid == 2 and piid in (2, 3) and dev.category in ("switch", "light"):
                        dev.category = "cct_light"
                        meta_changed = True
                # Promote device-wide learned_proto='miot' only on primary properties.
                if (
                    is_primary_spec
                    and (
                        (piid == 1 and 2 <= siid <= 9 and dev.learned_proto != "sig")
                        or (not dev.learned_proto and dev.category == "sensor")
                    )
                    and dev.learned_proto != "miot"
                ):
                    dev.learned_proto = "miot"
                    meta_changed = True
                if known_rule is None:
                    _ensure_learned_rule(
                        (siid, piid),
                        siid,
                        piid,
                        inferred_fmt,
                        elem_idx,
                        "C5",
                        spec_prop.name if spec_prop is not None else "",
                    )
                if (
                    not dev.saved
                    and dev.category == "switch"
                    and is_primary_spec
                    and piid == 1
                    and inferred_fmt == "bool"
                    and 2 <= siid <= 9
                    and siid - 1 > dev.ele_num
                ):
                    dev.ele_num = siid - 1
                    meta_changed = True
                val = decode_miot_value(eff_fmt, raw)
                if val is not None:
                    dev.last_values[(siid, piid)] = val
                    props.append({"did": dev.did, "siid": siid, "piid": piid, "value": val, "src": src})
                if (
                    evt.get("indication")
                    and evt.get("dst") == self.unicast_address
                    and 1 <= src <= 0x7FFF
                    and isinstance(evt.get("_raw_params"), (bytes, bytearray))
                ):
                    ack_access = OP_MIOT_INDICATION_ACK + bytes(evt["_raw_params"])
                    self._pending_seg_acks.extend(self.build_network_pdus_for_access(src, ack_access))
        elif kind == "gen_onoff_status":
            if (int(evt.get("remaining_time") or 0) & 0x3F) > 0 and "target_onoff" in evt:
                onoff_val = bool(evt["target_onoff"])
            else:
                onoff_val = bool(evt.get("present_onoff"))
            _apply_sig_prop("8204", 1, "bool", "on", onoff_val)
        elif kind == "lightness_status":
            if not dev.saved and dev.category == "switch":
                dev.category = "light"
                meta_changed = True
            has_target = (int(evt.get("remaining_time") or 0) & 0x3F) > 0 and "target_lightness" in evt
            eff_l = evt["target_lightness"] if has_target else evt.get("present_lightness")
            _apply_sig_prop("824E", 2, "uint8", "brightness", eff_l, is_lightness=True, has_target=has_target)
        elif kind == "ctl_temp_status":
            if not dev.saved and dev.category in ("switch", "light"):
                dev.category = "cct_light"
                meta_changed = True
            has_target = (int(evt.get("remaining_time") or 0) & 0x3F) > 0 and "target_temperature" in evt
            eff_ct = int((evt["target_temperature"] if has_target else evt.get("present_temperature")) or 0)
            _apply_sig_prop("8266", 3, "uint16", "color_temp", eff_ct)
        elif kind == "ctl_status":
            if not dev.saved and dev.category in ("switch", "light"):
                dev.category = "cct_light"
                meta_changed = True
            has_rem = (int(evt.get("remaining_time") or 0) & 0x3F) > 0
            eff_l = evt["target_lightness"] if (has_rem and "target_lightness" in evt) else evt.get("present_lightness")
            eff_ct = int((evt["target_temperature"] if (has_rem and "target_temperature" in evt) else evt.get("present_temperature")) or 0)
            _apply_sig_prop(
                "824E",
                2,
                "uint8",
                "brightness",
                eff_l,
                is_lightness=True,
                has_target=has_rem and "target_lightness" in evt,
            )
            _apply_sig_prop(
                "8266",
                3,
                "uint16",
                "color_temp",
                eff_ct,
                alt_notify="8260",
                preserve_nonzero_index=True,
            )
        elif kind == "light_hsl_status":
            if not dev.saved and dev.category in ("switch", "light", "cct_light"):
                dev.category = "rgb_light"
                meta_changed = True
            present_l = int(evt.get("present_lightness") or 0)
            _apply_sig_prop("824E", 2, "uint8", "brightness", present_l, is_lightness=True)
            _apply_sig_prop(
                "8278",
                4,
                "uint32",
                "color",
                int(evt.get("rgb24") or 0),
                write_value=present_l > 0,
            )
        elif kind == "gen_level_status":
            _apply_sig_prop("8208", 2, "int16", "level", int(evt.get("present_level") or 0))
        elif kind == "miot_event":
            siid = evt.get("siid")
            eiid = evt.get("eiid")
            if isinstance(siid, int) and isinstance(eiid, int):
                dhex = str(evt.get("data_hex") or "")
                spec_ev = dev.spec.get_event(siid, eiid) if dev.spec is not None else None
                if spec_ev is not None:
                    dev.last_event = spec_ev.name + (f" ({dhex})" if dhex else "")
                else:
                    dev.last_event = f"{siid}:{eiid}" + (f"({dhex})" if dhex else "")
                ev_out = {
                    "did": dev.did,
                    "src": src,
                    "siid": siid,
                    "eiid": eiid,
                    "data_hex": dhex,
                }
                if spec_ev is not None:
                    ev_out["event_slug"] = spec_ev.slug
                    ev_out["event_name"] = spec_ev.name
                    ev_out["service_type"] = spec_ev.service_type
        if not dev.saved and not self.is_provisioner_address(src):
            self._record_unknown_source(src, dev, kind, props, now)
        return dev, props, ev_out, meta_changed, tuple(removed_orphans)
    def _record_unknown_source(
        self,
        src: int,
        dev: MeshDevice,
        kind: str,
        props: list[dict],
        now: float,
    ) -> None:
        """Record an unmapped or unsaved non-provisioner source hit for onboarding clustering."""
        prev = self.recent_unknown_sources.get(src)
        siids: set[int] = set(prev["siids"]) if prev is not None else set()
        for p in props:
            if p.get("piid") == 1 and isinstance(p.get("siid"), int):
                siids.add(int(p["siid"]))
        saw_miot = (prev is not None and prev["saw_miot"]) or kind == "miot_status" or dev.learned_proto == "miot"
        saw_sig = (
            (prev is not None and prev["saw_sig"])
            or kind in ("gen_onoff_status", "gen_level_status", "lightness_status", "ctl_status", "ctl_temp_status", "light_hsl_status")
            or dev.learned_proto == "sig"
        )
        summary = ", ".join(f"{p['siid']}:{p['piid']}={p['value']}" for p in props) if props else kind
        self.recent_unknown_sources[src] = {
            "src": src,
            "ts": now,
            "mac": dev.mac or (prev["mac"] if prev is not None else ""),
            "kind": kind,
            "category": dev.category,
            "siids": siids,
            "saw_miot": saw_miot,
            "saw_sig": saw_sig,
            "rssi": dev.last_rssi,
            "bearer": dev.last_bearer,
            "proxy": dev.last_proxy,
            "did": dev.did,
            "summary": summary,
        }
        self.recent_unknown_sources.move_to_end(src)
        while len(self.recent_unknown_sources) > _UNKNOWN_SOURCES_MAX:
            self.recent_unknown_sources.popitem(last=False)
