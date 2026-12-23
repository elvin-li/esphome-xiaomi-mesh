"""HTTP/1.1 keep-alive request handlers & REST API routing for the Web UI."""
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


import asyncio
import concurrent.futures
import contextlib
import gzip
import hmac
import inspect
import ipaddress
import json
import logging
import os
import secrets
import socket
import stat
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlparse

from .. import deploy_gen
from ..key_store import normalize_mac, parse_address
from ..mesh_crypto import is_group_address
from .sse import handle_sse_stream
from .template import _INDEX_HTML, _get_index_gzip_and_etag

if TYPE_CHECKING:
    from ..app import BridgeApp
_load_split_part('_handlers_part_1', globals())
_load_split_part('_handlers_part_2', globals())


def start_web_thread(server: ThreadingHTTPServer) -> threading.Thread:
    t = threading.Thread(target=server.serve_forever, name="web-ui", daemon=True)
    t.start()
    return t
