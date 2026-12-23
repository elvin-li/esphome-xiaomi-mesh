from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.mesh_crypto', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _MeshEngineSplitMixin3:
    __slots__ = ()

    def _process_network_pdu(self, payload: bytes, *, source_bearer: str) -> list[dict]:
        dec = decrypt_network_pdu(
            payload,
            nid=self.nid,
            enc_key=self.enc_key,
            priv_key=self.priv_key,
            iv_index=self.iv_index,
            enc_ccm4=self._enc_ccm4,
            enc_ccm8=self._enc_ccm8,
            priv_enc=self._priv_enc,
            scratch_in=self._priv_in,
            scratch_out=self._priv_out,
        )
        if dec is None:
            if source_bearer == "adv_0x2a":
                dec = self._probe_iv_index_from_adv(payload)
            if dec is None:
                if source_bearer == "adv_0x2a":
                    self.rx_adv_mic_failed += 1
                    self.rx_adv_unmatched += 1
                return []
        if source_bearer == "adv_0x2a":
            self.rx_adv_decrypted += 1
            self._raw_adv_dedup[payload] = (dec.src, dec.ttl)
            if len(self._raw_adv_dedup) > _MAX_RAW_ADV_DEDUP:
                self._raw_adv_dedup.popitem(last=False)
        if not dec.transport_pdu or dec.src == self.unicast_address:
            return []
        if dec.ctl:
            if (
                dec.dst == self.unicast_address
                and len(dec.transport_pdu) >= 7
                and (dec.transport_pdu[0] & 0x7F) == 0x00
                and self._check_net_dedup(dec.src, dec.iv_index, dec.seq, dec.transport_pdu)
            ):
                seq_zero = (_ST_U16_BE.unpack_from(dec.transport_pdu, 1)[0] >> 2) & 0x1FFF
                block_ack = _ST_U32_BE.unpack_from(dec.transport_pdu, 3)[0]
                self._handle_inbound_segment_ack(dec.src, seq_zero, block_ack)
            return []
        if not self._check_net_dedup(dec.src, dec.iv_index, dec.seq, dec.transport_pdu):
            return []

        lt0 = dec.transport_pdu[0]
        seg = bool(lt0 & 0x80)
        akf = bool(lt0 & 0x40)
        aid = lt0 & 0x3F
        is_dev_key = False
        upper_key = self.app_key
        if akf:
            if aid != self.aid:
                if source_bearer == "adv_0x2a":
                    self.rx_adv_app_failed += 1
                return []
        else:
            if aid != 0:
                return []
            dkey = self.dev_keys_by_addr.get(dec.src)
            if not dkey:
                return []
            is_dev_key = True
            upper_key = dkey

        if not seg:
            prev_rpl = self._replay.get(dec.src)
            if prev_rpl is not None and (dec.iv_index, dec.seq) <= prev_rpl:
                return []
            access = decrypt_access_payload(
                app_key=upper_key,
                iv_index=dec.iv_index,
                seq=dec.seq,
                src=dec.src,
                dst=dec.dst,
                enc_access=dec.transport_pdu[1:],
                aszmic=0,
                is_dev_key=is_dev_key,
                ccm=None if is_dev_key else self._app_ccm4,
            )
            if access is None:
                if source_bearer == "adv_0x2a" and not is_dev_key:
                    self.rx_adv_app_failed += 1
                return []
            if not self._check_replay(dec.src, dec.iv_index, dec.seq):
                return []
            decoded = decode_access_message(dec.src, dec.dst, access)
            if decoded is not None:
                decoded["bearer"] = source_bearer
                decoded["ttl"] = dec.ttl
                return [decoded]
            return []

        if len(dec.transport_pdu) < 5:
            return []
        hdr24 = int.from_bytes(dec.transport_pdu[1:4], "big")
        szmic = (hdr24 >> 23) & 1
        seq_zero = (hdr24 >> 10) & 0x1FFF
        seg_o = (hdr24 >> 5) & 0x1F
        seg_n = hdr24 & 0x1F
        if seg_o > seg_n:
            return []
        now = time.monotonic()
        if self._segs:
            self._prune_stale_segments(now)
        key = (dec.src, seq_zero)
        buf = self._segs.get(key)
        if buf is None:
            seq_auth = (dec.seq & ~0x1FFF) | seq_zero
            if seq_auth > dec.seq:
                seq_auth -= 0x2000
                if seq_auth < 0:
                    return []
            prev_rpl = self._replay.get(dec.src)
            if prev_rpl is not None and (dec.iv_index, seq_auth) <= prev_rpl:
                return []
            if len(self._segs) >= _MAX_SEG_SESSIONS:
                self._segs.popitem(last=False)
            buf = _SegBuffer(
                src=dec.src,
                dst=dec.dst,
                iv_index=dec.iv_index,
                seq_auth=seq_auth,
                aid=aid,
                szmic=szmic,
                seg_n=seg_n,
                ttl=dec.ttl,
                is_dev_key=is_dev_key,
                created_at=now,
            )
            self._segs[key] = buf
        else:
            if (
                buf.iv_index != dec.iv_index
                or buf.dst != dec.dst
                or buf.seg_n != seg_n
                or buf.szmic != szmic
                or buf.aid != aid
                or buf.is_dev_key != is_dev_key
            ):
                return []
        buf.parts[seg_o] = dec.transport_pdu[4:]
        if len(buf.parts) < buf.seg_n + 1:
            return []
        self._segs.pop(key, None)
        full_enc = b"".join(buf.parts[i] for i in range(buf.seg_n + 1))
        seg_key = self.dev_keys_by_addr.get(buf.src, b"") if buf.is_dev_key else self.app_key
        if len(seg_key) != 16:
            return []
        seg_ccm = None if buf.is_dev_key else (self._app_ccm8 if buf.szmic else self._app_ccm4)
        access = decrypt_access_payload(
            app_key=seg_key,
            iv_index=buf.iv_index,
            seq=buf.seq_auth,
            src=buf.src,
            dst=buf.dst,
            enc_access=full_enc,
            aszmic=buf.szmic,
            is_dev_key=buf.is_dev_key,
            ccm=seg_ccm,
        )
        if access is None:
            if source_bearer == "adv_0x2a" and not buf.is_dev_key:
                self.rx_adv_app_failed += 1
            return []
        if not self._check_replay(buf.src, buf.iv_index, buf.seq_auth):
            return []
        if buf.dst == self.unicast_address and 1 <= buf.src <= 0x7FFF:
            block_ack = (1 << (buf.seg_n + 1)) - 1
            ack_pdu = self.build_segment_ack_pdu(buf.src, buf.seq_auth & 0x1FFF, block_ack)
            if ack_pdu:
                self._pending_seg_acks.append(ack_pdu)
        decoded = decode_access_message(buf.src, buf.dst, access)
        if decoded is not None:
            decoded["bearer"] = source_bearer
            decoded["ttl"] = buf.ttl
            return [decoded]
        return []
    def ingest_adv_mesh_pdu(self, net_pdu: bytes) -> list[dict]:
        """Decrypt a passive `AD Type 0x2A` Mesh Message broadcast received via ESPHome proxy."""
        self.last_adv_dedup_hit = None
        if not self.keys_ready or not net_pdu:
            return []
        self.rx_adv_pdus += 1
        if len(net_pdu) < 14 or (net_pdu[0] & 0x7F) != (self.nid & 0x7F):
            self.rx_adv_unmatched += 1
            self.rx_adv_foreign_nid += 1
            return []
        raw_key = net_pdu if type(net_pdu) is bytes else bytes(net_pdu)
        hit = self._raw_adv_dedup.get(raw_key)
        if hit is not None:
            self._raw_adv_dedup.move_to_end(raw_key)
            self.last_adv_dedup_hit = hit
            return []
        return self._process_network_pdu(raw_key, source_bearer="adv_0x2a")
    def ingest_adv_beacon(self, beacon: bytes) -> dict | None:
        """Process a passive `AD Type 0x2B` Secure Network Beacon to track IV Index & IV Update state."""
        if not self.keys_ready or len(beacon) < 22 or beacon[0] != 0x01:
            return None
        b22 = beacon if (type(beacon) is bytes and len(beacon) == 22) else bytes(beacon[:22])
        if b22 == self._last_beacon22:
            flags = b22[1]
            return {
                "flags": flags,
                "key_refresh": bool(flags & 0x01),
                "iv_update": bool(flags & 0x02),
                "iv_index": _ST_U32_BE.unpack_from(b22, 10)[0],
            }
        info = verify_secure_network_beacon(b22, self.network_id, self.beacon_key)
        if info is None:
            return None
        self._last_beacon22 = b22
        new_iv = int(info["iv_index"])
        iv_upd = bool(info["iv_update"])
        # SIG Mesh 3.10.5.1: ignore beacons behind current IV or >42 steps ahead (IV Recovery bound)
        if new_iv < self.iv_index or new_iv > self.iv_index + 42:
            return info
        if new_iv > self.iv_index:
            self.iv_index = new_iv
            self.iv_update_in_progress = iv_upd
            self._raw_adv_dedup.clear()
            if not iv_upd:
                self.seq = 1
        elif self.iv_update_in_progress and not iv_upd:
            # Transition IV Update in Progress -> Normal Operation resets SEQ on new IV Index
            self.iv_update_in_progress = False
            self.seq = 1
        return info
    def ingest_proxy_pdu(self, mtype: int, payload: bytes) -> list[dict]:
        """Process one complete reassembled GATT Proxy PDU `(mtype, payload)`."""
        if not self.keys_ready or not payload:
            return []
        self.rx_pdus += 1

        if mtype == PROXY_MSG_BEACON:
            info = self.ingest_adv_beacon(payload)
            if info is not None:
                return [{"kind": "mesh_beacon", "iv_index": self.iv_index, "iv_update": self.iv_update_in_progress}]
            return []

        if mtype == PROXY_MSG_CONFIG:
            dec = decrypt_network_pdu(
                payload,
                nid=self.nid,
                enc_key=self.enc_key,
                priv_key=self.priv_key,
                iv_index=self.iv_index,
                is_proxy_config=True,
                enc_ccm4=self._enc_ccm4,
                enc_ccm8=self._enc_ccm8,
                priv_enc=self._priv_enc,
                scratch_in=self._priv_in,
                scratch_out=self._priv_out,
            )
            if dec is not None and len(dec.transport_pdu) >= 4 and dec.transport_pdu[0] == PROXY_CFG_FILTER_STATUS:
                return [
                    {
                        "kind": "proxy_filter_status",
                        "filter_type": dec.transport_pdu[1],
                        "list_size": _ST_U16_BE.unpack_from(dec.transport_pdu, 2)[0],
                    }
                ]
            return []

        if mtype != PROXY_MSG_NETWORK:
            return []
        return self._process_network_pdu(payload, source_bearer="gatt_proxy")
    def ingest_proxy_chunk(self, chunk: bytes) -> list[dict]:
        """Process one incoming `0x2ADE` GATT Proxy notification chunk via default SAR assembler."""
        if not self.keys_ready:
            return []
        assembled = self._sar.feed(chunk)
        if assembled is None:
            return []
        mtype, payload = assembled
        return self.ingest_proxy_pdu(mtype, payload)
    def resolve_decoded_event(self, evt: dict, now: float) -> tuple[MeshDevice | None, list[dict], dict | None]:
        """Translate a decoded Mesh Access event into `(device, property_updates, event_dict)`."""
        dev, props, ev_out, _meta_changed, _removed = self.resolve_decoded_event_with_meta(evt, now)
        return dev, props, ev_out
