from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.mesh_crypto', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _MeshEngineSplitMixin5:
    __slots__ = ()

    def recent_onboarding_candidates(self, now: float | None = None, *, window_s: float = 120.0) -> list[dict]:
        """Cluster recent unmapped/unsaved switch-press hits into onboarding candidates."""
        ref_now = time.monotonic() if now is None else float(now)
        win = max(1.0, float(window_s))
        active: list[dict[str, Any]] = []
        for h in self.recent_unknown_sources.values():
            src = int(h["src"])
            if self.is_provisioner_address(src):
                continue
            occ = self.addr_to_dev.get(src)
            if occ is not None and occ[0].saved:
                continue
            if (ref_now - float(h["ts"])) <= win:
                active.append(h)
        if not active:
            return []

        active.sort(key=lambda item: float(item["ts"]), reverse=True)
        remaining: dict[int, dict[str, Any]] = {int(h["src"]): h for h in active}
        candidates: list[dict] = []

        for anchor_hit in active:
            anchor = int(anchor_hit["src"])
            if anchor not in remaining:
                continue
            cluster_mac = str(anchor_hit.get("mac") or "")
            anchor_cat = str(anchor_hit.get("category") or "switch")
            matched: list[dict[str, Any]] = [anchor_hit]
            for h in active:
                h_src = int(h["src"])
                if h_src == anchor or h_src not in remaining:
                    continue
                if abs(h_src - anchor) > 3:
                    continue
                h_mac = str(h.get("mac") or "")
                if cluster_mac and h_mac and h_mac != cluster_mac:
                    continue
                h_cat = str(h.get("category") or "switch")
                same_mac = bool(cluster_mac and h_mac and h_mac == cluster_mac)
                if not _categories_compatible(anchor_cat, h_cat, same_mac=same_mac):
                    continue
                if not cluster_mac and h_mac:
                    cluster_mac = h_mac
                matched.append(h)

            matched.sort(key=lambda item: int(item["src"]))
            while len(matched) > 1 and (int(matched[-1]["src"]) - int(matched[0]["src"])) > 3:
                if abs(int(matched[0]["src"]) - anchor) >= abs(int(matched[-1]["src"]) - anchor):
                    matched.pop(0)
                else:
                    matched.pop()

            for m in matched:
                remaining.pop(int(m["src"]), None)

            lo = int(matched[0]["src"])
            hi = int(matched[-1]["src"])
            cat = anchor_cat
            best_prio = _CATEGORY_PRIORITY.get(cat, 0)
            mac = cluster_mac
            miot_gangs = 1
            saw_miot = False
            saw_sig = False
            latest_hit = max(matched, key=lambda item: float(item["ts"]))
            for m in matched:
                m_cat = str(m.get("category") or "switch")
                m_prio = _CATEGORY_PRIORITY.get(m_cat, 0)
                if m_prio > best_prio:
                    best_prio = m_prio
                    cat = m_cat
                if not mac and m.get("mac"):
                    mac = str(m["mac"])
                if m.get("saw_miot"):
                    saw_miot = True
                if m.get("saw_sig"):
                    saw_sig = True
                for s_id in m.get("siids") or ():
                    if isinstance(s_id, int) and 2 <= s_id <= 9:
                        miot_gangs = max(miot_gangs, s_id - 1)

            if saw_miot and saw_sig:
                proto = "auto"
            elif saw_miot:
                proto = "miot"
            elif saw_sig:
                proto = "sig"
            else:
                proto = "auto"

            latest_ts = float(latest_hit["ts"])
            candidates.append(
                {
                    "did": str(matched[0].get("did") or f"mesh_{lo:04x}"),
                    "pri_address": lo,
                    "pri_address_hex": f"0x{lo:04X}",
                    "ele_num": max(1, hi - lo + 1, miot_gangs if cat in ("switch", "plug") else 1),
                    "mac": mac,
                    "category": cat,
                    "proto": proto,
                    "channels_seen": [f"0x{int(m['src']):04X}" for m in matched],
                    "last_seen": latest_ts,
                    "age_s": round(max(0.0, ref_now - latest_ts), 1),
                    "rssi": latest_hit.get("rssi", -75),
                    "bearer": str(latest_hit.get("bearer") or ""),
                    "proxy": str(latest_hit.get("proxy") or ""),
                    "summary": str(latest_hit.get("summary") or ""),
                }
            )

        candidates.sort(key=lambda item: float(item["last_seen"]), reverse=True)
        return candidates
