"""Self-contained HTML/CSS/JS template for the ESPHome Xiaomi Mesh Bridge Web UI."""
from __future__ import annotations

def _load_split_part(_part: str, _g: dict) -> None:
    import pathlib as _pl
    _base = _pl.Path(_g.get("__xiaomi_mesh_dir__") or _g["__file__"]).resolve()
    if _base.is_file():
        _base = _base.parent
    _p = _base / f"{_part}.py"
    _prev = _g.get("__load_split_active__")
    _g["__load_split_active__"] = True
    try:
        exec(compile(_p.read_bytes(), str(_p), "exec"), _g)
    finally:
        if _prev is None:
            _g.pop("__load_split_active__", None)
        else:
            _g["__load_split_active__"] = _prev


import gzip
import hashlib
import html as html_lib
import threading

from .. import __version__, deploy_gen


def _build_board_options_html() -> str:
    opts: list[str] = []
    for prof in deploy_gen.BOARD_PROFILES.values():
        opts.append(
            f'<option value="{html_lib.escape(prof.key)}" data-network="{html_lib.escape(prof.network)}">'
            f"{html_lib.escape(prof.label)}</option>"
        )
    return "".join(opts)


_load_split_part('_template_str_1', globals())
_load_split_part('_template_str_2', globals())
_load_split_part('_template_str_3', globals())
_load_split_part('_template_str_4', globals())
_load_split_part('_template_str_5', globals())
_load_split_part('_template_str_6', globals())
_load_split_part('_template_str_7', globals())
_load_split_part('_template_str_8', globals())
_load_split_part('_template_str_9', globals())
_load_split_part('_template_str_10', globals())
_RAW_INDEX_HTML = _STR__RAW_INDEX_HTML_1 + _STR__RAW_INDEX_HTML_2 + _STR__RAW_INDEX_HTML_3 + _STR__RAW_INDEX_HTML_4 + _STR__RAW_INDEX_HTML_5 + _STR__RAW_INDEX_HTML_6 + _STR__RAW_INDEX_HTML_7 + _STR__RAW_INDEX_HTML_8 + _STR__RAW_INDEX_HTML_9 + _STR__RAW_INDEX_HTML_10

_INDEX_HTML = _RAW_INDEX_HTML.replace("__EXM_VERSION__", __version__).replace(
    "__EXM_BOARD_OPTIONS__", _build_board_options_html()
)
del _RAW_INDEX_HTML

_INDEX_CACHE_LOCK = threading.Lock()
_INDEX_HTML_GZIP: bytes | None = None
_INDEX_HTML_ETAG: str = ""


def _get_index_gzip_and_etag() -> tuple[bytes, str]:
    global _INDEX_HTML_GZIP, _INDEX_HTML_ETAG
    gz = _INDEX_HTML_GZIP
    if gz is not None:
        return gz, _INDEX_HTML_ETAG
    with _INDEX_CACHE_LOCK:
        if _INDEX_HTML_GZIP is None:
            raw = _INDEX_HTML.encode("utf-8")
            _INDEX_HTML_GZIP = gzip.compress(raw, compresslevel=9)
            _INDEX_HTML_ETAG = f'W/"idx-{__version__}-{hashlib.blake2b(raw, digest_size=6).hexdigest()}"'
        return _INDEX_HTML_GZIP, _INDEX_HTML_ETAG


_INDEX_HTML_GZIP, _INDEX_HTML_ETAG = _get_index_gzip_and_etag()
