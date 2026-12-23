from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.test_hacs_integration', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

def _restore_modules(saved: dict[str, Any]) -> None:
    for mod_name in list(sys.modules.keys()):
        if mod_name.startswith("custom_components.esphome_xiaomi_mesh"):
            sys.modules.pop(mod_name, None)
    for name, orig in saved.items():
        if orig is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = orig
