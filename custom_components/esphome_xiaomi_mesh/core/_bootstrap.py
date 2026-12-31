"""Single-source-of-truth runtime loader for `esphome_xiaomi_mesh`.

Resolves shared runtime modules from bundled `_lib/xiaomi_mesh` (in HACS ZIP releases)
or repository/installed `xiaomi_mesh` (in standalone/add-on/dev checkouts) without
duplicating 20,000+ lines across `custom_components/esphome_xiaomi_mesh/`.
"""
from __future__ import annotations

import functools
import importlib.abc
import importlib.machinery
import importlib.util
import platform
import sys
from pathlib import Path
from typing import Any

_CC_ROOT = Path(__file__).resolve().parents[1]


def resolve_xiaomi_mesh_dir() -> Path | None:
    """Locate bundled `_lib/xiaomi_mesh`, repository `xiaomi_mesh`, or installed `xiaomi_mesh`."""
    vendored = _CC_ROOT / "_lib" / "xiaomi_mesh"
    if (vendored / "__init__.py").is_file():
        return vendored
    repo_xm = _CC_ROOT.parents[1] / "xiaomi_mesh"
    if (repo_xm / "__init__.py").is_file():
        return repo_xm
    spec = importlib.util.find_spec("xiaomi_mesh")
    if spec is not None and spec.origin:
        return Path(spec.origin).resolve().parent
    return None


class _VendoredXiaomiMeshFinder(importlib.abc.MetaPathFinder):
    """Scoped PEP 451 finder mapping `xiaomi_mesh` to `_lib/xiaomi_mesh` without polluting `sys.path`."""

    def find_spec(
        self,
        fullname: str,
        path: Any = None,
        target: Any = None,
    ) -> importlib.machinery.ModuleSpec | None:
        if fullname != "xiaomi_mesh" and not fullname.startswith("xiaomi_mesh."):
            return None
        vendored_root = _CC_ROOT / "_lib"
        pkg_dir = vendored_root / "xiaomi_mesh"
        if not (pkg_dir / "__init__.py").is_file():
            return None
        rel_parts = fullname.split(".")
        candidate_pkg = vendored_root.joinpath(*rel_parts)
        if (candidate_pkg / "__init__.py").is_file():
            return importlib.util.spec_from_file_location(
                fullname,
                candidate_pkg / "__init__.py",
                submodule_search_locations=[str(candidate_pkg)],
            )
        candidate_mod = candidate_pkg.with_suffix(".py")
        if candidate_mod.is_file():
            return importlib.util.spec_from_file_location(fullname, candidate_mod)
        return None


def install_vendored_finder() -> None:
    if not any(type(f).__name__ == "_VendoredXiaomiMeshFinder" for f in sys.meta_path):
        sys.meta_path.insert(0, _VendoredXiaomiMeshFinder())


def _install_wheel_native_loader_fallback(target_globals: dict[str, Any]) -> None:
    """Minimal wheel/extension loader when `custom_components/` is copied raw without `_lib`."""

    def native_platform_tag() -> str:
        raw_arch = platform.machine().lower()
        arch = "x86_64" if raw_arch in ("amd64", "x86_64") else (
            ("arm64" if sys.platform == "darwin" else "aarch64")
            if raw_arch in ("arm64", "aarch64")
            else ("armv7l" if raw_arch.startswith("armv7") else raw_arch)
        )
        if sys.platform == "darwin":
            return f"darwin_{arch}"
        if sys.platform.startswith("linux"):
            libc = "musl" if "musl" in (platform.libc_ver()[0] or "").lower() else "gnu"
            return f"linux_{arch}_{libc}"
        return f"{sys.platform}_{arch}"

    @functools.lru_cache(maxsize=1)
    def load_native() -> Any:
        existing = sys.modules.get("xiaomi_mesh_native")
        if existing is not None:
            return existing
        cand = _CC_ROOT / "_native" / f"xiaomi_mesh_native.{native_platform_tag()}.abi3.so"
        if cand.is_file():
            loader = importlib.machinery.ExtensionFileLoader("xiaomi_mesh_native", str(cand))
            spec = importlib.util.spec_from_loader("xiaomi_mesh_native", loader)
            if spec is not None:
                mod = importlib.util.module_from_spec(spec)
                sys.modules["xiaomi_mesh_native"] = mod
                try:
                    loader.exec_module(mod)
                except BaseException:
                    # Do not leave a half-initialized extension behind: the next
                    # setup/reload must retry the real loader rather than return
                    # a poisoned module from sys.modules.
                    sys.modules.pop("xiaomi_mesh_native", None)
                    raise
                return mod
        import xiaomi_mesh_native as mod  # type: ignore[import-not-found]
        sys.modules.setdefault("xiaomi_mesh_native", mod)
        return mod

    target_globals["native_platform_tag"] = native_platform_tag
    target_globals["load_native"] = load_native


def exec_shared_module(module_stem: str, target_globals: dict[str, Any]) -> None:
    """Execute `xiaomi_mesh/<module_stem>.py` inside `target_globals`, preserving independent module state."""
    install_vendored_finder()
    xm_dir = resolve_xiaomi_mesh_dir()
    if xm_dir is None:
        if module_stem == "_native_loader":
            _install_wheel_native_loader_fallback(target_globals)
            return
        raise ImportError(
            f"Cannot locate bundled _lib/xiaomi_mesh or installed xiaomi_mesh package for {module_stem!r}"
        )
    src_path = xm_dir / f"{module_stem}.py"
    if not src_path.is_file():
        raise FileNotFoundError(f"Shared xiaomi_mesh module not found: {src_path}")
    target_globals["__xiaomi_mesh_dir__"] = str(xm_dir)
    target_globals["__xiaomi_mesh_source__"] = str(src_path)
    code = compile(src_path.read_bytes(), str(src_path), "exec")
    exec(code, target_globals)


install_vendored_finder()
