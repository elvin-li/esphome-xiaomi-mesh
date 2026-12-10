"""Zero-dependency Web UI & REST/SSE API (:18090) for esphome-xiaomi-mesh."""
from __future__ import annotations

from .handlers import _normalize_req_path, create_web_server, start_web_thread
from .template import _INDEX_HTML, _INDEX_HTML_ETAG, _INDEX_HTML_GZIP, _get_index_gzip_and_etag

__all__ = [
    "_INDEX_HTML",
    "_INDEX_HTML_ETAG",
    "_INDEX_HTML_GZIP",
    "_get_index_gzip_and_etag",
    "_normalize_req_path",
    "create_web_server",
    "start_web_thread",
]
