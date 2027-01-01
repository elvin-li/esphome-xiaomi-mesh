"""Regression tests for the current audit fixes in the decode lane."""
from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest

from xiaomi_mesh.mibeacon import MiBeaconCounterTracker, decode_bthome_v2_service_data


def _actions(result) -> list[str]:
    if result is None:
        return []
    return [str(value) for key, value, _component, _meta in result.items if key == "action"]


def test_counterless_trigger_uses_short_retransmission_window() -> None:
    tracker = MiBeaconCounterTracker()
    # Version 2 + trigger-based, no packet-id object, single button event.
    raw = bytes((0x44, 0x3A, 0x01))

    assert _actions(decode_bthome_v2_service_data(raw, "AA:BB:CC:DD:EE:FF", counter_tracker=tracker, now=100.0)) == ["single"]
    # A duplicate from a second proxy is still suppressed.
    assert decode_bthome_v2_service_data(raw, "AA:BB:CC:DD:EE:FF", counter_tracker=tracker, now=101.0) is None
    # A real repeated press is accepted after the short radio retransmission window.
    assert _actions(decode_bthome_v2_service_data(raw, "AA:BB:CC:DD:EE:FF", counter_tracker=tracker, now=101.6)) == ["single"]


def test_packet_id_keeps_strong_duplicate_identity() -> None:
    tracker = MiBeaconCounterTracker()
    first = bytes((0x44, 0x00, 0x07, 0x3A, 0x01))
    next_packet = bytes((0x44, 0x00, 0x08, 0x3A, 0x01))

    assert _actions(decode_bthome_v2_service_data(first, "AA:BB:CC:DD:EE:01", counter_tracker=tracker, now=10.0)) == ["single"]
    assert decode_bthome_v2_service_data(first, "AA:BB:CC:DD:EE:01", counter_tracker=tracker, now=12.0) is None
    assert _actions(decode_bthome_v2_service_data(next_packet, "AA:BB:CC:DD:EE:01", counter_tracker=tracker, now=12.1)) == ["single"]


def test_hacs_native_loader_removes_half_initialized_module(tmp_path: Path) -> None:
    bootstrap_path = (
        Path(__file__).parents[1]
        / "custom_components"
        / "esphome_xiaomi_mesh"
        / "core"
        / "_bootstrap.py"
    )
    spec = importlib.util.spec_from_file_location("_test_esphome_xiaomi_mesh_bootstrap", bootstrap_path)
    assert spec is not None and spec.loader is not None
    bootstrap = importlib.util.module_from_spec(spec)

    missing = object()
    saved_native = sys.modules.get("xiaomi_mesh_native", missing)
    saved_meta_path = list(sys.meta_path)
    try:
        # Load the bootstrap module directly so this unit test does not import the
        # Home Assistant integration package or leak its finder into later tests.
        spec.loader.exec_module(bootstrap)
        target: dict[str, object] = {}
        bootstrap._install_wheel_native_loader_fallback(target)
        native_platform_tag = target["native_platform_tag"]
        load_native = target["load_native"]
        assert callable(native_platform_tag) and callable(load_native)

        native_dir = tmp_path / "_native"
        native_dir.mkdir()
        (native_dir / f"xiaomi_mesh_native.{native_platform_tag()}.abi3.so").write_bytes(b"broken")

        class BrokenLoader:
            def exec_module(self, _module) -> None:
                raise RuntimeError("broken extension")

        sys.modules.pop("xiaomi_mesh_native", None)
        with (
            patch.object(bootstrap, "_CC_ROOT", tmp_path),
            patch.object(bootstrap.importlib.machinery, "ExtensionFileLoader", return_value=BrokenLoader()),
            patch.object(bootstrap.importlib.util, "spec_from_loader", return_value=object()),
            patch.object(
                bootstrap.importlib.util,
                "module_from_spec",
                return_value=types.ModuleType("xiaomi_mesh_native"),
            ),
        ):
            with pytest.raises(RuntimeError, match="broken extension"):
                load_native()

        assert "xiaomi_mesh_native" not in sys.modules
    finally:
        sys.meta_path[:] = saved_meta_path
        if saved_native is missing:
            sys.modules.pop("xiaomi_mesh_native", None)
        else:
            sys.modules["xiaomi_mesh_native"] = saved_native
