from __future__ import annotations

if not globals().get('__load_split_active__'):
    from . import handlers as _hm
    globals().update({k: v for k, v in _hm.__dict__.items() if not k.startswith('__')})

def _dispatch_web_post(self, app, loop) -> None:
    if not self._check_mutation_security():
        return
    path = _normalize_req_path(self.path)
    if path == "/api/auth/session":
        try:
            body = self._read_json()
            tok = str(body.get("token") or "").strip() or self._extract_presented_token()
            if not tok or not hmac.compare_digest(tok, self.server.auth_token):  # type: ignore[attr-defined]
                self._send_json(401, {"error": "invalid credentials"})
                return
            sess_id = self.server.create_session()  # type: ignore[attr-defined]
            self._send_json(
                200,
                {"ok": True},
                extra_headers={
                    "Set-Cookie": f"{_SESSION_COOKIE_NAME}={sess_id}; Path=/; HttpOnly; SameSite=Strict"
                },
            )
        except (TimeoutError, socket.timeout):
            self.close_connection = True
            self._send_json(408, {"error": "request timeout"})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except Exception as exc:
            self._send_json(400, {"error": str(exc)})
        return
    if path.startswith("/api/") and not self._require_auth():
        return
    try:
        body = self._read_json()
        if path == "/api/proxies":
            def _upsert_proxy() -> dict:
                return app.store.upsert_proxy(
                    str(body.get("host") or ""),
                    _parse_int_field(body.get("port"), 6053) or 6053,
                    noise_psk=str(body.get("noise_psk") or ""),
                    name=str(body.get("name") or ""),
                    enabled=bool(body.get("enabled", True)),
                    room=str(body["room"]) if "room" in body else None,
                )

            entry = _call_in_loop(loop, _upsert_proxy)
            _run_coro_sync(loop, app.reload_proxies())
            self._send_json(
                200,
                {"ok": True, "host": entry["host"], "port": entry["port"], "room": entry.get("room", "")},
            )
            return
        if path == "/api/discovery/options":
            def _update_disc_opts() -> dict:
                opts = app.store.set_discovery_options(
                    auto_assign_room=(
                        _parse_bool(body["auto_assign_room"])
                        if "auto_assign_room" in body
                        else None
                    ),
                    auto_discover_ble=(
                        _parse_bool(body["auto_discover_ble"])
                        if "auto_discover_ble" in body
                        else None
                    ),
                    auto_self_heal=(
                        _parse_bool(body["auto_self_heal"])
                        if "auto_self_heal" in body
                        else None
                    ),
                )
                if opts.get("auto_self_heal"):
                    app._ensure_self_heal_watchdog()
                assigned = 0
                if _parse_bool(body.get("run_assign", False), default=False):
                    assigned = app.auto_assign_rooms()
                app.bump_rev()
                return {"ok": True, **opts, "assigned_rooms": assigned}

            self._send_json(200, _call_in_loop(loop, _update_disc_opts))
            return
        if path == "/api/mesh/self-heal":
            heal_res = _invoke_app_method(
                loop,
                app.async_run_self_heal,
                target_mac=str(body.get("mac") or ""),
                pb_gatt=_parse_bool(body.get("pb_gatt", False), default=False),
                force=True,
                timeout=25.0,
            )
            self._send_json(200, dict(heal_res))
            return
        if path == "/api/mesh/gateways":
            gw_entry = _call_in_loop(
                loop,
                lambda: app.upsert_mesh_gateway(
                    str(body.get("ip") or body.get("host") or ""),
                    str(body.get("token") or ""),
                    name=str(body.get("name") or ""),
                    did=str(body.get("did") or ""),
                    model=str(body.get("model") or ""),
                    enabled=_parse_bool(body.get("enabled", True), default=True),
                ),
            )
            self._send_json(200, {"ok": True, "gateway": gw_entry})
            return
        if path == "/api/proxies/test-tx":
            proxy_key = str(body.get("proxy_key") or "").strip()
            target_did = str(body.get("target_did") or "").strip()
            test_fn = getattr(app, "run_proxy_tx_test", None)
            if callable(test_fn):
                res = _invoke_app_method(loop, test_fn, proxy_key=proxy_key, target_did=target_did, timeout=20.0)
            else:
                res = _run_coro_sync(
                    loop,
                    app.pool.run_tx_self_test(proxy_key=proxy_key, target_did=target_did),
                    timeout=20.0,
                )
            self._send_json(200, dict(res))
            return
        if path == "/api/deploy/esphome-yaml":
            res = deploy_gen.generate_esphome_adv_yaml(
                board_profile=str(body.get("board_profile") or "esp32dev"),
                node_name=str(body.get("node_name") or "xiaomi-mesh-adv-proxy"),
                friendly_name=str(body.get("friendly_name") or "Xiaomi Mesh ADV Proxy"),
                mode=str(body.get("mode") or "full"),
                source_mode=str(body.get("source_mode") or "github"),
                api_syntax=str(body.get("api_syntax") or "actions"),
                wifi_ssid=str(body.get("wifi_ssid") or ""),
                wifi_password=str(body.get("wifi_password") or ""),
                api_key=str(body.get("api_key") or ""),
                ota_password=str(body.get("ota_password") or ""),
                tx_duration_ms=_parse_int_field(body.get("tx_duration_ms"), 120),
                repeat_count=_parse_int_field(body.get("repeat_count"), 1),
                active_scan=_parse_bool(body.get("active_scan", True), default=True),
            )
            self._send_json(200, res)
            return
        if path == "/api/deploy/docker-proxy":
            res = deploy_gen.generate_docker_proxy_compose(
                proxy_name=str(body.get("proxy_name") or "N1-BLE-Proxy"),
                adapter=str(body.get("adapter") or "hci0"),
                port=_parse_int_field(body.get("port"), 6053),
                psk=str(body.get("psk") or ""),
                tx_duration_ms=_parse_int_field(body.get("tx_duration_ms"), 120),
                image=str(body.get("image") or "ghcr.io/elvin-li/esphome-xiaomi-mesh:ble"),
            )
            self._send_json(200, res)
            return
        if path == "/api/deploy/xiaomi_mesh_adv.zip":
            zip_bytes = self._build_adv_zip(body, allow_secrets=True)
            self._send_bytes(
                200,
                "application/zip",
                zip_bytes,
                compress=False,
                extra_headers={"Content-Disposition": 'attachment; filename="xiaomi_mesh_adv.zip"'},
            )
            return
        if path == "/api/devices/batch-save":
            raw_mesh = body.get("mesh_dids")
            raw_mb = body.get("mibeacon_macs")
            mesh_dids = [str(x).strip() for x in raw_mesh if str(x).strip()] if isinstance(raw_mesh, list) else []
            mibeacon_macs = [str(x).strip() for x in raw_mb if str(x).strip()] if isinstance(raw_mb, list) else []
            batch_fn = getattr(app, "batch_save_discovered", None)
            if not callable(batch_fn):
                raise ValueError("batch_save_discovered is not available")
            res = _invoke_app_method(
                loop,
                batch_fn,
                mesh_dids=mesh_dids,
                mibeacon_macs=mibeacon_macs,
                timeout=20.0,
            )
            self._send_json(200, {"ok": True, **dict(res)})
            return
        if path == "/api/local_ble":
            enabled = _parse_bool(body.get("enabled", True), default=True)
            adapter = str(body.get("adapter") or "").strip()
            lb_state = _run_coro_sync(
                loop,
                app.apply_local_ble_config(enabled=enabled, adapter=adapter, persist=True),
                timeout=12.0,
            )
            self._send_json(200, {"ok": True, "local_ble": lb_state})
            return
        if path == "/api/cloud/qr/start":
            region = str(body.get("region") or "cn").strip().lower()
            home_id = str(body.get("home_id") or "").strip()
            res = _run_coro_sync(
                loop,
                app.start_cloud_qr(region, home_id=home_id or None),
                timeout=20.0,
            )
            self._send_json(200, {"ok": True, **res})
            return
        if path == "/api/cloud/qr/poll":
            fid = str(body.get("flow_id") or "").strip()
            res = _run_coro_sync(loop, app.poll_cloud_qr(fid, poll_timeout=2.5), timeout=30.0)
            self._send_json(200, {"ok": True, **res})
            return
        if path == "/api/cloud/qr/cancel":
            fid = str(body.get("flow_id") or "").strip()
            if fid:
                app.cloud_qr.cancel_session(fid)
            self._send_json(200, {"ok": True})
            return
        if path == "/api/mesh/keys":
            def _update_keys() -> dict:
                cur = dict(app.store.config["mesh"])
                nk = str(body.get("net_key") or "").strip() or str(cur.get("net_key") or "")
                ak = str(body.get("app_key") or "").strip() or str(cur.get("app_key") or "")
                if not nk or not ak:
                    raise ValueError("net_key 和 app_key 均不能为空")
                iv = _parse_int_field(body.get("iv_index"), _parse_int_field(cur.get("iv_index"), 0))
                uni_raw = body.get("unicast_address", cur.get("unicast_address", 1))
                uni = parse_address(uni_raw)
                app.store.import_bundle({"net_key": nk, "app_key": ak, "iv_index": iv, "unicast_address": uni})
                ok = app.reload_mesh_config(force_mqtt=True)
                if not ok:
                    raise ValueError(app.mesh.last_error or "invalid mesh keys")
                return {"ok": True, "network_id": app.mesh.network_id.hex()}

            self._send_json(200, _call_in_loop(loop, _update_keys))
            return
        if path == "/api/mesh/rotate-addr":
            def _rotate() -> dict:
                new_addr = app.store.rotate_controller_address(
                    body.get("unicast_address"),
                    extra_used=set(app.mesh.addr_to_dev.keys()),
                )
                app.reload_mesh_config()
                return {
                    "ok": True,
                    "unicast_address": new_addr,
                    "unicast_address_hex": f"0x{new_addr:04X}",
                    "seq": app.mesh.seq,
                }

            self._send_json(200, _call_in_loop(loop, _rotate))
            return
        if path == "/api/mesh/generate":
            force = bool(body.get("force", False))

            def _gen() -> dict:
                keys = app.store.generate_offline_mesh(force=force)
                app.reload_mesh_config(force_mqtt=True)
                return {
                    "ok": True,
                    "backed_up": True,
                    "network_id": app.mesh.network_id.hex(),
                    "net_key": keys["net_key"],
                    "app_key": keys["app_key"],
                    "iv_index": keys["iv_index"],
                    "unicast_address": keys["unicast_address"],
                }

            self._send_json(200, _call_in_loop(loop, _gen))
            return
        if path == "/api/export":
            inc = bool(body.get("include_secrets", False))
            bundle = _call_in_loop(loop, lambda: app.store.export_bundle(include_secrets=inc))
            self._send_json(200, {"ok": True, "bundle": bundle})
            return
        if path == "/api/import":
            def _do_import() -> list[str]:
                parsed = app.store.import_bundle(body)
                app.reload_mesh_config(force_mqtt=True)
                return list(parsed.keys())

            imported = _call_in_loop(loop, _do_import)
            self._send_json(200, {"ok": True, "imported": imported})
            return
        if path == "/api/mesh/devices":
            def _upsert_dev() -> dict:
                rec = app.store.upsert_mesh_device(body)
                app.reload_mesh_config(force_mqtt=True)
                safe_rec = {k: v for k, v in rec.items() if k != "dev_key"}
                safe_rec["has_dev_key"] = bool(rec.get("dev_key"))
                safe_rec["is_group"] = is_group_address(int(rec.get("pri_address") or 0))
                return safe_rec

            self._send_json(200, {"ok": True, "device": _call_in_loop(loop, _upsert_dev)})
            return
        if path == "/api/mesh/control":
            did = str(body.get("did") or "").strip()
            siid = _parse_int_field(body.get("siid"), 2)
            piid = _parse_int_field(body.get("piid"), 1)
            raw_val = body.get("value")

            def _resolve_ctrl_val() -> object:
                val_out = raw_val
                dev_ctrl = app.mesh.devices_by_did.get(did)
                if (
                    dev_ctrl is not None
                    and dev_ctrl.spec is not None
                    and isinstance(val_out, (int, float))
                    and not isinstance(val_out, bool)
                ):
                    sprop = dev_ctrl.spec.get_property(siid, piid)
                    if sprop is not None and sprop.entity_kind == "number" and sprop.scale != 1.0:
                        val_out = sprop.to_wire_value(float(val_out))
                return val_out

            val = _call_in_loop(loop, _resolve_ctrl_val)
            res = _run_coro_sync(loop, app.send_mesh_property_detailed(did, siid, piid, val))
            self._send_json(200, {"ok": True, **res})
            return
        if path == "/api/mesh/group":
            raw_gaddr = body.get("group_address")
            if raw_gaddr is None:
                raw_gaddr = body.get("group_addr")
            if raw_gaddr is None:
                raw_gaddr = body.get("address")
            if raw_gaddr is None or (isinstance(raw_gaddr, str) and not raw_gaddr.strip()):
                raise ValueError("group_address is required (0xC000..0xFEFF)")
            group_addr = parse_address(raw_gaddr)
            siid = _parse_int_field(body.get("siid"), 2)
            piid = _parse_int_field(body.get("piid"), 1)
            val = body.get("value", True)
            raw_props = body.get("props")
            props: list[tuple[int, int, object]] | None = None
            if isinstance(raw_props, list):
                props = [
                    (_parse_int_field(item[0], 0), _parse_int_field(item[1], 0), item[2])
                    for item in raw_props
                    if isinstance(item, (list, tuple)) and len(item) >= 3
                ]
            onoff_raw = body.get("onoff") if "onoff" in body else body.get("on")
            onoff: bool | None = None
            if onoff_raw is not None:
                if isinstance(onoff_raw, bool):
                    onoff = onoff_raw
                elif isinstance(onoff_raw, str):
                    s_on = onoff_raw.strip().lower()
                    if s_on in ("true", "1", "on", "yes"):
                        onoff = True
                    elif s_on in ("false", "0", "off", "no"):
                        onoff = False
                    else:
                        raise ValueError(f"invalid boolean value for on/onoff: {onoff_raw!r}")
                else:
                    onoff = bool(onoff_raw)
            raw_bri = body.get("brightness_pct")
            bri_pct = None if raw_bri is None or isinstance(raw_bri, bool) else _parse_int_field(raw_bri, 0)
            raw_ct = body.get("color_temp_k")
            ct_k = None if raw_ct is None or isinstance(raw_ct, bool) else _parse_int_field(raw_ct, 0)
            raw_rgb = body.get("rgb_color")
            rgb_color: tuple[int, int, int] | None = None
            if raw_rgb is not None:
                if isinstance(raw_rgb, str):
                    hex_s = raw_rgb.strip().lstrip("#")
                    if len(hex_s) != 6:
                        raise ValueError("rgb_color hex string must be #RRGGBB")
                    rgb_color = (int(hex_s[0:2], 16), int(hex_s[2:4], 16), int(hex_s[4:6], 16))
                elif isinstance(raw_rgb, (list, tuple)) and len(raw_rgb) == 3:
                    vals = []
                    for ch in raw_rgb:
                        if isinstance(ch, bool):
                            raise ValueError("rgb_color channels must be integers 0..255")
                        iv = int(ch)
                        if not (0 <= iv <= 255):
                            raise ValueError("rgb_color channels must be in 0..255")
                        vals.append(iv)
                    rgb_color = (vals[0], vals[1], vals[2])
                else:
                    raise ValueError("rgb_color must be [r, g, b] or #RRGGBB")
            res = _run_coro_sync(
                loop,
                app.async_send_group_command(
                    group_addr,
                    siid=siid,
                    piid=piid,
                    value=val,
                    props=props,
                    onoff=onoff,
                    brightness_pct=bri_pct,
                    color_temp_k=ct_k,
                    rgb_color=rgb_color,
                ),
            )
            self._send_json(200, {"ok": True, **res})
            return
        if path == "/api/mesh/learn/start":
            dur = float(body.get("duration_s", 45.0))
            tdid = str(body.get("target_did") or "")
            learn = _call_in_loop(loop, lambda: app.start_learn_mode(duration_s=dur, target_did=tdid))
            self._send_json(200, {"ok": True, "learn": learn})
            return
        if path == "/api/mesh/learn/stop":
            learn = _call_in_loop(loop, app.stop_learn_mode)
            self._send_json(200, {"ok": True, "learn": learn})
            return
        if path == "/api/mesh/spec/sync":
            cnt = _run_coro_sync(loop, app.sync_missing_specs(), timeout=30.0)
            self._send_json(200, {"ok": True, "resolved": int(cnt)})
            return
        if path == "/api/mesh/query":
            did = str(body.get("did") or "").strip()
            if did:
                ok = _run_coro_sync(loop, app.query_device_state(did))
                self._send_json(200, {"ok": True, "queried": 1 if ok else 0})
            else:
                cnt = _run_coro_sync(loop, app.query_all_devices(), timeout=20.0)
                self._send_json(200, {"ok": True, "queried": int(cnt)})
            return
        if path == "/api/mesh/provision":
            res = _run_coro_sync(
                loop,
                app.provision_sig_device(
                    str(body.get("mac") or ""),
                    name=str(body.get("name") or ""),
                    pri_address=body.get("pri_address"),
                    category=str(body.get("category") or "switch"),
                    proxy_key=str(body.get("proxy_key") or ""),
                    auto_configure=bool(body.get("auto_configure", True)),
                ),
                timeout=45.0,
            )
            self._send_json(200, res)
            return
        if path == "/api/mesh/configure":
            did = str(body.get("did") or "").strip()
            res = _run_coro_sync(loop, app.configure_device_models(did), timeout=30.0)
            self._send_json(200, res)
            return
        if path == "/api/mibeacon/devices":
            def _upsert_mb() -> dict:
                res = app.store.upsert_mibeacon_device(
                    str(body.get("mac") or ""),
                    name=str(body.get("name") or ""),
                    beaconkey=str(body.get("beaconkey") or ""),
                    model=str(body.get("model") or ""),
                    room=str(body["room"]) if "room" in body else None,
                )
                if "room" in body:
                    app._republish_all_mqtt()
                app.bump_rev()
                return res

            rec = _call_in_loop(loop, _upsert_mb)
            self._send_json(200, {"ok": True, "mac": rec["mac"], "room": rec.get("room", "")})
            return
        if path == "/api/mqtt":
            _call_in_loop(loop, lambda: app.update_mqtt_config(body))
            self._send_json(200, {"ok": True})
            return
        self._send_json(404, {"error": "not found"})
    except (TimeoutError, socket.timeout):
        self.close_connection = True
        self._send_json(408, {"error": "request timeout"})
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        self.close_connection = True
    except Exception as exc:
        self._send_json(400, {"error": str(exc)})
