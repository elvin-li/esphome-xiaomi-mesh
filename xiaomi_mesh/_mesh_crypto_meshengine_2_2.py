from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.mesh_crypto', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _MeshEngineSplitMixin2:
    __slots__ = ()

    def build_control_network_pdus(
        self,
        dst: int,
        transport_pdu: bytes,
        *,
        ttl: int = 7,
    ) -> list[bytes]:
        """Encrypt a SIG Mesh Lower Transport Control PDU (`CTL=1`) into a Network PDU."""
        if not self.keys_ready or not transport_pdu or not (1 <= dst <= 0x7FFF):
            return []
        net_pdu = encrypt_network_pdu(
            nid=self.nid,
            enc_key=self.enc_key,
            priv_key=self.priv_key,
            iv_index=self.tx_iv_index,
            ctl=True,
            ttl=ttl,
            seq=self.next_seq(),
            src=self.unicast_address,
            dst=dst,
            transport_pdu=bytes(transport_pdu),
            is_proxy_config=False,
            enc_ccm=self._enc_ccm8,
            priv_enc=self._priv_enc,
            scratch_in=self._priv_in,
            scratch_out=self._priv_out,
        )
        self.tx_pdus += 1
        return [net_pdu] if net_pdu else []
    def build_segment_ack_pdu(
        self,
        dst: int,
        seq_zero: int,
        block_ack: int,
        *,
        obo: bool = False,
        ttl: int = 7,
    ) -> bytes:
        """Build an encrypted SIG Mesh Lower Transport Segment Acknowledgment Network PDU (`CTL=1`)."""
        if not self.keys_ready or not (1 <= dst <= 0x7FFF):
            return b""
        obo_seq_zero = ((1 if obo else 0) << 15) | ((seq_zero & 0x1FFF) << 2)
        lt_pdu = b"\x00" + _ST_U16_BE.pack(obo_seq_zero) + _ST_U32_BE.pack(block_ack & 0xFFFFFFFF)
        pdus = self.build_control_network_pdus(dst, lt_pdu, ttl=ttl)
        return pdus[0] if pdus else b""
    def has_pending_segment_acks(self) -> bool:
        """O(1) check whether any inbound segment ACK or partial-ACK timer is ready."""
        if self._pending_seg_acks:
            return True
        if self._segs:
            now = time.monotonic()
            return any((now - b.created_at) >= _SEG_PARTIAL_ACK_AFTER_S for b in self._segs.values())
        return False
    def next_partial_ack_delay(self) -> float | None:
        """Return seconds until the next incomplete unicast RX session needs a partial BlockAck."""
        if not self._segs:
            return None
        now = time.monotonic()
        best: float | None = None
        for b in self._segs.values():
            if b.dst == self.unicast_address and 1 <= b.src <= 0x7FFF and not b.partial_ack_sent:
                rem = _SEG_PARTIAL_ACK_AFTER_S - (now - b.created_at)
                if rem <= 0.0:
                    return 0.0
                if best is None or rem < best:
                    best = rem
        return best
    def pop_pending_segment_acks(self) -> list[bytes]:
        """Drain queued inbound Segment Acks and any selective TX segment retransmits."""
        if self._segs:
            self._prune_stale_segments(time.monotonic())
        if not self._pending_seg_acks:
            return []
        out = list(self._pending_seg_acks)
        self._pending_seg_acks.clear()
        return out
    def build_network_pdus_for_access(
        self,
        dst: int,
        access_payload: bytes,
        *,
        ttl: int = 7,
        is_dev_key: bool = False,
        dev_key: bytes = b"",
        aszmic: int = 0,
    ) -> list[bytes]:
        """Encrypt an Access PDU into one or more raw Mesh Network PDUs (usable over GATT Proxy OR `0x2A` ADV)."""
        if not self.keys_ready or not access_payload or not (1 <= dst <= 0xFFFF):
            return []
        if is_group_address(dst):
            is_dev_key = False
        key_bytes = (dev_key or self.dev_keys_by_addr.get(dst, b"")) if is_dev_key else self.app_key
        if len(key_bytes) != 16:
            return []
        szmic = 1 if aszmic else 0
        tx_iv = self.tx_iv_index
        est_len = len(access_payload) + (8 if szmic else 4)
        seg_count = 1 if (not szmic and est_len <= 15) else (est_len + 11) // 12
        if seg_count > 32:
            return []
        seq0 = self.next_seq(seg_count)
        upper_ccm = None if is_dev_key else (self._app_ccm8 if szmic else self._app_ccm4)
        enc_access = encrypt_access_payload(
            app_key=key_bytes,
            iv_index=tx_iv,
            seq=seq0,
            src=self.unicast_address,
            dst=dst,
            access_payload=access_payload,
            aszmic=szmic,
            is_dev_key=is_dev_key,
            ccm=upper_ccm,
        )
        akf_aid = 0x00 if is_dev_key else (0x40 | (self.aid & 0x3F))
        if not szmic and len(enc_access) <= 15:
            lt_pdu = bytes([akf_aid]) + enc_access
            net_pdu = encrypt_network_pdu(
                nid=self.nid,
                enc_key=self.enc_key,
                priv_key=self.priv_key,
                iv_index=tx_iv,
                ctl=False,
                ttl=ttl,
                seq=seq0,
                src=self.unicast_address,
                dst=dst,
                transport_pdu=lt_pdu,
                enc_ccm=self._enc_ccm4,
                priv_enc=self._priv_enc,
                scratch_in=self._priv_in,
                scratch_out=self._priv_out,
            )
            self.tx_pdus += 1
            return [net_pdu]

        segs = [enc_access[i : i + 12] for i in range(0, len(enc_access), 12)]
        seg_n = len(segs) - 1
        seq_zero = seq0 & 0x1FFF
        pdus: list[bytes] = []
        for seg_o, seg_body in enumerate(segs):
            seg_seq = (seq0 + seg_o) & 0xFFFFFF
            hdr24 = (szmic << 23) | (seq_zero << 10) | ((seg_o & 0x1F) << 5) | (seg_n & 0x1F)
            lt_pdu = bytes([0x80 | akf_aid]) + hdr24.to_bytes(3, "big") + seg_body
            net_pdu = encrypt_network_pdu(
                nid=self.nid,
                enc_key=self.enc_key,
                priv_key=self.priv_key,
                iv_index=tx_iv,
                ctl=False,
                ttl=ttl,
                seq=seg_seq,
                src=self.unicast_address,
                dst=dst,
                transport_pdu=lt_pdu,
                enc_ccm=self._enc_ccm4,
                priv_enc=self._priv_enc,
                scratch_in=self._priv_in,
                scratch_out=self._priv_out,
            )
            self.tx_pdus += 1
            pdus.append(net_pdu)
        if (len(pdus) > 1 or szmic) and 1 <= dst <= 0x7FFF:
            now = time.monotonic()
            self._prune_tx_segs(now)
            tx_key = (dst, seq_zero)
            self._tx_segs[tx_key] = _TxSegSession(segments=tuple(pdus), created_at=now)
            self._tx_segs.move_to_end(tx_key)
            while len(self._tx_segs) > _TX_SEG_CACHE_MAX:
                self._tx_segs.popitem(last=False)
        return pdus
    def _prune_tx_segs(self, now: float) -> None:
        while self._tx_segs:
            _k, sess = next(iter(self._tx_segs.items()))
            if (now - sess.created_at) <= _TX_SEG_TTL_S:
                break
            self._tx_segs.popitem(last=False)
    def build_mesh_access_tx(
        self,
        dst: int,
        access_payload: bytes,
        *,
        ttl: int = 7,
        mtu: int = 23,
        is_dev_key: bool = False,
        dev_key: bytes = b"",
        aszmic: int = 0,
    ) -> list[bytes]:
        """Build GATT Proxy `0x2ADD` SAR chunks for an Access payload."""
        chunks: list[bytes] = []
        for net_pdu in self.build_network_pdus_for_access(
            dst,
            access_payload,
            ttl=ttl,
            is_dev_key=is_dev_key,
            dev_key=dev_key,
            aszmic=aszmic,
        ):
            chunks.extend(sar_encode(PROXY_MSG_NETWORK, net_pdu, mtu=mtu))
        return chunks
    def _dual_fallback_target(
        self,
        dev: MeshDevice,
        siid: int,
        piid: int,
        rule: MeshSpecRule | None,
        *,
        force_dual: bool = False,
    ) -> tuple[MeshSpecRule, int] | None:
        """Resolve the complementary protocol `(rule, dst)` for `auto` devices."""
        if dev.proto != "auto" or rule is None:
            return None
        is_ext_spec = bool(
            dev.spec is not None
            and (sp := dev.spec.get_property(siid, piid)) is not None
            and sp.entity_kind != "primary"
        )
        if is_ext_spec or (
            not force_dual
            and (
                (siid, piid) in dev.learned_rules
                or (siid, piid) in self.rules_by_pdid.get(dev.pdid, {})
            )
        ):
            return None
        if rule.notify != "C5":
            sp_fb = dev.spec.get_property(siid, piid) if dev.spec is not None else None
            miot_fmt = (sp_fb.fmt if sp_fb is not None and sp_fb.fmt else "") or rule.fmt or (
                "bool" if piid == 1 else "uint8"
            )
            miot_rule = MeshSpecRule(
                siid=siid,
                piid=piid,
                fmt=miot_fmt,
                index=0,
                notify="C5",
                name=sp_fb.name if sp_fb is not None else rule.name,
            )
            return miot_rule, dev.pri_address
        if dev.category in ("switch", "plug") and piid == 1 and 2 <= siid < 2 + max(1, dev.ele_num):
            if dev.is_group:
                return MeshSpecRule(siid=siid, piid=1, fmt="bool", index=0, notify="8204", name="on"), dev.pri_address
            sig_dst = dev.pri_address + (siid - 2)
            owner = self.addr_to_dev.get(sig_dst)
            if sig_dst <= 0x7FFF and (owner is None or owner[0].did == dev.did):
                return MeshSpecRule(siid=siid, piid=1, fmt="bool", index=siid - 2, notify="8204", name="on"), sig_dst
            return None
        for cr in CATEGORY_DEFAULT_RULES.get(dev.category, ()):
            if cr.siid == siid and cr.piid == piid and cr.notify != "C5":
                fb_dst = dev.pri_address if dev.is_group else (dev.pri_address + cr.index)
                return cr, fb_dst
        return None
    def _iter_property_targets(
        self,
        dev: MeshDevice,
        siid: int,
        piid: int,
        *,
        dual_fallback: bool,
        force_dual: bool = False,
    ) -> list[tuple[MeshSpecRule | None, int]]:
        is_grp = dev.is_group
        rule = self.get_rule(dev, siid, piid)
        dst = dev.pri_address if is_grp else (dev.pri_address + (rule.index if rule is not None else 0))
        targets: list[tuple[MeshSpecRule | None, int]] = [(rule, dst)]
        if dual_fallback and (fb := self._dual_fallback_target(dev, siid, piid, rule, force_dual=force_dual)) is not None:
            fb_rule, fb_dst = fb
            if is_grp or fb_dst <= 0x7FFF:
                targets.append((fb_rule, fb_dst))
        return targets
    def build_set_property_pdus(
        self,
        did: str,
        siid: int,
        piid: int,
        value: object,
        *,
        ack: bool = True,
        ttl: int = 7,
        dual_fallback: bool = False,
        force_dual: bool = False,
    ) -> list[bytes]:
        """Build encrypted Mesh Network PDUs for `set_property` (unacked multicast for groups).

        When `dual_fallback=True` on unlearned `auto` devices (or `force_dual=True` on retry),
        emits both SIG and Xiaomi `0x038F` PDUs so hybrid OEM breakers and Mesh 1.0/2.0 nodes respond.
        """
        dev = self.devices_by_did.get(did)
        if dev is None or not self.keys_ready or dev.pri_address <= 0:
            return []
        eff_ack = False if dev.is_group else ack
        pdus: list[bytes] = []
        targets = self._iter_property_targets(dev, siid, piid, dual_fallback=dual_fallback, force_dual=force_dual)
        primary_rule = targets[0][0] if targets else None
        scale_c5_bri = bool(
            primary_rule is not None
            and primary_rule.notify == "824E"
            and primary_rule.fmt in ("uint8", "")
            and dev.spec is not None
            and (sp := dev.spec.get_property(siid, piid)) is not None
            and sp.prop_type == "brightness"
            and sp.value_range is not None
            and sp.value_range[1] > 100
        )
        pct_lightness = self._uses_pct_sig_lightness(dev, siid, piid)
        for idx, (rule, dst) in enumerate(targets):
            val_for_pdu = value
            if (
                idx > 0
                and scale_c5_bri
                and rule is not None
                and rule.notify == "C5"
                and isinstance(value, (int, float))
                and not isinstance(value, bool)
            ):
                sp_range = dev.spec.get_property(siid, piid).value_range  # type: ignore[union-attr]
                lo = round(sp_range[0])
                hi = round(sp_range[1])
                pct = max(0.0, min(100.0, float(value)))
                if pct <= 0.0:
                    val_for_pdu = 0
                elif lo >= 1:
                    val_for_pdu = max(lo, min(hi, round(lo + (pct - 1.0) * (hi - lo) / 99.0)))
                else:
                    val_for_pdu = max(0, min(hi, round(pct * hi / 100.0)))
            access = encode_property_set(
                rule,
                siid,
                piid,
                val_for_pdu,
                self.next_tid(),
                ack=eff_ack,
                pct_lightness=pct_lightness,
            )
            if access:
                if (
                    not dev.is_group
                    and not pct_lightness
                    and rule is not None
                    and rule.notify == "824E"
                    and rule.fmt in ("uint8", "")
                    and isinstance(val_for_pdu, (int, float))
                    and not isinstance(val_for_pdu, bool)
                    and (sent_u16 := _pct_to_lightness(int(val_for_pdu), rule.fmt, pct_scale=False)) > 100
                ):
                    self._sig_lightness_u16_tx_ts[(dev.did, siid, piid)] = (time.monotonic(), sent_u16, False)
                pdus.extend(self.build_network_pdus_for_access(dst, access, ttl=ttl))
        return pdus
    def build_group_command_pdus(
        self,
        group_addr: int,
        *,
        siid: int = 2,
        piid: int = 1,
        value: Any = True,
        props: list[tuple[int, int, Any]] | None = None,
        onoff: bool | None = None,
        brightness_pct: int | None = None,
        color_temp_k: int | None = None,
        rgb_u32: int | None = None,
        color_piid: int | None = None,
        sig_hsl: bool = False,
        ttl: int = 7,
    ) -> list[bytes]:
        """Build unacknowledged AppKey-encrypted Mesh Network PDUs for a group address (`0xC000..0xFEFF`)."""
        if not self.keys_ready or not is_group_address(group_addr):
            return []
        pdus: list[bytes] = []
        used_explicit = False
        pct_scale = self._group_uses_pct_sig_lightness(group_addr)
        if onoff is not None:
            used_explicit = True
            access = OP_GEN_ONOFF_SET_UNACK + bytes([1 if _parse_bool(onoff) else 0, self.next_tid()])
            pdus.extend(self.build_network_pdus_for_access(group_addr, access, ttl=ttl))
        if brightness_pct is not None and color_temp_k is not None:
            used_explicit = True
            lightness_u16 = _pct_to_lightness(int(brightness_pct), "uint8", pct_scale=pct_scale)
            kelvin = max(800, min(20000, int(color_temp_k)))
            access = OP_CTL_SET_UNACK + _ST_HHhB_LE.pack(lightness_u16, kelvin, 0, self.next_tid())
            pdus.extend(self.build_network_pdus_for_access(group_addr, access, ttl=ttl))
        elif brightness_pct is not None:
            used_explicit = True
            lightness_u16 = _pct_to_lightness(int(brightness_pct), "uint8", pct_scale=pct_scale)
            access = OP_LIGHTNESS_SET_UNACK + _ST_HB_LE.pack(lightness_u16, self.next_tid())
            pdus.extend(self.build_network_pdus_for_access(group_addr, access, ttl=ttl))
        elif color_temp_k is not None:
            used_explicit = True
            kelvin = max(800, min(20000, int(color_temp_k)))
            access = OP_CTL_TEMP_SET_UNACK + _ST_HhB_LE.pack(kelvin, 0, self.next_tid())
            pdus.extend(self.build_network_pdus_for_access(group_addr, access, ttl=ttl))
        if rgb_u32 is not None:
            used_explicit = True
            if not isinstance(rgb_u32, bool):
                try:
                    rgb_val = int(rgb_u32)
                except (TypeError, ValueError):
                    rgb_val = -1
                if 0 <= rgb_val <= 0xFFFFFF:
                    c_piid = int(color_piid or 4)
                    rgb_rule = MeshSpecRule(siid=int(siid), piid=c_piid, fmt="uint32", index=0, notify="C5")
                    access = encode_property_set(rgb_rule, int(siid), c_piid, rgb_val, self.next_tid(), ack=False)
                    if access:
                        pdus.extend(self.build_network_pdus_for_access(group_addr, access, ttl=ttl))
                    if sig_hsl:
                        h16, s16, l16 = rgb24_to_hsl16(rgb_val)
                        if brightness_pct is not None and not isinstance(brightness_pct, bool):
                            l16 = _pct_to_lightness(int(brightness_pct), "uint8")
                        hsl_access = encode_hsl_set(l16, h16, s16, self.next_tid(), ack=False)
                        pdus.extend(self.build_network_pdus_for_access(group_addr, hsl_access, ttl=ttl))
        if props is not None:
            used_explicit = True
            for p_siid, p_piid, p_val in props:
                access = encode_property_set(None, int(p_siid), int(p_piid), p_val, self.next_tid(), ack=False)
                if access:
                    pdus.extend(self.build_network_pdus_for_access(group_addr, access, ttl=ttl))
        if not used_explicit:
            access = encode_property_set(None, int(siid), int(piid), value, self.next_tid(), ack=False)
            if access:
                pdus.extend(self.build_network_pdus_for_access(group_addr, access, ttl=ttl))
        return pdus
    def apply_group_command_state(
        self,
        dev: MeshDevice,
        *,
        now: float | None = None,
        siid: int = 2,
        piid: int = 1,
        value: Any = True,
        props: list[tuple[int, int, Any]] | None = None,
        onoff: bool | None = None,
        brightness_pct: int | None = None,
        color_temp_k: int | None = None,
        rgb_u32: int | None = None,
        color_piid: int | None = None,
    ) -> list[tuple[int, int, Any]]:
        """Apply optimistic state updates to a group device and return `(siid, piid, value)` pairs."""
        dev.last_seen = time.monotonic() if now is None else float(now)
        updates: list[tuple[int, int, Any]] = []
        if onoff is not None:
            updates.append((2, 1, _parse_bool(onoff)))
        if brightness_pct is not None and not isinstance(brightness_pct, bool):
            with contextlib.suppress(TypeError, ValueError):
                updates.append((2, 2, max(0, min(100, int(brightness_pct)))))
        if color_temp_k is not None and not isinstance(color_temp_k, bool):
            with contextlib.suppress(TypeError, ValueError):
                updates.append((2, 3, max(800, min(20000, int(color_temp_k)))))
        if rgb_u32 is not None and not isinstance(rgb_u32, bool):
            with contextlib.suppress(TypeError, ValueError):
                rgb_val = int(rgb_u32)
                if 0 <= rgb_val <= 0xFFFFFF:
                    updates.append((int(siid), int(color_piid or 4), rgb_val))
        if props is not None:
            for p_siid, p_piid, p_val in props:
                updates.append((int(p_siid), int(p_piid), p_val))
        if not updates:
            updates.append((int(siid), int(piid), value))
        for u_siid, u_piid, u_val in updates:
            dev.last_values[(u_siid, u_piid)] = u_val
        return updates
    def build_get_property_pdus(
        self,
        did: str,
        siid: int,
        piid: int,
        *,
        ttl: int = 7,
        dual_fallback: bool = False,
        force_dual: bool = False,
    ) -> list[bytes]:
        dev = self.devices_by_did.get(did)
        if dev is None or not self.keys_ready or dev.pri_address <= 0 or dev.is_group:
            return []
        pdus: list[bytes] = []
        for rule, dst in self._iter_property_targets(dev, siid, piid, dual_fallback=dual_fallback, force_dual=force_dual):
            pdus.extend(
                self.build_network_pdus_for_access(dst, encode_property_get(rule, siid, piid), ttl=ttl)
            )
        return pdus
    def _check_net_dedup(self, src: int, iv_index: int, seq: int, transport_pdu: bytes) -> bool:
        """Short LRU exact-duplicate filter across multiple ESP32 proxies (immune to tampered PDU poisoning)."""
        k = (iv_index, seq, src, transport_pdu)
        if k in self._net_dedup:
            self._net_dedup.move_to_end(k)
            return False
        self._net_dedup[k] = None
        if len(self._net_dedup) > _MAX_REPLAY_CACHE:
            self._net_dedup.popitem(last=False)
        return True
    def _check_replay(self, src: int, iv_index: int, seq_auth: int) -> bool:
        """Upper Transport RPL check with LRU eviction (called after MIC verification)."""
        prev = self._replay.get(src)
        cur = (iv_index, seq_auth)
        if prev is not None and cur <= prev:
            return False
        self._replay[src] = cur
        self._replay.move_to_end(src)
        if len(self._replay) > _MAX_REPLAY_CACHE:
            self._replay.popitem(last=False)
        return True
    def _prune_stale_segments(self, now: float) -> None:
        if not self._segs:
            return
        # SIG Mesh 3.5.3.3 Incomplete Timer >= 10s; emit one partial ack after 1.2s for incomplete unicast RX
        expired: list[tuple[int, int]] = []
        for k, b in self._segs.items():
            age = now - b.created_at
            if age > _SEG_TIMEOUT_S:
                expired.append(k)
            elif (
                _SEG_PARTIAL_ACK_AFTER_S <= age < _SEG_TIMEOUT_S
                and b.dst == self.unicast_address
                and 1 <= b.src <= 0x7FFF
                and not b.partial_ack_sent
            ):
                b.partial_ack_sent = True
                mask = sum(1 << i for i in b.parts)
                ack_pdu = self.build_segment_ack_pdu(b.src, b.seq_auth & 0x1FFF, mask)
                if ack_pdu:
                    self._pending_seg_acks.append(ack_pdu)
        for k in expired:
            self._segs.pop(k, None)
    def _handle_inbound_segment_ack(self, src: int, seq_zero: int, block_ack: int) -> None:
        self._prune_tx_segs(time.monotonic())
        tx_key = (src, seq_zero)
        tx_sess = self._tx_segs.get(tx_key)
        if tx_sess is None:
            return
        full_mask = (1 << len(tx_sess.segments)) - 1
        ack_bits = block_ack & full_mask
        if ack_bits == full_mask:
            self._tx_segs.pop(tx_key, None)
            return
        if tx_sess.retries < 2:
            tx_sess.retries += 1
            for i, seg_pdu in enumerate(tx_sess.segments):
                if not (ack_bits & (1 << i)):
                    self._pending_seg_acks.append(seg_pdu)
    def _probe_iv_index_from_adv(self, payload: bytes) -> DecryptedNetworkPdu | None:
        """Probe candidate IV Indexes on `0x2A` MIC failure using 64-bit dual-key authentication."""
        now = time.monotonic()
        if (now - self._last_iv_probe_ts) < 2.0 or len(self.app_key) != 16:
            return None
        self._last_iv_probe_ts = now
        ivi = (payload[0] >> 7) & 1

        def _try_iv(cand_iv: int) -> DecryptedNetworkPdu | None:
            cand_dec = decrypt_network_pdu(
                payload,
                nid=self.nid,
                enc_key=self.enc_key,
                priv_key=self.priv_key,
                iv_index=cand_iv,
                enc_ccm4=self._enc_ccm4,
                enc_ccm8=self._enc_ccm8,
                priv_enc=self._priv_enc,
                scratch_in=self._priv_in,
                scratch_out=self._priv_out,
            )
            if cand_dec is None or cand_dec.ctl or not cand_dec.transport_pdu:
                return None
            lt0 = cand_dec.transport_pdu[0]
            if (lt0 & 0x80) or not (lt0 & 0x40) or (lt0 & 0x3F) != self.aid:
                return None
            cand_acc = decrypt_access_payload(
                app_key=self.app_key,
                iv_index=cand_dec.iv_index,
                seq=cand_dec.seq,
                src=cand_dec.src,
                dst=cand_dec.dst,
                enc_access=cand_dec.transport_pdu[1:],
                aszmic=0,
                is_dev_key=False,
                ccm=self._app_ccm4,
            )
            return cand_dec if cand_acc is not None else None

        for cand_iv in range(self.iv_index + 1, self.iv_index + 9):
            if (cand_iv & 1) != ivi:
                continue
            cand_dec = _try_iv(cand_iv)
            if cand_dec is not None:
                self.iv_index = cand_iv
                self.iv_update_in_progress = False
                self.seq = 1
                self._raw_adv_dedup.clear()
                self._last_beacon22 = b""
                self.detected_iv_index = cand_iv
                self.suggested_iv_index = None
                return cand_dec

        if self.iv_index > 0:
            for cand_iv in range(min(self.iv_index, 5)):
                if (cand_iv & 1) != ivi:
                    continue
                if _try_iv(cand_iv) is not None:
                    self.suggested_iv_index = cand_iv
                    return None
        return None
