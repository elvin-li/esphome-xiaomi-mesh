"""HTTP/1.1 keep-alive request handlers & REST API routing for the Web UI."""
from __future__ import annotations

from xiaomi_mesh._split_loader import load_split_part as _load_split_part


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
