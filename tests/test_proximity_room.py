"""Tests for RSSI proximity-based room normalization and inference."""
from __future__ import annotations

import unittest

from xiaomi_mesh.proximity_room import (
    PeerRoomSample,
    canonicalize_room_name,
    infer_nearest_room,
    normalize_room_key,
)


class TestProximityRoom(unittest.TestCase):
    def test_normalize_and_canonicalize(self) -> None:
        self.assertEqual(normalize_room_key(" Living Room "), "living")
        self.assertEqual(normalize_room_key("主卧室"), "主卧")
        self.assertEqual(normalize_room_key("浴室"), "浴室")
        self.assertEqual(
            canonicalize_room_name("living room", ["Living Room", "Bedroom"]),
            "Living Room",
        )
        self.assertEqual(canonicalize_room_name("书房", ["Living Room"]), "书房")
        self.assertEqual(canonicalize_room_name("", ["Living Room"]), "")

    def test_strongest_remote_proxy_area_wins(self) -> None:
        res = infer_nearest_room(
            target_key="AA:BB:CC:00:00:01",
            proxy_scores={"proxy_living": -52.0, "proxy_bedroom": -78.0, "local": -45.0},
            proxy_rooms={"proxy_living": "Living Room", "proxy_bedroom": "Bedroom"},
            known_rooms=["Living Room", "Bedroom"],
        )
        self.assertEqual(res, ("Living Room", "proxy:proxy_living (-52 dBm)"))

    def test_peer_rssi_similarity_vote_when_proxy_has_no_area(self) -> None:
        peers = [
            PeerRoomSample(
                key="peer_bed_1",
                room="Bedroom",
                proxy_rssi={"p1": -55.0, "p2": -82.0},
            ),
            PeerRoomSample(
                key="peer_bed_2",
                room="Bedroom",
                proxy_rssi={"p1": -57.0, "p2": -80.0},
            ),
            PeerRoomSample(
                key="peer_liv_1",
                room="Living Room",
                proxy_rssi={"p1": -84.0, "p2": -52.0},
            ),
        ]
        res = infer_nearest_room(
            target_key="target_new",
            proxy_scores={"p1": -56.0, "p2": -81.0},
            proxy_rooms={},
            peers=peers,
            known_rooms=["Bedroom", "Living Room"],
        )
        self.assertEqual(res, ("Bedroom", "nearby@p1 (-56 dBm)"))

    def test_local_peer_fallback_and_unmatched_rejection(self) -> None:
        peers = [
            PeerRoomSample(key="p1", room="Study", proxy_rssi={"local": -58.0}),
        ]
        res = infer_nearest_room(
            target_key="t1",
            proxy_scores={"local": -60.0},
            proxy_rooms={},
            peers=peers,
        )
        self.assertEqual(res, ("Study", "nearby@local (-60 dBm)"))

        self.assertIsNone(infer_nearest_room(target_key="t2", proxy_scores={}, proxy_rooms={}, peers=peers))
        self.assertIsNone(
            infer_nearest_room(
                target_key="t3",
                proxy_scores={"p_unmatched": -60.0},
                proxy_rooms={},
                peers=peers,
            )
        )


if __name__ == "__main__":
    unittest.main()
