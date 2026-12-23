"""Shared PEP-552 bytecode-cached module-part loader for split parent modules."""
from __future__ import annotations

import importlib.util
import marshal
import os
import pathlib
import struct
import sys
import threading
from types import CodeType
from typing import Any

_MAGIC = importlib.util.MAGIC_NUMBER
_CODE_CACHE: dict[str, tuple[int, int, CodeType]] = {}


def _load_code(part_path: pathlib.Path) -> CodeType:
    path_str = str(part_path)
    st = os.stat(path_str)
    mtime_ns = st.st_mtime_ns
    size = st.st_size
    cached = _CODE_CACHE.get(path_str)
    if cached is not None and cached[0] == mtime_ns and cached[1] == size:
        return cached[2]

    header = _MAGIC + struct.pack("<III", 0, int(st.st_mtime) & 0xFFFFFFFF, size & 0xFFFFFFFF)
    pyc_path: str | None = None
    try:
        pyc_path = importlib.util.cache_from_source(path_str)
        pyc_st = os.stat(pyc_path)
        if pyc_st.st_mtime_ns >= mtime_ns and pyc_st.st_size > 16:
            with open(pyc_path, "rb") as fp:
                raw_pyc = fp.read()
            if raw_pyc[:16] == header:
                code = marshal.loads(raw_pyc[16:])
                if isinstance(code, CodeType):
                    _CODE_CACHE[path_str] = (mtime_ns, size, code)
                    return code
    except Exception:
        pass

    with open(path_str, "rb") as fp:
        src = fp.read()
    code = compile(src, path_str, "exec")
    _CODE_CACHE[path_str] = (mtime_ns, size, code)

    if pyc_path and not sys.dont_write_bytecode:
        tmp_path = f"{pyc_path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            pyc_dir = os.path.dirname(pyc_path)
            os.makedirs(pyc_dir, exist_ok=True)
            with open(tmp_path, "wb") as fp:
                fp.write(header)
                marshal.dump(code, fp)
            os.replace(tmp_path, pyc_path)
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            if not isinstance(sys.exc_info()[1], OSError):
                raise
    return code


def load_split_part(part: str, g: dict[str, Any]) -> None:
    """Execute ``<parent_dir>/<part>.py`` (or ``core/<part>.py``) in parent globals ``g``."""
    base = pathlib.Path(g.get("__xiaomi_mesh_dir__") or g["__file__"]).resolve()
    if base.is_file() or base.suffix == ".py":
        base = base.parent
    part_path = base / f"{part}.py"
    if not part_path.is_file() and (base / "core" / f"{part}.py").is_file():
        part_path = base / "core" / f"{part}.py"
    code = _load_code(part_path)
    prev = g.get("__load_split_active__")
    g["__load_split_active__"] = True
    try:
        exec(code, g)
    finally:
        if prev is None:
            g.pop("__load_split_active__", None)
        else:
            g["__load_split_active__"] = prev
