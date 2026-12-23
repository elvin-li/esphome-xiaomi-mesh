"""Single-source runtime shim delegating to `xiaomi_mesh.mesh_provisioner` via `_bootstrap`."""
from __future__ import annotations

import importlib.util
from pathlib import Path

def _bind() -> None:
    if __package__ and __package__.startswith('custom_components.esphome_xiaomi_mesh'):
        from ..core._bootstrap import exec_shared_module
    else:
        bs_path = Path(__file__).resolve().parents[1] / 'core' / '_bootstrap.py'
        spec = importlib.util.spec_from_file_location('_exm_bootstrap', bs_path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        exec_shared_module = mod.exec_shared_module
    exec_shared_module('mesh_provisioner', globals())

_bind()
del _bind
