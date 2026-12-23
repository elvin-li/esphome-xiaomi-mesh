from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.miot_spec', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

_NATIVE = load_native()
_CATALOG_BUNDLED_URNS = _NATIVE.catalog_bundled_urns
_CATALOG_HAS_TEMPLATE = _NATIVE.catalog_has_template
_CATALOG_COUNTS = _NATIVE.catalog_counts
_CATALOG_LOOKUP_MODEL_URN = _NATIVE.catalog_lookup_model_urn
_CATALOG_ALL_MODELS = _NATIVE.catalog_all_models
_CATALOG_LOOKUP_TEMPLATE_BY_URN = _NATIVE.catalog_lookup_template_by_urn
_CATALOG_CLEAR_CACHE = _NATIVE.catalog_clear_cache
_NATIVE_IS_MAINS_OCCUPANCY = getattr(_NATIVE, "is_mains_occupancy_model", None)
_NATIVE_IS_SLEEPY_MESH = getattr(_NATIVE, "is_sleepy_mesh_device", None)
_NATIVE_ATOMIC_WRITE = getattr(_NATIVE, "atomic_write_if_changed", None)
