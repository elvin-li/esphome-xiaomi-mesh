from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.bridge', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _HaMqttBridgeSplitMixin3:
    __slots__ = ()

    def _publish_mesh_state_locked(self, dev: MeshDevice, siid: int, piid: int, value: object) -> None:
        if not self._cfg.get("enabled") or not dev.saved or dev.pri_address <= 0:
            return
        self._register_mesh_device_locked(dev, force=False)
        node = node_id_for_did(dev.did)
        disc_prefix, topic_prefix, avail_topic = self._topic_prefixes_locked()

        if dev.category == "climate":
            clspecs = self._node_climate_specs.get(node) or climate_specs_for_dev(dev)
            for idx, cl in enumerate(clspecs):
                sfx = "" if idx == 0 else f"_s{cl['siid']}"
                if (
                    cl["current_temp_piid"] is not None
                    and siid == (cl["current_temp_siid"] or cl["siid"])
                    and piid == cl["current_temp_piid"]
                ):
                    self._enqueue_state_locked(
                        f"{topic_prefix}/mesh/{node}/climate_cur_temp{sfx}/state",
                        str(value).encode("utf-8"),
                        retain=True,
                    )
                if (
                    cl["fan_piid"] is not None
                    and siid == (cl.get("fan_siid") or cl["siid"])
                    and piid == cl["fan_piid"]
                ):
                    f_lbl = lookup_label_for_val(cl["fan_modes"], value)
                    if f_lbl is not None:
                        self._enqueue_state_locked(
                            f"{topic_prefix}/mesh/{node}/climate_fan{sfx}/state",
                            f_lbl.encode("utf-8"),
                            retain=True,
                        )

        if dev.spec is not None:
            sprop = dev.spec.get_property(siid, piid)
            if sprop is not None and sprop.entity_kind and sprop.entity_kind != "primary":
                st_topic = f"{topic_prefix}/mesh/{node}/p_{siid}_{piid}/state"
                if sprop.entity_kind in ("switch", "binary_sensor"):
                    raw_val = b"ON" if bool(value) else b"OFF"
                elif sprop.value_list:
                    lbl = sprop.label_for_value(value)
                    if lbl is None:
                        return
                    raw_val = lbl.encode("utf-8")
                else:
                    scaled_val = sprop.apply_scale(value)
                    if (
                        sprop.entity_kind == "sensor"
                        and self._telemetry_gate is not None
                        and sprop.device_class
                        and isinstance(scaled_val, (int, float))
                        and not isinstance(scaled_val, bool)
                        and math.isfinite(float(scaled_val))
                        and not self._telemetry_gate.should_emit(
                            st_topic, str(sprop.device_class).lower(), float(scaled_val), time.monotonic()
                        )
                    ):
                        return
                    raw_val = str(scaled_val).encode("utf-8")
                self._enqueue_state_locked(st_topic, raw_val, retain=True)
                return

        if dev.category in ("light", "dimmer", "cct_light", "rgb_light"):
            lspecs = self._node_light_specs.get(node) or light_specs_for_dev(dev)
            matched = [(idx, ls) for idx, ls in enumerate(lspecs) if ls["siid"] == siid]
            if not matched and siid == 2 and lspecs:
                matched = [(0, lspecs[0])]
            for idx, ls in matched:
                ls_siid = int(ls["siid"])
                _bri_lo, bri_hi = ls["brightness_range"]
                ct_lo, ct_hi = ls["color_temp_range"]
                on_piid = ls["on_piid"] if ls["on_piid"] is not None else 1
                bri_piid = ls["brightness_piid"]
                ct_piid = ls["color_temp_piid"]
                col_piid = ls["color_piid"]
                mode_piid = ls["mode_piid"]

                c_mode = "brightness"
                if ct_piid is not None and (
                    (ls_siid, ct_piid) in dev.last_values or dev.category == "cct_light" or col_piid is None
                ):
                    c_mode = "color_temp"
                elif col_piid is not None:
                    c_mode = "rgb"
                if col_piid is not None and (piid == col_piid or dev.category == "rgb_light"):
                    c_mode = "rgb"
                elif ct_piid is not None and piid == ct_piid:
                    c_mode = "color_temp"

                state_doc: dict[str, object] = {
                    "state": "ON" if bool(dev.last_values.get((ls_siid, on_piid), True)) else "OFF",
                    "color_mode": c_mode,
                }
                if bri_piid is not None and (ls_siid, bri_piid) in dev.last_values:
                    with contextlib.suppress(ValueError, TypeError):
                        mqtt_bri_range = tuple(ls.get("brightness_range") or (1, bri_hi))
                        eff_bri_range = tuple(ls.get("effective_brightness_range") or mqtt_bri_range)
                        state_doc["brightness"] = rescale_mqtt_brightness(
                            float(dev.last_values[(ls_siid, bri_piid)]),  # type: ignore[arg-type]
                            eff_bri_range,  # type: ignore[arg-type]
                            mqtt_bri_range,  # type: ignore[arg-type]
                        )
                if ct_piid is not None and (ls_siid, ct_piid) in dev.last_values:
                    with contextlib.suppress(ValueError, TypeError):
                        state_doc["color_temp"] = max(
                            ct_lo,
                            min(ct_hi, round(float(dev.last_values[(ls_siid, ct_piid)]))),  # type: ignore[arg-type]
                        )
                if col_piid is not None and (ls_siid, col_piid) in dev.last_values:
                    with contextlib.suppress(ValueError, TypeError):
                        u32 = int(dev.last_values[(ls_siid, col_piid)]) & 0xFFFFFF  # type: ignore[arg-type]
                        state_doc["color"] = {
                            "r": (u32 >> 16) & 0xFF,
                            "g": (u32 >> 8) & 0xFF,
                            "b": u32 & 0xFF,
                        }
                if mode_piid is not None and ls["effects"] and (ls_siid, mode_piid) in dev.last_values:
                    eff_lbl = lookup_label_for_val(ls["effects"], dev.last_values[(ls_siid, mode_piid)])
                    if eff_lbl is not None:
                        state_doc["effect"] = eff_lbl
                st_sub = "state" if idx == 0 else f"light_s{ls_siid}/state"
                self._enqueue_state_locked(
                    f"{topic_prefix}/mesh/{node}/{st_sub}",
                    json.dumps(state_doc, separators=(",", ":")).encode("utf-8"),
                    retain=True,
                )
            return

        if dev.category == "curtain":
            cspecs = self._node_curtain_specs.get(node) or curtain_specs_for_dev(dev)
            for idx, cspec in enumerate(cspecs):
                if siid != int(cspec["siid"]):
                    continue
                cmd_sub = "cover" if idx == 0 else f"cover_s{cspec['siid']}"
                cur_piid = cspec["current_position_piid"]
                tgt_piid = cspec["target_position_piid"]
                st_piid = cspec["status_piid"]
                if piid is not None and piid in (cur_piid, tgt_piid):
                    with contextlib.suppress(ValueError, TypeError):
                        pos = max(0, min(100, round(float(value))))  # type: ignore[arg-type]
                        self._enqueue_state_locked(
                            f"{topic_prefix}/mesh/{node}/{cmd_sub}/position",
                            str(pos).encode("utf-8"),
                            retain=True,
                        )
                elif st_piid is not None and piid == st_piid:
                    with contextlib.suppress(ValueError, TypeError):
                        st_val = int(value)  # type: ignore[arg-type]
                        if st_val == cspec["opening_val"]:
                            self._enqueue_state_locked(
                                f"{topic_prefix}/mesh/{node}/{cmd_sub}/state", b"opening", retain=True
                            )
                        elif st_val == cspec["closing_val"]:
                            self._enqueue_state_locked(
                                f"{topic_prefix}/mesh/{node}/{cmd_sub}/state", b"closing", retain=True
                            )
                        elif st_val == cspec["stopped_val"]:
                            self._enqueue_state_locked(
                                f"{topic_prefix}/mesh/{node}/{cmd_sub}/state", b"stopped", retain=True
                            )
            return

        if dev.category == "climate":
            clspecs = self._node_climate_specs.get(node) or climate_specs_for_dev(dev)
            for idx, cl in enumerate(clspecs):
                cl_siid = int(cl["siid"])
                if siid != cl_siid:
                    continue
                sfx = "" if idx == 0 else f"_s{cl_siid}"
                on_piid = cl["on_piid"]
                mode_piid = cl["mode_piid"]
                if on_piid is not None and piid == on_piid:
                    is_on = bool(value)
                    self._node_climate_on[(node, cl_siid)] = is_on
                    if not is_on:
                        self._enqueue_state_locked(
                            f"{topic_prefix}/mesh/{node}/climate_mode{sfx}/state", b"off", retain=True
                        )
                    elif mode_piid is not None and (cl_siid, mode_piid) in dev.last_values:
                        m_lbl = lookup_label_for_val(cl["hvac_modes"], dev.last_values[(cl_siid, mode_piid)])
                        if m_lbl is not None:
                            self._enqueue_state_locked(
                                f"{topic_prefix}/mesh/{node}/climate_mode{sfx}/state",
                                m_lbl.encode("utf-8"),
                                retain=True,
                            )
                elif mode_piid is not None and piid == mode_piid and self._node_climate_on.get((node, cl_siid)) is not False:
                    m_lbl = lookup_label_for_val(cl["hvac_modes"], value)
                    if m_lbl is not None:
                        self._enqueue_state_locked(
                            f"{topic_prefix}/mesh/{node}/climate_mode{sfx}/state",
                            m_lbl.encode("utf-8"),
                            retain=True,
                        )
                elif cl["target_temp_piid"] is not None and piid == cl["target_temp_piid"]:
                    self._enqueue_state_locked(
                        f"{topic_prefix}/mesh/{node}/climate_temp{sfx}/state",
                        str(value).encode("utf-8"),
                        retain=True,
                    )
            return

        if dev.category == "sensor":
            if siid == 2 and piid == 1:
                payload = b"ON" if bool(value) else b"OFF"
                self._enqueue_state_locked(f"{topic_prefix}/mesh/{node}/occupancy", payload, retain=True)
                return
            ent_key = f"prop_{siid}_{piid}"
            state_topic = f"{topic_prefix}/mesh/{node}/{ent_key}"
            if (node, ent_key) not in self._discovered:
                cfg_topic = f"{disc_prefix}/sensor/{node}/{ent_key}/config"
                meta: dict[str, object] = {}
                label = f"Prop {siid}:{piid}"
                if siid == 3 and piid == 1 and isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 100:
                    label = "Battery"
                    meta = {"device_class": "battery", "unit_of_measurement": "%", "state_class": "measurement"}
                elif isinstance(value, (int, float)) and not isinstance(value, bool):
                    meta = {"state_class": "measurement"}
                doc = base_discovery_doc(
                    name=f"{dev.name or dev.did} {label}",
                    unique_id=f"{node}_{ent_key}",
                    state_topic=state_topic,
                    avail_topic=avail_topic,
                    device_obj=mesh_device_obj(node, dev),
                    **meta,
                )
                self._queue_discovery_locked((node, ent_key), cfg_topic, doc)
            self._enqueue_state_locked(state_topic, str(value).encode("utf-8"), retain=True)
            return

        if piid == 1 and siid in dev.switch_siids():
            payload = b"ON" if bool(value) else b"OFF"
            self._enqueue_state_locked(f"{topic_prefix}/mesh/{node}/ch{siid}/state", payload, retain=True)
    def publish_mesh_event(
        self,
        dev: MeshDevice,
        siid: int,
        eiid: int,
        data_hex: str = "",
        *,
        label: str = "",
        event_slug: str = "",
    ) -> None:
        """Publish a Mesh MIoT event (`0xC8`/`0xCB`, e.g. presence approach/away or wireless switch click)."""
        with self._lock:
            if not self._cfg.get("enabled") or not dev.saved or dev.pri_address <= 0:
                return
            self._register_mesh_device_locked(dev, force=False)
            node = node_id_for_did(dev.did)
            disc_prefix, topic_prefix, avail_topic = self._topic_prefixes_locked()
            state_topic = f"{topic_prefix}/mesh/{node}/event"
            if (node, "mesh_event") not in self._discovered:
                cfg_topic = f"{disc_prefix}/sensor/{node}/event/config"
                doc = base_discovery_doc(
                    name=f"{dev.name or dev.did} Event",
                    unique_id=f"{node}_event",
                    state_topic=state_topic,
                    avail_topic=avail_topic,
                    device_obj=mesh_device_obj(node, dev),
                    icon="mdi:gesture-tap-button",
                    force_update=True,
                )
                self._queue_discovery_locked((node, "mesh_event"), cfg_topic, doc)
            if label:
                val = f"{label} ({data_hex})" if data_hex else label
            else:
                val = f"{siid}:{eiid}:{data_hex}" if data_hex else f"{siid}:{eiid}"
            self._enqueue_state_locked(state_topic, val.encode("utf-8"), retain=False)
            if event_slug and (node, f"ev_{siid}") in self._discovered:
                ev_payload = json.dumps(
                    {
                        "event_type": event_slug,
                        "siid": siid,
                        "eiid": eiid,
                        "data_hex": data_hex,
                    },
                    separators=(",", ":"),
                ).encode("utf-8")
                self._enqueue_state_locked(f"{topic_prefix}/mesh/{node}/ev_{siid}", ev_payload, retain=False)
            self._wake_loop()
    @staticmethod
    def _resolve_channel_spec(
        specs: list[dict[str, Any]],
        sub: str,
        base_prefix: str,
    ) -> dict[str, Any] | None:
        if sub == base_prefix:
            return specs[0] if specs else None
        pfx = f"{base_prefix}_s"
        if sub.startswith(pfx):
            try:
                target_siid = int(sub[len(pfx) :])
            except ValueError:
                return None
            return next((s for s in specs if int(s["siid"]) == target_siid), None)
        return None
    @staticmethod
    def _resolve_light_spec(specs: list[dict[str, Any]], siid_hint: int | None = None) -> dict[str, Any]:
        if siid_hint is not None:
            for ls in specs:
                if int(ls["siid"]) == siid_hint:
                    return ls
        if specs:
            return specs[0]
        return {
            "siid": 2,
            "on_piid": 1,
            "brightness_piid": 2,
            "color_temp_piid": 3,
            "color_piid": None,
            "mode_piid": None,
            "brightness_range": (1, 100),
            "raw_brightness_range": (1, 100),
            "effective_brightness_range": (1, 100),
            "effects": [],
        }
    def _handle_incoming_publish(self, topic: str, payload: bytes) -> None:
        with self._lock:
            disc_prefix, topic_prefix, _ = self._topic_prefixes_locked()

        # Home Assistant birth message -> re-announce discovery docs (and trigger on_connect state republish)
        if topic == f"{disc_prefix}/status":
            if payload.decode("utf-8", errors="replace").strip().lower() == "online":
                self._requeue_all_discovery()
                if self._on_connect is not None:
                    with contextlib.suppress(Exception):
                        self._on_connect()
            return

        if self._on_mesh_command is None:
            return
        prefix = f"{topic_prefix}/mesh/"
        if not topic.startswith(prefix) or not topic.endswith("/set"):
            return
        rest = topic[len(prefix) : -len("/set")].split("/")
        node = rest[0]
        with self._lock:
            did = self._node_to_did.get(node)
            if not did:
                return
            curtain_specs = list(self._node_curtain_specs.get(node, ()))
            light_specs = list(self._node_light_specs.get(node, ()))
            climate_specs = list(self._node_climate_specs.get(node, ()))
            climate_on_map = (
                {k: v for k, v in self._node_climate_on.items() if k[0] == node}
                if climate_specs
                else {}
            )
            spec_prop = None
            if len(rest) == 2 and rest[1].startswith("p_"):
                p_parts = rest[1].split("_")
                if len(p_parts) == 3 and p_parts[1].isdigit() and p_parts[2].isdigit():
                    spec_prop = self._node_spec_props.get((node, int(p_parts[1]), int(p_parts[2])))
        text = payload.decode("utf-8", errors="replace").strip()
        self.commands_rx += 1

        # Cover command topic: .../mesh/<node>/cover[_s<siid>]/set (OPEN / CLOSE / STOP)
        if len(rest) == 2 and (rest[1] == "cover" or rest[1].startswith("cover_s")):
            cspec = self._resolve_channel_spec(
                curtain_specs or [default_curtain_spec()],
                rest[1],
                "cover",
            )
            if cspec is None:
                return
            cmd = text.upper()
            mc_piid = cspec.get("motor_control_piid")
            tgt_piid = cspec.get("target_position_piid")
            c_siid = int(cspec.get("siid", 2))
            if cmd == "OPEN":
                if mc_piid is not None:
                    self._on_mesh_command(did, c_siid, int(mc_piid), int(cspec.get("open_val", 1)))
                elif tgt_piid is not None:
                    self._on_mesh_command(did, c_siid, int(tgt_piid), 100)
            elif cmd == "CLOSE":
                if mc_piid is not None:
                    self._on_mesh_command(did, c_siid, int(mc_piid), int(cspec.get("close_val", 2)))
                elif tgt_piid is not None:
                    self._on_mesh_command(did, c_siid, int(tgt_piid), 0)
            elif cmd == "STOP" and mc_piid is not None:
                self._on_mesh_command(did, c_siid, int(mc_piid), int(cspec.get("stop_val", 0)))
            return

        # Cover target position topic: .../mesh/<node>/cover_pos[_s<siid>]/set (0..100)
        if len(rest) == 2 and (rest[1] == "cover_pos" or rest[1].startswith("cover_pos_s")):
            cspec = self._resolve_channel_spec(
                curtain_specs or [default_curtain_spec()],
                rest[1],
                "cover_pos",
            )
            if cspec is None:
                return
            tgt_piid = cspec.get("target_position_piid")
            if tgt_piid is None:
                return
            try:
                pos = max(0, min(100, round(float(text))))
            except ValueError:
                return
            self._on_mesh_command(did, int(cspec.get("siid", 2)), int(tgt_piid), pos)
            return

        # Climate mode command topic: .../mesh/<node>/climate_mode[_s<siid>]/set
        if len(rest) == 2 and (rest[1] == "climate_mode" or rest[1].startswith("climate_mode_s")):
            cl = self._resolve_channel_spec(climate_specs, rest[1], "climate_mode")
            if cl is None:
                return
            cl_siid = int(cl["siid"])
            on_piid = cl.get("on_piid")
            mode_piid = cl.get("mode_piid")
            mode_low = text.strip().lower()
            if mode_low == "off":
                if on_piid is not None:
                    self._on_mesh_command(did, cl_siid, int(on_piid), False)
                elif mode_piid is not None:
                    m_val = lookup_val_for_label(cl["hvac_modes"], "off")
                    if m_val is not None:
                        self._on_mesh_command(did, cl_siid, int(mode_piid), m_val)
                return
            if on_piid is not None and climate_on_map.get((node, cl_siid)) is not True:
                self._on_mesh_command(did, cl_siid, int(on_piid), True)
            if mode_piid is not None:
                m_val = lookup_val_for_label(cl["hvac_modes"], text)
                if m_val is not None:
                    self._on_mesh_command(did, cl_siid, int(mode_piid), m_val)
            return

        # Climate target temperature command topic: .../mesh/<node>/climate_temp[_s<siid>]/set
        if len(rest) == 2 and (rest[1] == "climate_temp" or rest[1].startswith("climate_temp_s")):
            cl = self._resolve_channel_spec(climate_specs, rest[1], "climate_temp")
            if cl is None or cl.get("target_temp_piid") is None:
                return
            try:
                t_val = float(text)
            except ValueError:
                return
            t_min, t_max, t_step = cl["temp_range"]
            t_val = max(float(t_min), min(float(t_max), t_val))
            if t_step >= 1.0 and abs(t_val - round(t_val)) < 1e-6:
                cmd_t: int | float = round(t_val)
            else:
                cmd_t = round(t_val, 1)
            self._on_mesh_command(did, int(cl["siid"]), int(cl["target_temp_piid"]), cmd_t)
            return

        # Climate fan mode command topic: .../mesh/<node>/climate_fan[_s<siid>]/set
        if len(rest) == 2 and (rest[1] == "climate_fan" or rest[1].startswith("climate_fan_s")):
            cl = self._resolve_channel_spec(climate_specs, rest[1], "climate_fan")
            if cl is None or cl.get("fan_piid") is None:
                return
            f_val = lookup_val_for_label(cl["fan_modes"], text)
            if f_val is not None:
                self._on_mesh_command(did, int(cl.get("fan_siid") or cl["siid"]), int(cl["fan_piid"]), f_val)
            return

        # Switch channel topic: .../mesh/<node>/ch<siid>/set
        if len(rest) == 2 and rest[1].startswith("ch"):
            try:
                siid = int(rest[1][2:])
            except ValueError:
                return
            val = text.upper() in ("ON", "1", "TRUE")
            self._on_mesh_command(did, siid, 1, val)
            return

        # MIoT-Spec extended property topic: .../mesh/<node>/p_<siid>_<piid>/set
        if len(rest) == 2 and rest[1].startswith("p_"):
            parts = rest[1].split("_")
            if len(parts) == 3:
                try:
                    siid = int(parts[1])
                    piid = int(parts[2])
                except ValueError:
                    return
                sprop = spec_prop
                cmd_val: object = text
                if sprop is not None:
                    kind = getattr(sprop, "entity_kind", "")
                    if kind == "switch":
                        cmd_val = text.upper() in ("ON", "1", "TRUE")
                    elif kind == "select":
                        mapped = sprop.value_for_label(text)  # type: ignore[attr-defined]
                        if mapped is None:
                            return
                        cmd_val = mapped
                    elif kind == "number":
                        try:
                            num_val = float(text)
                        except ValueError:
                            return
                        to_wire_fn = getattr(sprop, "to_wire_value", None)
                        if callable(to_wire_fn):
                            try:
                                cmd_val = to_wire_fn(num_val)
                            except (ValueError, TypeError):
                                return
                        else:
                            cmd_val = num_val if getattr(sprop, "fmt", "") == "float" else round(num_val)
                            clamp_fn = getattr(sprop, "clamp_value", None)
                            if callable(clamp_fn):
                                cmd_val = clamp_fn(cmd_val)
                self._on_mesh_command(did, siid, piid, cmd_val)
            return

        # JSON Light topic: .../mesh/<node>/set or .../mesh/<node>/light_s<siid>/set
        siid_hint = None
        if len(rest) == 2 and rest[1].startswith("light_s") and rest[1][7:].isdigit():
            siid_hint = int(rest[1][7:])
        ls = self._resolve_light_spec(light_specs, siid_hint)
        ls_siid = int(ls["siid"])
        on_piid = int(ls["on_piid"]) if ls.get("on_piid") is not None else 1
        bri_piid = ls.get("brightness_piid")
        ct_piid = ls.get("color_temp_piid")
        col_piid = ls.get("color_piid")
        mode_piid = ls.get("mode_piid")

        if text.startswith("{"):
            try:
                obj = json.loads(text)
            except json.JSONDecodeError:
                return
            if not isinstance(obj, dict):
                return
            if "state" in obj:
                self._on_mesh_command(did, ls_siid, on_piid, str(obj["state"]).upper() == "ON")
            if "brightness" in obj and bri_piid is not None:
                with contextlib.suppress(ValueError, TypeError):
                    mqtt_bri_range = tuple(ls.get("brightness_range") or (1, 100))
                    eff_bri_range = tuple(ls.get("effective_brightness_range") or mqtt_bri_range)
                    bri_cmd = rescale_mqtt_brightness(
                        float(obj["brightness"]),
                        mqtt_bri_range,  # type: ignore[arg-type]
                        eff_bri_range,  # type: ignore[arg-type]
                    )
                    self._on_mesh_command(did, ls_siid, int(bri_piid), bri_cmd)
            ct_val = obj.get("color_temp_kelvin")
            if ct_val is None:
                ct_val = obj.get("color_temp")
            if ct_val is not None and ct_piid is not None:
                with contextlib.suppress(ValueError, TypeError):
                    self._on_mesh_command(did, ls_siid, int(ct_piid), round(float(ct_val)))
            if isinstance(obj.get("color"), dict) and col_piid is not None:
                cobj = obj["color"]
                if all(k in cobj for k in ("r", "g", "b")):
                    with contextlib.suppress(ValueError, TypeError):
                        r_c = max(0, min(255, round(float(cobj["r"]))))
                        g_c = max(0, min(255, round(float(cobj["g"]))))
                        b_c = max(0, min(255, round(float(cobj["b"]))))
                        rgb_u32 = ((r_c & 0xFF) << 16) | ((g_c & 0xFF) << 8) | (b_c & 0xFF)
                        self._on_mesh_command(did, ls_siid, int(col_piid), rgb_u32)
            if "effect" in obj and mode_piid is not None and ls.get("effects"):
                eff_val = lookup_val_for_label(ls["effects"], str(obj["effect"]))
                if eff_val is not None:
                    self._on_mesh_command(did, ls_siid, int(mode_piid), eff_val)
        else:
            self._on_mesh_command(did, ls_siid, on_piid, text.upper() in ("ON", "1", "TRUE"))
    @staticmethod
    def _recv_nonblocking(sock: socket.socket) -> bytes | None:
        """Read available bytes from non-blocking TCP/TLS socket (`None` = EAGAIN/WantRead, `b''` = EOF)."""
        try:
            return sock.recv(4096)
        except (BlockingIOError, ssl.SSLWantReadError, ssl.SSLWantWriteError):
            return None
