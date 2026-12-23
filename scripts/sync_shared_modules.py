#!/usr/bin/env python3
"""Verify embedded ESP32 C++ sources and single-source runtime shims for `custom_components/esphome_xiaomi_mesh`.

`xiaomi_mesh/` (and `esphome/components/xiaomi_mesh_adv/`) is the single source of truth;
`custom_components/esphome_xiaomi_mesh/` contains 18-line runtime delegating shims (resolved via
`_bootstrap.py` from `_lib/xiaomi_mesh` in HACS ZIP releases or `xiaomi_mesh/` in source/pip installs),
eliminating 20,000+ lines of dual-tree duplication in Git.

Usage:
  python3 scripts/sync_shared_modules.py --sync
  python3 scripts/sync_shared_modules.py --check
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
XM_DIR = ROOT / "xiaomi_mesh"
CC_DIR = ROOT / "custom_components" / "esphome_xiaomi_mesh"
ADV_DIR = ROOT / "esphome" / "components" / "xiaomi_mesh_adv"

SHARED_MODULE_PAIRS: tuple[tuple[str, str], ...] = (
    ("_native_loader.py", "core/_native_loader.py"),
    ("remote_catalog.py", "core/_remote_catalog.py"),
    ("protocol_core.py", "mesh/protocol_core.py"),
    ("mesh_crypto.py", "mesh/_mesh_crypto.py"),
    ("mesh_provisioner.py", "mesh/_mesh_provisioner.py"),
    ("mesh_self_heal.py", "mesh/_mesh_self_heal.py"),
    ("mibeacon.py", "mesh/_mibeacon.py"),
    ("miot_spec.py", "mesh/_miot_spec.py"),
    ("proximity_room.py", "mesh/_proximity_room.py"),
    ("esphome_api.py", "esphome/_esphome_api.py"),
    ("esphome_pool.py", "esphome/_esphome_pool.py"),
    ("deploy_gen.py", "esphome/_deploy_gen.py"),
    ("mi_cloud.py", "cloud/_mi_cloud.py"),
)


def render_shim(src_name: str) -> bytes:
    stem = Path(src_name).stem
    body = (
        f'"""Single-source runtime shim delegating to `xiaomi_mesh.{stem}` via `_bootstrap`."""\n'
        "from __future__ import annotations\n\n"
        "import importlib.util\n"
        "from pathlib import Path\n\n"
        "def _bind() -> None:\n"
        "    if __package__ and __package__.startswith('custom_components.esphome_xiaomi_mesh'):\n"
        "        from ..core._bootstrap import exec_shared_module\n"
        "    else:\n"
        "        bs_path = Path(__file__).resolve().parents[1] / 'core' / '_bootstrap.py'\n"
        "        spec = importlib.util.spec_from_file_location('_exm_bootstrap', bs_path)\n"
        "        assert spec is not None and spec.loader is not None\n"
        "        mod = importlib.util.module_from_spec(spec)\n"
        "        spec.loader.exec_module(mod)\n"
        "        exec_shared_module = mod.exec_shared_module\n"
        f"    exec_shared_module({stem!r}, globals())\n\n"
        "_bind()\n"
        "del _bind\n"
    )
    return body.encode("utf-8")


def _embedded_target_file() -> Path:
    emb = XM_DIR / "_deploy_gen_embedded.py"
    return emb if emb.is_file() else (XM_DIR / "deploy_gen.py")


def _sync_embedded_cpp(*, check_only: bool) -> bool:
    dg = _embedded_target_file()
    if not dg.is_file() or not ADV_DIR.is_dir():
        return False
    txt = dg.read_text(encoding="utf-8")
    new_txt = txt
    for const_name, fname in (
        ("_EMBEDDED_HEADER_H", "xiaomi_mesh_adv.h"),
        ("_EMBEDDED_CPP", "xiaomi_mesh_adv.cpp"),
    ):
        fpath = ADV_DIR / fname
        if not fpath.is_file():
            continue
        raw = fpath.read_text(encoding="utf-8")
        pattern = re.compile(rf"({const_name}\s*=\s*r?''')(.*?)('''\n)", re.S)
        new_txt, _ = pattern.subn(lambda m, r=raw: m.group(1) + r + m.group(3), new_txt, count=1)
    if new_txt != txt:
        if not check_only:
            dg.write_text(new_txt, encoding="utf-8")
        return True
    return False


def sync_shared_modules(*, check_only: bool = False) -> list[str]:
    """Return drifted relative target paths (or write canonical shims when `check_only=False`)."""
    drifted: list[str] = []
    if _sync_embedded_cpp(check_only=check_only):
        drifted.append("deploy_gen.py[embedded_cpp]")
    for src_name, dst_rel in SHARED_MODULE_PAIRS:
        src = XM_DIR / src_name
        if not src.is_file():
            drifted.append(f"missing:{src_name}")
            continue
        expected = render_shim(src_name)
        dst = CC_DIR / dst_rel
        dst_bytes = dst.read_bytes() if dst.is_file() else None
        if dst_bytes != expected:
            drifted.append(dst_rel)
            if not check_only:
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(expected)
    return drifted


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--sync", action="store_true", help="Write canonical single-source shims into custom_components/")
    group.add_argument("--check", action="store_true", help="Fail with exit code 1 if any shim or embedded C++ drifted")
    args = parser.parse_args(argv)
    check_only = bool(args.check) and not bool(args.sync)
    drifted = sync_shared_modules(check_only=check_only)
    if check_only:
        if drifted:
            print("Drifted shared modules:", ", ".join(drifted), file=sys.stderr)
            return 1
        print(f"OK: all {len(SHARED_MODULE_PAIRS)} single-source shims + embedded C++ are verified.")
        return 0
    print(f"Updated {len(drifted)} shim(s) across {len(SHARED_MODULE_PAIRS)} shared pairs.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
