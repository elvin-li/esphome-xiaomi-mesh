# ESPHome Xiaomi Mesh Integration Standards

These rules apply to all AI agents and contributors working on `custom_components/esphome_xiaomi_mesh/` and `xiaomi_mesh/`.

## 1. Latest Home Assistant Docs & Core Source First — Minimum Floor `2026.9.0`

- **Verify against latest HA first**: Before designing, coding, or refactoring integration features, consult the latest Home Assistant Developer Documentation (`https://developers.home-assistant.io/`) and inspect the installed Home Assistant Core source (`homeassistant` package in the active Python environment).
- **Minimum HA floor is `2026.9.0`**:
  - Update and synchronize the minimum version from `2024.1.0` to `2026.9.0` in `hacs.json` (`"homeassistant": "2026.9.0"`), `README.md`, and packaging/tests.
  - **Never** add `"homeassistant"` to `custom_components/esphome_xiaomi_mesh/manifest.json` (`hassfest` forbids unknown manifest keys; keep keys sorted alphabetically after `"domain"` and `"name"`).
- **Adopt HA `2026.9+` native APIs and drop legacy patterns**:
  - Migrate coordinator storage from `hass.data[DOMAIN][entry.entry_id]` to typed `ConfigEntry[XiaomiMeshCoordinator]` (`entry.runtime_data`).
  - Use `async_forward_entry_setups` / `async_unload_platforms`, `has_entity_name = True`, `translation_key`, `EntityDescription`, `homeassistant.helpers.*` directly, and non-blocking async I/O.
  - Remove any pre-`2026.9` compatibility fallbacks or version probes whenever touching related modules.

## 2. Organize Same-Type `.py` Modules as Python Subpackages

- Avoid keeping many flat underscore-prefixed `.py` files directly under `custom_components/esphome_xiaomi_mesh/`.
- **Keep HA root contract files at `custom_components/esphome_xiaomi_mesh/`**:
  - `__init__.py`, `manifest.json`, `config_flow.py`, `const.py`, `strings.json`, `translations/`, and thin platform entry modules (`binary_sensor.py`, `event.py`, `light.py`, `number.py`, `select.py`, `sensor.py`, `switch.py`).
- **Group cohesive internal modules into directory-based Python packages** with explicit `__init__.py` interfaces:
  - `mesh/` (`_mesh_crypto.py`, `_mesh_provisioner.py`, `_mibeacon.py`, `_miot_spec.py`, `_miot_mesh_catalog.json.gz`)
  - `esphome/` (`_esphome_api.py`, `_esphome_pool.py`)
  - `cloud/` (`_mi_cloud.py`)
  - `core/` (`coordinator.py`, `_entity_base.py`)
- Use static relative imports (`from .mesh import ...`) so no synchronous `importlib.import_module` runs on the event loop, and keep `pyproject.toml` / HACS / Docker packaging aligned with all subpackages and `.json.gz` package data.
