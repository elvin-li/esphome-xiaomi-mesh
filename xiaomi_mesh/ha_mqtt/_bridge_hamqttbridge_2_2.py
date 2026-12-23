from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.bridge', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _HaMqttBridgeSplitMixin2:
    __slots__ = ()

    def _register_mesh_device_locked(self, dev: MeshDevice, *, force: bool = False) -> None:
        if not self._cfg.get("enabled") or not dev.saved or dev.pri_address <= 0:
            return
        node = node_id_for_did(dev.did)
        disc_prefix, topic_prefix, avail_topic = self._topic_prefixes_locked()
        is_grp = bool(dev.is_group or is_group_address(dev.pri_address))
        sig = (
            dev.did,
            dev.name,
            dev.model,
            dev.category,
            dev.pri_address,
            dev.ele_num,
            id(dev.spec),
            is_grp,
            dev.proto,
            dev.learned_proto,
            dev.room,
            disc_prefix,
            topic_prefix,
        )
        if not force and self._node_disc_sig.get(node) == sig and self._node_to_did.get(node) == dev.did:
            return
        self._node_to_did[node] = dev.did
        if force:
            self._node_curtain_specs.pop(node, None)
            self._node_light_specs.pop(node, None)
            self._node_climate_specs.pop(node, None)
            self._node_ble_event_types.pop(node, None)
            self._node_ble_room.pop(node, None)
            for k in [key for key in self._node_climate_on if key[0] == node]:
                self._node_climate_on.pop(k, None)
            for k in [key for key in self._node_spec_props if key[0] == node]:
                self._node_spec_props.pop(k, None)
        device_obj = mesh_device_obj(node, dev)
        dev_label = dev.name or dev.did

        desired: dict[tuple[str, str], tuple[str, bytes]] = {}
        if dev.category in ("light", "dimmer", "cct_light", "rgb_light"):
            lspecs = light_specs_for_dev(dev)
            self._node_light_specs[node] = lspecs
            for idx, ls in enumerate(lspecs):
                ls_siid = int(ls["siid"])
                ent_key = "mesh_light" if idx == 0 else f"mesh_light_s{ls_siid}"
                disc_sub = "light" if idx == 0 else ent_key
                uid = f"{node}_light" if idx == 0 else f"{node}_{ent_key}"
                base_topic = f"{topic_prefix}/mesh/{node}" if idx == 0 else f"{topic_prefix}/mesh/{node}/light_s{ls_siid}"
                _bri_lo, bri_hi = ls["brightness_range"]
                ct_lo, ct_hi = ls["color_temp_range"]
                color_modes: list[str] = []
                if ls["color_temp_piid"] is not None:
                    color_modes.append("color_temp")
                if ls["color_piid"] is not None:
                    color_modes.append("rgb")
                if not color_modes:
                    color_modes.append("brightness" if ls["brightness_piid"] is not None else "onoff")
                light_extra: dict[str, object] = {
                    "schema": "json",
                    "command_topic": f"{base_topic}/set",
                    "supported_color_modes": color_modes,
                }
                if ls["brightness_piid"] is not None:
                    light_extra["brightness"] = True
                    light_extra["brightness_scale"] = bri_hi
                else:
                    light_extra["brightness"] = False
                if "color_temp" in color_modes:
                    light_extra["color_temp_kelvin"] = True
                    light_extra["min_kelvin"] = ct_lo
                    light_extra["max_kelvin"] = ct_hi
                if ls["effects"] and ls["mode_piid"] is not None:
                    light_extra["effect"] = True
                    light_extra["effect_list"] = [lbl for _v, lbl in ls["effects"]]
                if is_grp:
                    light_extra["optimistic"] = True
                ent_name = dev_label if len(lspecs) == 1 else f"{dev_label} Light {idx + 1}"
                doc = base_discovery_doc(
                    name=ent_name,
                    unique_id=uid,
                    state_topic=f"{base_topic}/state",
                    avail_topic=avail_topic,
                    device_obj=device_obj,
                    **light_extra,
                )
                desired[(node, ent_key)] = (
                    f"{disc_prefix}/light/{node}/{disc_sub}/config",
                    encode_discovery_doc(doc),
                )
        elif dev.category == "curtain":
            cspecs = curtain_specs_for_dev(dev)
            self._node_curtain_specs[node] = cspecs
            for idx, cspec in enumerate(cspecs):
                c_siid = int(cspec["siid"])
                ent_key = "mesh_cover" if idx == 0 else f"mesh_cover_s{c_siid}"
                uid = f"{node}_cover" if idx == 0 else f"{node}_cover_s{c_siid}"
                cmd_sub = "cover" if idx == 0 else f"cover_s{c_siid}"
                pos_sub = "cover_pos" if idx == 0 else f"cover_pos_s{c_siid}"
                ent_name = dev_label if len(cspecs) == 1 else f"{dev_label} Ch{idx + 1}"
                cover_doc: dict[str, object] = {
                    "name": ent_name,
                    "unique_id": uid,
                    "availability_topic": avail_topic,
                    "device": device_obj,
                    "device_class": "window" if cspec["device_class"] == "window" else "curtain",
                    "command_topic": f"{topic_prefix}/mesh/{node}/{cmd_sub}/set",
                    "payload_open": "OPEN",
                    "payload_close": "CLOSE",
                    "payload_stop": "STOP",
                }
                if cspec["current_position_piid"] is not None or cspec["target_position_piid"] is not None:
                    cover_doc["position_topic"] = f"{topic_prefix}/mesh/{node}/{cmd_sub}/position"
                    cover_doc["position_open"] = 100
                    cover_doc["position_closed"] = 0
                if cspec["target_position_piid"] is not None:
                    cover_doc["set_position_topic"] = f"{topic_prefix}/mesh/{node}/{pos_sub}/set"
                if cspec["status_piid"] is not None:
                    cover_doc["state_topic"] = f"{topic_prefix}/mesh/{node}/{cmd_sub}/state"
                    cover_doc["state_open"] = "open"
                    cover_doc["state_closed"] = "closed"
                    cover_doc["state_opening"] = "opening"
                    cover_doc["state_closing"] = "closing"
                    cover_doc["state_stopped"] = "stopped"
                if is_grp:
                    cover_doc["optimistic"] = True
                desired[(node, ent_key)] = (
                    f"{disc_prefix}/cover/{node}/{ent_key}/config",
                    encode_discovery_doc(cover_doc),
                )
        elif dev.category == "climate":
            clspecs = climate_specs_for_dev(dev)
            self._node_climate_specs[node] = clspecs
            for idx, cl in enumerate(clspecs):
                cl_siid = int(cl["siid"])
                ent_key = "mesh_climate" if idx == 0 else f"mesh_climate_s{cl_siid}"
                uid = f"{node}_climate" if idx == 0 else f"{node}_climate_s{cl_siid}"
                sfx = "" if idx == 0 else f"_s{cl_siid}"
                ent_name = dev_label if len(clspecs) == 1 else f"{dev_label} Ch{idx + 1}"
                t_min, t_max, t_step = cl["temp_range"]
                cl_doc: dict[str, object] = {
                    "name": ent_name,
                    "unique_id": uid,
                    "availability_topic": avail_topic,
                    "device": device_obj,
                    "temperature_unit": "C",
                    "min_temp": t_min,
                    "max_temp": t_max,
                    "temp_step": t_step,
                }
                mode_labels = [lbl for _v, lbl in cl["hvac_modes"]]
                if cl["on_piid"] is not None and "off" not in mode_labels:
                    mode_labels = ["off", *mode_labels]
                if not mode_labels and cl["on_piid"] is not None:
                    mode_labels = ["off", "heat"]
                if cl["mode_piid"] is not None or cl["on_piid"] is not None:
                    cl_doc["modes"] = mode_labels
                    cl_doc["mode_command_topic"] = f"{topic_prefix}/mesh/{node}/climate_mode{sfx}/set"
                    cl_doc["mode_state_topic"] = f"{topic_prefix}/mesh/{node}/climate_mode{sfx}/state"
                if cl["target_temp_piid"] is not None:
                    cl_doc["temperature_command_topic"] = f"{topic_prefix}/mesh/{node}/climate_temp{sfx}/set"
                    cl_doc["temperature_state_topic"] = f"{topic_prefix}/mesh/{node}/climate_temp{sfx}/state"
                if cl["current_temp_piid"] is not None:
                    cl_doc["current_temperature_topic"] = f"{topic_prefix}/mesh/{node}/climate_cur_temp{sfx}/state"
                if cl["fan_piid"] is not None and cl["fan_modes"]:
                    cl_doc["fan_modes"] = [lbl for _v, lbl in cl["fan_modes"]]
                    cl_doc["fan_mode_command_topic"] = f"{topic_prefix}/mesh/{node}/climate_fan{sfx}/set"
                    cl_doc["fan_mode_state_topic"] = f"{topic_prefix}/mesh/{node}/climate_fan{sfx}/state"
                if is_grp:
                    cl_doc["optimistic"] = True
                desired[(node, ent_key)] = (
                    f"{disc_prefix}/climate/{node}/{ent_key}/config",
                    encode_discovery_doc(cl_doc),
                )
        elif dev.category == "sensor":
            doc = base_discovery_doc(
                name=f"{dev_label} Occupancy",
                unique_id=f"{node}_occupancy",
                state_topic=f"{topic_prefix}/mesh/{node}/occupancy",
                avail_topic=avail_topic,
                device_obj=device_obj,
                device_class="occupancy",
                payload_on="ON",
                payload_off="OFF",
            )
            desired[(node, "mesh_occupancy")] = (
                f"{disc_prefix}/binary_sensor/{node}/occupancy/config",
                encode_discovery_doc(doc),
            )
        else:
            channels = dev.switch_siids()
            is_outlet = bool(
                (dev.spec is not None and getattr(dev.spec, "is_outlet", False))
                or dev.category in ("plug", "outlet")
                or any(
                    tok in (dev.model or "").lower()
                    for tok in (".plug.", ".outlet.", "powerstrip", "power-strip", "power_strip", "powerbar", "socket")
                )
            )
            for idx, siid in enumerate(channels):
                ent_key = f"switch_{siid}"
                suffix = f" Ch{idx + 1}" if len(channels) > 1 else ""
                sw_extra: dict[str, object] = {
                    "command_topic": f"{topic_prefix}/mesh/{node}/ch{siid}/set",
                    "payload_on": "ON",
                    "payload_off": "OFF",
                }
                if is_outlet:
                    sw_extra["device_class"] = "outlet"
                if is_grp:
                    sw_extra["optimistic"] = True
                doc = base_discovery_doc(
                    name=f"{dev_label}{suffix}",
                    unique_id=f"{node}_{ent_key}",
                    state_topic=f"{topic_prefix}/mesh/{node}/ch{siid}/state",
                    avail_topic=avail_topic,
                    device_obj=device_obj,
                    **sw_extra,
                )
                desired[(node, ent_key)] = (
                    f"{disc_prefix}/switch/{node}/{ent_key}/config",
                    encode_discovery_doc(doc),
                )

        if dev.spec is not None:
            for prop in dev.spec.extended_properties:
                kind = prop.entity_kind
                if kind not in ("switch", "select", "number", "sensor", "binary_sensor"):
                    continue
                self._node_spec_props[(node, prop.siid, prop.piid)] = prop
                ent_key = f"spec_{kind}_{prop.siid}_{prop.piid}"
                base_topic = f"{topic_prefix}/mesh/{node}/p_{prop.siid}_{prop.piid}"
                pdoc = base_discovery_doc(
                    name=f"{dev_label} {prop.name}",
                    unique_id=f"{node}_{ent_key}",
                    state_topic=f"{base_topic}/state",
                    avail_topic=avail_topic,
                    device_obj=device_obj,
                )
                ent_cat = prop_entity_category(prop, kind)
                if ent_cat:
                    pdoc["entity_category"] = ent_cat
                icon = str(getattr(prop, "icon", "") or "")
                if icon:
                    pdoc["icon"] = icon
                if kind == "switch":
                    pdoc["command_topic"] = f"{base_topic}/set"
                    pdoc["payload_on"] = "ON"
                    pdoc["payload_off"] = "OFF"
                    if is_grp:
                        pdoc["optimistic"] = True
                elif kind == "select":
                    pdoc["command_topic"] = f"{base_topic}/set"
                    pdoc["options"] = prop.option_labels()
                    if is_grp:
                        pdoc["optimistic"] = True
                elif kind == "number":
                    pdoc["command_topic"] = f"{base_topic}/set"
                    if is_grp:
                        pdoc["optimistic"] = True
                    dvr = prop.display_value_range()
                    if dvr is not None:
                        pdoc["min"] = dvr[0]
                        pdoc["max"] = dvr[1]
                        pdoc["step"] = dvr[2]
                    if prop.unit:
                        pdoc["unit_of_measurement"] = prop.unit
                    if prop.device_class and prop.device_class in _NUMBER_DEVICE_CLASSES and prop.unit:
                        pdoc["device_class"] = prop.device_class
                    num_mode = prop_number_mode(prop)
                    if num_mode:
                        pdoc["mode"] = num_mode
                elif kind == "binary_sensor":
                    pdoc["payload_on"] = "ON"
                    pdoc["payload_off"] = "OFF"
                    bdc = prop_binary_device_class(prop)
                    if bdc:
                        pdoc["device_class"] = bdc
                elif kind == "sensor":
                    if prop.value_list:
                        pdoc["device_class"] = "enum"
                        pdoc["options"] = prop.option_labels()
                    else:
                        if prop.unit:
                            pdoc["unit_of_measurement"] = prop.unit
                        if prop.device_class and (prop.unit or prop.device_class in _UNITLESS_SENSOR_CLASSES):
                            pdoc["device_class"] = prop.device_class
                        sc = prop_state_class(prop)
                        if sc:
                            pdoc["state_class"] = sc
                        prec = getattr(prop, "suggested_display_precision", None)
                        if isinstance(prec, int) and not isinstance(prec, bool) and prec >= 0:
                            pdoc["suggested_display_precision"] = prec
                desired[(node, ent_key)] = (
                    f"{disc_prefix}/{kind}/{node}/{ent_key}/config",
                    encode_discovery_doc(pdoc),
                )
            if dev.spec.event_groups:
                ev_doc = base_discovery_doc(
                    name=f"{dev_label} Event",
                    unique_id=f"{node}_event",
                    state_topic=f"{topic_prefix}/mesh/{node}/event",
                    avail_topic=avail_topic,
                    device_obj=device_obj,
                    icon="mdi:gesture-tap-button",
                    force_update=True,
                )
                desired[(node, "mesh_event")] = (
                    f"{disc_prefix}/sensor/{node}/event/config",
                    encode_discovery_doc(ev_doc),
                )
                for grp in dev.spec.event_groups:
                    grp_key = f"ev_{grp.siid}"
                    grp_doc = base_discovery_doc(
                        name=f"{dev_label} {grp.name}",
                        unique_id=f"{node}_{grp_key}",
                        state_topic=f"{topic_prefix}/mesh/{node}/{grp_key}",
                        avail_topic=avail_topic,
                        device_obj=device_obj,
                        event_types=list(grp.event_types),
                    )
                    ev_dc = event_group_device_class(grp)
                    if ev_dc:
                        grp_doc["device_class"] = ev_dc
                    desired[(node, grp_key)] = (
                        f"{disc_prefix}/event/{node}/{grp_key}/config",
                        encode_discovery_doc(grp_doc),
                    )

        purged_any = False
        if force:
            # Clear stale primary/spec/fallback entities when category, channels, or spec changes
            for old_key in list(self._discovered.keys()):
                if old_key[0] != node:
                    continue
                if (
                    old_key[1].startswith(
                        (
                            "mesh_light",
                            "mesh_cover",
                            "mesh_climate",
                            "mesh_occupancy",
                            "mesh_event",
                            "switch_",
                            "spec_",
                            "ev_",
                            "prop_",
                        )
                    )
                    and old_key not in desired
                ):
                    old_topic = self._discovered.pop(old_key)
                    self._discovery_docs.pop(old_topic, None)
                    self._pending_discovery[old_topic] = b""
                    purged_any = True

        queued_any = False
        for dkey, (cfg_topic, raw_doc) in desired.items():
            if dkey not in self._discovered or self._discovery_docs.get(cfg_topic) != raw_doc:
                self._discovered[dkey] = cfg_topic
                self._discovery_docs[cfg_topic] = raw_doc
                self._pending_discovery[cfg_topic] = raw_doc
                queued_any = True
        self._node_disc_sig[node] = sig
        if queued_any or purged_any:
            self._wake_loop()
    def register_mesh_device(self, dev: MeshDevice, *, force: bool = False) -> None:
        """Publish HA Auto-Discovery entity config for a Xiaomi BLE Mesh device."""
        with self._lock:
            self._register_mesh_device_locked(dev, force=force)
    def unregister_mesh_device(self, did: str) -> None:
        """Remove all Home Assistant MQTT discovery configs for a deleted Mesh device."""
        with self._lock:
            self._unregister_node_locked(node_id_for_did(did), clear_mapping=True)
    def unregister_mibeacon_device(self, did: str) -> None:
        """Remove all Home Assistant MQTT discovery configs for a deleted MiBeacon device."""
        with self._lock:
            self._unregister_node_locked(node_id_for_did(did), clear_mapping=False)
    def publish_mesh_state(self, dev: MeshDevice, siid: int, piid: int, value: object) -> None:
        """Publish an updated Mesh property state to MQTT (deduplicating identical retained payloads)."""
        with self._lock:
            self._publish_mesh_state_locked(dev, siid, piid, value)
            if self._queue or self._pending_discovery:
                self._wake_loop()
