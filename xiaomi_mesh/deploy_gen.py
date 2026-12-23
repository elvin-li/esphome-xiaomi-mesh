"""ESPHome `xiaomi_mesh_adv` firmware YAML generator, offline ZIP bundler, and Docker proxy generator."""
from __future__ import annotations

import base64
import io
import re
import secrets
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_NODE_NAME_RE = re.compile(r"[^a-z0-9-]+")
_B64_32_RE = re.compile(r"^[A-Za-z0-9+/]{43}=$")
_SECRET_REF_RE = re.compile(r"^!secret[ \t]+[A-Za-z0-9_.-]+$")
_SAFE_IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,254}$")


@dataclass(frozen=True, slots=True)
class BoardProfile:
    """Hardware profile for generating an ESPHome `xiaomi_mesh_adv` node configuration."""

    key: str
    label: str
    board: str
    variant: str
    network: str = "wifi"
    ethernet_block: str = ""


BOARD_PROFILES: dict[str, BoardProfile] = {
    "esp32dev": BoardProfile(
        key="esp32dev",
        label="ESP32 通用开发板 (ESP32-WROOM / esp32dev)",
        board="esp32dev",
        variant="esp32",
    ),
    "esp32c3": BoardProfile(
        key="esp32c3",
        label="ESP32-C3 SuperMini / DevKitM (esp32-c3-devkitm-1)",
        board="esp32-c3-devkitm-1",
        variant="esp32c3",
    ),
    "esp32s3": BoardProfile(
        key="esp32s3",
        label="ESP32-S3 DevKitC (esp32-s3-devkitc-1)",
        board="esp32-s3-devkitc-1",
        variant="esp32s3",
    ),
    "esp32c6": BoardProfile(
        key="esp32c6",
        label="ESP32-C6 DevKitC (esp32-c6-devkitc-1)",
        board="esp32-c6-devkitc-1",
        variant="esp32c6",
    ),
    "xiao_esp32c3": BoardProfile(
        key="xiao_esp32c3",
        label="Seeed Studio XIAO ESP32-C3",
        board="seeed_xiao_esp32c3",
        variant="esp32c3",
    ),
    "xiao_esp32s3": BoardProfile(
        key="xiao_esp32s3",
        label="Seeed Studio XIAO ESP32-S3",
        board="seeed_xiao_esp32s3",
        variant="esp32s3",
    ),
    "m5stack_atom": BoardProfile(
        key="m5stack_atom",
        label="M5Stack Atom Lite / Matrix (m5stack-atom)",
        board="m5stack-atom",
        variant="esp32",
    ),
    "wt32_eth01": BoardProfile(
        key="wt32_eth01",
        label="WT32-ETH01 有线以太网 + ESP32 蓝牙代理",
        board="wt32-eth01",
        variant="esp32",
        network="ethernet",
        ethernet_block=(
            "ethernet:\n"
            "  type: LAN8720\n"
            "  mdc_pin: GPIO23\n"
            "  mdio_pin: GPIO18\n"
            "  clk:\n"
            "    pin: GPIO0\n"
            "    mode: CLK_EXT_IN\n"
            "  phy_addr: 1\n"
            "  power_pin: GPIO16\n"
        ),
    ),
    "olimex_poe": BoardProfile(
        key="olimex_poe",
        label="Olimex ESP32-POE-ISO 有线 PoE 蓝牙代理",
        board="esp32-poe-iso",
        variant="esp32",
        network="ethernet",
        ethernet_block=(
            "ethernet:\n"
            "  type: LAN8720\n"
            "  mdc_pin: GPIO23\n"
            "  mdio_pin: GPIO18\n"
            "  clk:\n"
            "    pin: GPIO17\n"
            "    mode: CLK_OUT\n"
            "  phy_addr: 0\n"
            "  power_pin: GPIO12\n"
        ),
    ),
}

import pathlib as _dg_pl
_dg_ep = _dg_pl.Path(globals().get('__xiaomi_mesh_dir__') or __file__).resolve()
if _dg_ep.is_file(): _dg_ep = _dg_ep.parent
exec(compile((_dg_ep / '_deploy_gen_embedded.py').read_bytes(), str(_dg_ep / '_deploy_gen_embedded.py'), 'exec'), globals())
_EMBEDDED_COMPONENT_FILES: dict[str, str] = {
    "__init__.py": _EMBEDDED_INIT_PY,
    "xiaomi_mesh_adv.h": _EMBEDDED_HEADER_H,
    "xiaomi_mesh_adv.cpp": _EMBEDDED_CPP,
}


def generate_noise_psk() -> str:
    """Generate a random 32-byte base64 Noise encryption key for ESPHome `api.encryption.key`."""
    return base64.b64encode(secrets.token_bytes(32)).decode("ascii")


def _sanitize_node_name(raw: str) -> str:
    cleaned = _NODE_NAME_RE.sub("-", (raw or "").strip().lower()).strip("-")
    if not cleaned:
        return "xiaomi-mesh-adv-proxy"
    return cleaned[:31].rstrip("-") or "xiaomi-mesh-adv-proxy"


def _yaml_scalar(value: str, *, escape_esphome_dollar: bool = False) -> str:
    """Format a safe single-line double-quoted YAML scalar."""
    out: list[str] = ['"']
    for ch in value:
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif code < 0x20 or code == 0x7F:
            out.append(f"\\x{code:02x}")
        elif escape_esphome_dollar and ch == "$":
            out.append("$$")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _yaml_secret_or_scalar(value: str, default_secret: str) -> str:
    stripped = (value or "").strip()
    if not stripped:
        return default_secret
    if _SECRET_REF_RE.fullmatch(stripped):
        return stripped
    return _yaml_scalar(stripped, escape_esphome_dollar=True)


def _safe_int(value: Any, default: int, lo: int, hi: int) -> int:
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return default
        value = stripped
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, parsed))


def _load_component_files() -> dict[str, str]:
    repo_comp = Path(__file__).resolve().parent.parent / "esphome" / "components" / "xiaomi_mesh_adv"
    if repo_comp.is_dir():
        loaded: dict[str, str] = {}
        for fname in _EMBEDDED_COMPONENT_FILES:
            fpath = repo_comp / fname
            if fpath.is_file():
                loaded[fname] = fpath.read_text(encoding="utf-8")
        if len(loaded) == len(_EMBEDDED_COMPONENT_FILES):
            return loaded
    return dict(_EMBEDDED_COMPONENT_FILES)


def generate_esphome_adv_yaml(
    *,
    board_profile: str = "esp32dev",
    node_name: str = "xiaomi-mesh-adv-proxy",
    friendly_name: str = "Xiaomi Mesh ADV Proxy",
    mode: str = "full",
    source_mode: str = "github",
    api_syntax: str = "actions",
    wifi_ssid: str = "",
    wifi_password: str = "",
    api_key: str = "",
    ota_password: str = "",
    tx_duration_ms: int = 120,
    repeat_count: int = 1,
    active_scan: bool = True,
) -> dict[str, Any]:
    """Build ESPHome YAML (full node config or minimal snippet) with Noise key generation."""
    prof = BOARD_PROFILES.get(board_profile, BOARD_PROFILES["esp32dev"])
    safe_name = _sanitize_node_name(node_name)
    safe_friendly = (friendly_name or "").strip() or "Xiaomi Mesh ADV Proxy"
    eff_mode = "snippet" if str(mode).strip().lower() == "snippet" else "full"
    eff_source = "offline_local" if str(source_mode).strip().lower() in ("offline_local", "local", "offline") else "github"
    eff_syntax = "services" if str(api_syntax).strip().lower() == "services" else "actions"
    dur = _safe_int(tx_duration_ms, 120, 20, 500)
    reps = _safe_int(repeat_count, 1, 1, 5)

    resolved_key = (api_key or "").strip()
    if resolved_key and not _B64_32_RE.fullmatch(resolved_key) and not _SECRET_REF_RE.fullmatch(resolved_key):
        resolved_key = ""
    if eff_mode == "full" and not resolved_key:
        resolved_key = generate_noise_psk()

    if eff_source == "offline_local":
        ext_block = (
            "external_components:\n"
            "  - source:\n"
            "      type: local\n"
            "      path: my_components\n"
            "    components: [xiaomi_mesh_adv]\n"
        )
    else:
        ext_block = (
            "external_components:\n"
            "  - source: github://elvin-li/esphome-xiaomi-mesh@main\n"
            "    components: [xiaomi_mesh_adv]\n"
        )

    if eff_syntax == "services":
        api_block = (
            "  # 经典格式 (api.services)，适用于较早版本的 ESPHome 编译环境\n"
            "  services:\n"
            "    - service: send_mesh_pdu\n"
            "      variables:\n"
            "        pdu_hex: string\n"
            "      then:\n"
            "        - lambda: |-\n"
            "            id(xiaomi_mesh_adv_tx).send_mesh_pdu_hex(pdu_hex);\n"
        )
    else:
        api_block = (
            "  # ESPHome 2025/2026 标准 actions 写法\n"
            "  actions:\n"
            "    - action: send_mesh_pdu\n"
            "      variables:\n"
            "        pdu_hex: string\n"
            "      then:\n"
            "        - lambda: |-\n"
            "            id(xiaomi_mesh_adv_tx).send_mesh_pdu_hex(pdu_hex);\n"
        )

    adv_block = (
        "xiaomi_mesh_adv:\n"
        "  id: xiaomi_mesh_adv_tx\n"
        f"  tx_duration_ms: {dur}\n"
        f"  repeat_count: {reps}\n"
    )

    if eff_mode == "snippet":
        yaml_text = (
            "# 将以下片段合并到现有 ESP32 YAML（确保 esp32.framework.type 为 esp-idf）\n"
            "esp32:\n"
            f"  board: {prof.board}\n"
            "  framework:\n"
            "    type: esp-idf\n\n"
            "api:\n"
            f"{api_block}\n"
            f"{ext_block}\n"
            "esp32_ble_tracker:\n"
            "  scan_parameters:\n"
            f"    active: {'true' if active_scan else 'false'}\n"
            "    interval: 320ms\n"
            "    window: 160ms\n\n"
            "bluetooth_proxy:\n"
            "  active: true\n\n"
            f"{adv_block}"
        )
    else:
        if prof.network == "ethernet" and prof.ethernet_block:
            net_block = prof.ethernet_block
        else:
            ssid_val = _yaml_secret_or_scalar(wifi_ssid, "!secret wifi_ssid")
            pwd_val = _yaml_secret_or_scalar(wifi_password, "!secret wifi_password")
            net_block = f"wifi:\n  ssid: {ssid_val}\n  password: {pwd_val}\n"
        key_val = resolved_key if _SECRET_REF_RE.fullmatch(resolved_key) else _yaml_scalar(resolved_key)
        ota_val = _yaml_secret_or_scalar(ota_password, "!secret ota_password")

        yaml_text = (
            "# ESPHome Xiaomi BLE Mesh 发射代理固件（支持 0x2A 广播直发与标准 bluetooth_proxy）\n"
            "substitutions:\n"
            f"  name: {safe_name}\n"
            f"  friendly_name: {_yaml_scalar(safe_friendly, escape_esphome_dollar=True)}\n\n"
            "esphome:\n"
            "  name: ${name}\n"
            "  friendly_name: ${friendly_name}\n\n"
            "esp32:\n"
            f"  board: {prof.board}\n"
            "  framework:\n"
            "    type: esp-idf\n\n"
            f"{net_block}\n"
            "logger:\n\n"
            "api:\n"
            "  encryption:\n"
            f"    key: {key_val}\n"
            f"{api_block}\n"
            "ota:\n"
            "  - platform: esphome\n"
            f"    password: {ota_val}\n\n"
            f"{ext_block}\n"
            "esp32_ble_tracker:\n"
            "  scan_parameters:\n"
            f"    active: {'true' if active_scan else 'false'}\n"
            "    interval: 320ms\n"
            "    window: 160ms\n\n"
            "bluetooth_proxy:\n"
            "  active: true\n\n"
            f"{adv_block}"
        )

    return {
        "ok": True,
        "node_name": safe_name,
        "board_profile": prof.key,
        "board": prof.board,
        "variant": prof.variant,
        "network": prof.network,
        "mode": eff_mode,
        "source_mode": eff_source,
        "api_syntax": eff_syntax,
        "api_key": resolved_key,
        "yaml": yaml_text,
    }


def build_offline_component_zip(
    *,
    yaml_content: str = "",
    node_name: str = "xiaomi-mesh-adv-proxy",
) -> bytes:
    """Build an in-memory offline ZIP containing `my_components/xiaomi_mesh_adv/` and README."""
    comp_files = _load_component_files()
    safe_name = _sanitize_node_name(node_name)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fname, content in comp_files.items():
            zf.writestr(f"my_components/xiaomi_mesh_adv/{fname}", content)
        readme = (
            "ESPHome 离线组件部署说明 (xiaomi_mesh_adv)\n"
            "====================================\n\n"
            "1. 将压缩包内的 `my_components/` 目录上传到 ESPHome 配置根目录（例如 `/config/esphome/my_components/`）。\n"
            "2. 在节点 YAML 中配置本地组件源：\n\n"
            "   external_components:\n"
            "     - source:\n"
            "         type: local\n"
            "         path: my_components\n"
            "       components: [xiaomi_mesh_adv]\n\n"
            "3. 保存后点击 Install 编译烧录（framework.type 必须为 esp-idf）。\n"
        )
        zf.writestr("README.txt", readme)
        if yaml_content.strip():
            zf.writestr(f"{safe_name}.yaml", yaml_content)
    return buf.getvalue()


def generate_docker_proxy_compose(
    *,
    proxy_name: str = "N1-BLE-Proxy",
    adapter: str = "hci0",
    port: int = 6053,
    psk: str = "",
    tx_duration_ms: int = 120,
    image: str = "ghcr.io/elvin-li/esphome-xiaomi-mesh:ble",
) -> dict[str, Any]:
    """Generate a ready-to-run `docker-compose.proxy.yml` snippet for Linux/N1 hosts."""
    safe_port = _safe_int(port, 6053, 1, 65535)
    safe_tx = _safe_int(tx_duration_ms, 120, 20, 500)
    raw_psk = (psk or "").strip()
    if raw_psk and not _B64_32_RE.fullmatch(raw_psk):
        eff_psk = generate_noise_psk()
    else:
        eff_psk = raw_psk or generate_noise_psk()
    safe_adapter = (adapter or "hci0").strip() or "hci0"
    safe_name = (proxy_name or "Linux-BLE-Proxy").strip() or "Linux-BLE-Proxy"
    slug_name = _NODE_NAME_RE.sub("-", safe_name.lower()).strip("-")[:32].rstrip("-")
    container_name = (
        f"xiaomi-mesh-ble-proxy-{slug_name}"
        if slug_name and slug_name not in ("linux-ble-proxy", "n1-ble-proxy", "ble-proxy", "xiaomi-mesh-ble-proxy")
        else "xiaomi-mesh-ble-proxy"
    )
    eff_image = (image or "ghcr.io/elvin-li/esphome-xiaomi-mesh:ble").strip() or "ghcr.io/elvin-li/esphome-xiaomi-mesh:ble"
    if not _SAFE_IMAGE_RE.fullmatch(eff_image):
        eff_image = "ghcr.io/elvin-li/esphome-xiaomi-mesh:ble"

    compose_yaml = (
        "services:\n"
        "  xiaomi-mesh-ble-proxy:\n"
        f"    image: {eff_image}\n"
        f"    container_name: {container_name}\n"
        "    restart: unless-stopped\n"
        "    network_mode: host\n"
        "    cap_add:\n"
        "      - NET_RAW\n"
        "      - NET_ADMIN\n"
        "    volumes:\n"
        "      - /run/dbus:/run/dbus:ro\n"
        "    environment:\n"
        "      EXM_MODE: proxy\n"
        f"      EXM_PROXY_HOST: 0.0.0.0\n"
        f"      EXM_PROXY_PORT: \"{safe_port}\"\n"
        f"      EXM_PROXY_NAME: {_yaml_scalar(safe_name, escape_esphome_dollar=True)}\n"
        f"      EXM_PROXY_PSK: {_yaml_scalar(eff_psk, escape_esphome_dollar=True)}\n"
        f"      EXM_BLE_ADAPTER: {_yaml_scalar(safe_adapter, escape_esphome_dollar=True)}\n"
        f"      EXM_PROXY_TX_MS: \"{safe_tx}\"\n"
        "      EXM_PROXY_MDNS: \"true\"\n"
    )
    return {
        "ok": True,
        "proxy_name": safe_name,
        "port": safe_port,
        "psk": eff_psk,
        "adapter": safe_adapter,
        "tx_duration_ms": safe_tx,
        "yaml": compose_yaml,
    }
