"""Proximity-based room normalization and nearest-room inference for BLE & BLE Mesh devices."""
from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

_NORM_ROOM_RE = re.compile(r"[\s_\-·・/\\()（）]+")
_PRESERVE_SHI_SUFFIXES: tuple[str, ...] = ("浴室", "画室", "琴室", "茶室", "暗室")

__all__ = [
    "PeerRoomSample",
    "canonicalize_room_name",
    "infer_nearest_room",
    "normalize_room_key",
]


def normalize_room_key(name: str) -> str:
    """Return a normalized comparison key for matching equivalent room names."""
    s = _NORM_ROOM_RE.sub("", str(name or "").strip().lower())
    for suffix in ("房间", "room"):
        if len(s) > len(suffix) and s.endswith(suffix):
            s = s[: -len(suffix)]
            break
    if len(s) >= 3 and s.endswith("室") and not s.endswith(_PRESERVE_SHI_SUFFIXES):
        s = s[:-1]
    return s


def canonicalize_room_name(candidate: str, known_rooms: Iterable[str] = ()) -> str:
    """Match *candidate* to an existing room in *known_rooms* when equivalent."""
    cand = str(candidate or "").strip()[:64]
    if not cand:
        return ""
    rooms = [str(r or "").strip()[:64] for r in known_rooms if str(r or "").strip()]
    cand_cf = cand.casefold()
    for rname in rooms:
        if rname.casefold() == cand_cf:
            return rname
    cand_key = normalize_room_key(cand)
    if cand_key:
        for rname in rooms:
            if normalize_room_key(rname) == cand_key:
                return rname
    return cand


@dataclass(frozen=True, slots=True)
class PeerRoomSample:
    """Room and per-proxy EWMA RSSI vector for an already-placed peer device."""

    key: str
    room: str
    proxy_rssi: Mapping[str, float]


def _best_proxy_hit(scores: Mapping[str, float]) -> tuple[str, float] | None:
    best_k = ""
    best_v = -999.0
    found = False
    for k, raw_v in scores.items():
        if isinstance(raw_v, bool):
            continue
        ks = str(k or "").strip()
        if not ks:
            continue
        try:
            v = float(raw_v)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(v):
            continue
        if not found or v > best_v:
            best_k = ks
            best_v = v
            found = True
    return (best_k, best_v) if found else None


def _vote_room_from_peers(
    *,
    target_key: str,
    receiver_key: str,
    target_rssi: float,
    peers: Iterable[PeerRoomSample],
) -> str:
    votes: dict[str, float] = {}
    for peer in peers:
        if not peer.room or (target_key and peer.key == target_key) or not peer.proxy_rssi:
            continue
        best = _best_proxy_hit(peer.proxy_rssi)
        if best is None or best[0] != receiver_key:
            continue
        weight = 1.0 / (1.0 + abs(best[1] - target_rssi) / 8.0)
        votes[peer.room] = votes.get(peer.room, 0.0) + weight
    if not votes:
        return ""
    return max(votes.items(), key=lambda kv: kv[1])[0]


def infer_nearest_room(
    *,
    target_key: str = "",
    proxy_scores: Mapping[str, float],
    proxy_rooms: Mapping[str, str] | None = None,
    peers: Iterable[PeerRoomSample] = (),
    known_rooms: Iterable[str] = (),
) -> tuple[str, str] | None:
    """Infer ``(room_name, reason)`` from strongest remote proxy/scanner or RSSI peer vote."""
    if not proxy_scores:
        return None
    remote: dict[str, float] = {}
    local: dict[str, float] = {}
    for raw_k, raw_v in proxy_scores.items():
        if isinstance(raw_v, bool):
            continue
        k = str(raw_k or "").strip()
        if not k:
            continue
        try:
            v = float(raw_v)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(v):
            continue
        if k in ("local", "ha_bluetooth"):
            local[k] = v
        else:
            remote[k] = v

    peer_list = tuple(peers)
    p_rooms = proxy_rooms or {}
    chosen_room = ""
    chosen_why = ""

    if remote:
        best_p, best_rssi = max(remote.items(), key=lambda kv: kv[1])
        direct_room = str(p_rooms.get(best_p) or "").strip()
        if direct_room:
            chosen_room = direct_room
            chosen_why = f"proxy:{best_p} ({best_rssi:.0f} dBm)"
        else:
            voted = _vote_room_from_peers(
                target_key=target_key,
                receiver_key=best_p,
                target_rssi=best_rssi,
                peers=peer_list,
            )
            if voted:
                chosen_room = voted
                chosen_why = f"nearby@{best_p} ({best_rssi:.0f} dBm)"
    elif local:
        loc_k, loc_rssi = max(local.items(), key=lambda kv: kv[1])
        voted = _vote_room_from_peers(
            target_key=target_key,
            receiver_key=loc_k,
            target_rssi=loc_rssi,
            peers=peer_list,
        )
        if voted:
            chosen_room = voted
            chosen_why = f"nearby@{loc_k} ({loc_rssi:.0f} dBm)"

    if not chosen_room:
        return None
    canon = canonicalize_room_name(chosen_room, known_rooms)
    return (canon or chosen_room), chosen_why
