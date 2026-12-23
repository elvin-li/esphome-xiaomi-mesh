from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.bridge', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _HaMqttBridgeSplitMixin1:
    __slots__ = ()

    def update_config(self, config: Mapping[str, Any] | MqttConfig) -> None:
        """Apply new MQTT configuration, reset discovery/state caches, and restart if enabled."""
        with self._lock:
            self._cfg = MqttConfig.from_mapping(config).to_dict() if isinstance(config, MqttConfig) else dict(config)
            self._discovered.clear()
            self._discovery_docs.clear()
            self._pending_discovery.clear()
            self._last_retained_state.clear()
            self._ble_nodes_lru.clear()
            self._node_to_did.clear()
            self._node_spec_props.clear()
            self._queue.clear()
            self._node_curtain_specs.clear()
            self._node_light_specs.clear()
            self._node_climate_specs.clear()
            self._node_climate_on.clear()
            self._node_ble_event_types.clear()
            self._node_ble_room.clear()
            self._node_disc_sig.clear()
            if self._telemetry_gate is not None:
                self._telemetry_gate.clear()
            enabled = bool(self._cfg.get("enabled") and self._cfg.get("host"))
        self.stop()
        if enabled:
            self.start()
    def start(self) -> None:
        """Start the background MQTT worker thread when enabled and configured."""
        with self._lock:
            if not self._cfg.get("enabled") or not self._cfg.get("host"):
                return
            if self._thread is not None and self._thread.is_alive():
                return
            stop_evt = threading.Event()
            self._stop = stop_evt
            self._thread = threading.Thread(target=self._run_loop, args=(stop_evt,), name="ha-mqtt", daemon=True)
            self._thread.start()
    def _wake_loop(self) -> None:
        w = self._wake_w
        if w is not None:
            with contextlib.suppress(OSError, BlockingIOError):
                w.send(b"\x00")
    def stop(self) -> None:
        """Signal the MQTT worker thread to stop and wait briefly for exit."""
        self._stop.set()
        self._wake_loop()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=2.0)
        self._thread = None
        self.connected = False
    def _topic_prefixes_locked(self) -> tuple[str, str, str]:
        disc_prefix = str(self._cfg.get("discovery_prefix") or "homeassistant")
        topic_prefix = str(self._cfg.get("topic_prefix") or "esphome_xiaomi_mesh")
        return disc_prefix, topic_prefix, f"{topic_prefix}/bridge/status"
    def _enqueue_state_locked(self, topic: str, payload: bytes, *, retain: bool) -> bool:
        if retain:
            if self._last_retained_state.get(topic) == payload:
                self._last_retained_state.move_to_end(topic)
                return False
            self._last_retained_state[topic] = payload
            self._last_retained_state.move_to_end(topic)
            while len(self._last_retained_state) > 2048:
                self._last_retained_state.popitem(last=False)
        self._queue.append((topic, payload, retain))
        return True
    def _queue_discovery_locked(self, disc_key: tuple[str, str], cfg_topic: str, doc: dict[str, object]) -> None:
        raw_doc = encode_discovery_doc(doc)
        self._discovered[disc_key] = cfg_topic
        self._discovery_docs[cfg_topic] = raw_doc
        self._pending_discovery[cfg_topic] = raw_doc
        self._pending_discovery.move_to_end(cfg_topic)
        while len(self._pending_discovery) > 1024:
            self._pending_discovery.popitem(last=False)
        self._wake_loop()
    def _unregister_node_locked(self, node: str, *, clear_mapping: bool) -> None:
        self._node_disc_sig.pop(node, None)
        self._ble_nodes_lru.pop(node, None)
        self._node_ble_event_types.pop(node, None)
        self._node_ble_room.pop(node, None)
        if clear_mapping:
            self._node_to_did.pop(node, None)
            self._node_curtain_specs.pop(node, None)
            self._node_light_specs.pop(node, None)
            self._node_climate_specs.pop(node, None)
            for k in [key for key in self._node_climate_on if key[0] == node]:
                self._node_climate_on.pop(k, None)
            for k in [key for key in self._node_spec_props if key[0] == node]:
                self._node_spec_props.pop(k, None)
        node_marker = f"/{node}/"
        for st_topic in [t for t in self._last_retained_state if node_marker in t]:
            self._last_retained_state.pop(st_topic, None)
        removed_any = False
        for key in [k for k in self._discovered if k[0] == node]:
            cfg_topic = self._discovered.pop(key)
            self._discovery_docs.pop(cfg_topic, None)
            self._pending_discovery[cfg_topic] = b""
            self._pending_discovery.move_to_end(cfg_topic)
            removed_any = True
        while len(self._pending_discovery) > 1024:
            self._pending_discovery.popitem(last=False)
        if removed_any:
            self._wake_loop()
    def _requeue_all_discovery(self) -> None:
        with self._lock:
            self._last_retained_state.clear()
            if self._telemetry_gate is not None:
                self._telemetry_gate.clear()
            for topic, raw in self._discovery_docs.items():
                self._pending_discovery[topic] = raw
            if self._discovery_docs:
                self._wake_loop()
    def publish_mibeacon_reading(
        self,
        did: str,
        name: str,
        key: str,
        value: object,
        component: str,
        meta: Mapping[str, object],
        *,
        model: str = "Xiaomi MiBeacon",
        room: str = "",
    ) -> None:
        """Publish HA Auto-Discovery (updated on schema/room change) and state for a passive BLE device."""
        with self._lock:
            if not self._cfg.get("enabled"):
                return
            dyn = _MIBEACON_DYNAMIC_SPECS.get(key)
            eff_key = dyn[0] if dyn is not None else key
            eff_comp = dyn[1] if dyn is not None else component
            eff_val: object = value
            if eff_comp == "binary_sensor" and isinstance(eff_val, bool):
                eff_val = "ON" if eff_val else "OFF"

            node = node_id_for_did(did)
            self._ble_nodes_lru[node] = None
            self._ble_nodes_lru.move_to_end(node)
            while len(self._ble_nodes_lru) > 512:
                ev_node, _ = self._ble_nodes_lru.popitem(last=False)
                if ev_node != node:
                    self._unregister_node_locked(ev_node, clear_mapping=False)
            disc_prefix, topic_prefix, avail_topic = self._topic_prefixes_locked()
            state_topic = f"{topic_prefix}/ble/{node}/{eff_key}"
            is_event = eff_key == "action"
            disc_key = (node, f"ble_{eff_key}")
            clean_room = str(room or "").strip()
            prev_room = self._node_ble_room.get(node, "")
            if clean_room != prev_room:
                self._node_ble_room[node] = clean_room
                for dkey, dtopic in self._discovered.items():
                    if dkey[0] != node:
                        continue
                    raw_old = self._discovery_docs.get(dtopic)
                    if not raw_old:
                        continue
                    with contextlib.suppress(ValueError, TypeError):
                        parsed = json.loads(raw_old.decode("utf-8"))
                        if isinstance(parsed, dict) and isinstance(parsed.get("device"), dict):
                            if clean_room:
                                parsed["device"]["suggested_area"] = clean_room
                            else:
                                parsed["device"].pop("suggested_area", None)
                            raw_new = encode_discovery_doc(parsed)
                            self._discovery_docs[dtopic] = raw_new
                            self._pending_discovery[dtopic] = raw_new
            device_obj: dict[str, object] | None = None

            def _get_device_obj() -> dict[str, object]:
                nonlocal device_obj
                if device_obj is None:
                    device_obj = {
                        "identifiers": [node],
                        "name": name,
                        "manufacturer": infer_brand_manufacturer(model, protocol="mibeacon"),
                        "model": model or "BLE Passive Sensor",
                    }
                    if clean_room:
                        device_obj["suggested_area"] = clean_room
                return device_obj

            if disc_key not in self._discovered:
                if dyn is not None and meta:
                    eff_meta: dict[str, object] = {**dyn[2], **meta}
                elif dyn is not None:
                    eff_meta = dict(dyn[2])
                else:
                    eff_meta = dict(meta or {})
                cfg_topic = f"{disc_prefix}/{eff_comp}/{node}/{eff_key}/config"
                doc = base_discovery_doc(
                    name=f"{name} {eff_key}",
                    unique_id=f"{node}_{eff_key}",
                    state_topic=state_topic,
                    avail_topic=avail_topic,
                    device_obj=_get_device_obj(),
                    **({"force_update": True} if is_event else {}),
                    **eff_meta,
                )
                self._queue_discovery_locked(disc_key, cfg_topic, doc)

            if (
                not is_event
                and eff_comp == "sensor"
                and self._telemetry_gate is not None
                and isinstance(eff_val, (int, float))
                and not isinstance(eff_val, bool)
                and math.isfinite(float(eff_val))
            ):
                dc_str = str(
                    (dyn[2].get("device_class") if dyn is not None else None)
                    or (meta.get("device_class") if meta else None)
                    or ("distance" if eff_key == "occupancy_distance_m" else (eff_key if eff_key in _DEFAULT_TELEMETRY_KEYS else ""))
                ).strip().lower()
                if dc_str and not self._telemetry_gate.should_emit(
                    state_topic, dc_str, float(eff_val), time.monotonic()
                ):
                    if self._pending_discovery:
                        self._wake_loop()
                    return

            enqueued = self._enqueue_state_locked(state_topic, str(eff_val).encode("utf-8"), retain=not is_event)
            if is_event:
                act_str = str(eff_val).strip() or "single"
                ev_types = self._node_ble_event_types.setdefault(node, list(_BASE_BLE_BUTTON_EVENTS))
                ev_disc_key = (node, "ble_button_event")
                ev_cfg_topic = f"{disc_prefix}/event/{node}/button/config"
                ev_state_topic = f"{topic_prefix}/ble/{node}/button_event"
                types_changed = False
                if act_str not in ev_types and len(ev_types) < 32:
                    ev_types.append(act_str)
                    types_changed = True
                if ev_disc_key not in self._discovered or types_changed:
                    ev_doc = base_discovery_doc(
                        name=f"{name} button",
                        unique_id=f"{node}_button_event",
                        state_topic=ev_state_topic,
                        avail_topic=avail_topic,
                        device_obj=_get_device_obj(),
                        device_class="button",
                        event_types=list(ev_types),
                    )
                    self._queue_discovery_locked(ev_disc_key, ev_cfg_topic, ev_doc)
                self._enqueue_state_locked(
                    ev_state_topic,
                    json.dumps({"event_type": act_str}, separators=(",", ":")).encode("utf-8"),
                    retain=False,
                )
                enqueued = True
                safe_act = re.sub(r"[^a-zA-Z0-9_]", "_", act_str).strip("_") or "act"
                trig_key = (node, f"ble_trig_{safe_act}")
                if trig_key not in self._discovered and act_str in ev_types:
                    trig_type, trig_subtype = ble_action_trigger_meta(act_str)
                    trig_topic = f"{disc_prefix}/device_automation/{node}/action_{safe_act}/config"
                    trig_doc: dict[str, object] = {
                        "automation_type": "trigger",
                        "type": trig_type,
                        "subtype": trig_subtype,
                        "topic": state_topic,
                        "payload": act_str,
                        "device": _get_device_obj(),
                    }
                    self._queue_discovery_locked(trig_key, trig_topic, trig_doc)
            if enqueued or self._pending_discovery:
                self._wake_loop()
