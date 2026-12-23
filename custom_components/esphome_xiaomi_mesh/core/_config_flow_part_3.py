from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('..config_flow', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

_LOGGER = logging.getLogger(__name__)
_QR_MANAGER = MiCloudQrManager()
_MDNS_CACHE: tuple[float, list[Any]] = (0.0, [])
_MDNS_CACHE_TTL_S = 30.0
_MDNS_QUICK_TIMEOUT_S = 0.35
_NONE_DISPLAY = "—"
