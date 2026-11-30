# ESPHome Xiaomi BLE Mesh

> **用普通的 ESPHome 蓝牙代理（ESP32）直接搞定小米蓝牙 Mesh 1.0 / 2.0 与 MiBeacon（0xFE95），像 BTHome 一样原生、本地、零专有网关接入 Home Assistant！**

[![Tests](https://github.com/elvin-li/esphome-xiaomi-mesh/actions/workflows/tests.yml/badge.svg)](https://github.com/elvin-li/esphome-xiaomi-mesh/actions/workflows/tests.yml)
[![Docker](https://github.com/elvin-li/esphome-xiaomi-mesh/actions/workflows/docker-publish.yml/badge.svg)](https://github.com/elvin-li/esphome-xiaomi-mesh/actions/workflows/docker-publish.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

*English summary at the bottom.*

---

## 核心特性

- **零固件魔改，直接复用标准 ESPHome `bluetooth_proxy`**：家中已有的 ESP32 / ESP32-S3 / ESP32-C3 蓝牙代理无需单独刷写专有固件，**与 Home Assistant / BTHome 完美共存**。
- **双通道覆盖 Mesh 1.0 & Mesh 2.0**：
  1. **GATT Proxy (`0x1828` / `0x2ADD` / `0x2ADE`)**：自动匹配属于你自家网络的 `NetworkID = k3(NetKey)`，在多个 ESP32 代理间按 RSSI 选优并自动故障切换，通过家中任意一个常电小米 Mesh 灯/开关/插座实现全屋 Mesh 双向高速控制与状态回传。
  2. **被动 `AD Type 0x2B` Mesh 广播实时解密 + `0x2A` IV Index 追踪**：所有 ESPHome 代理收到的原始 `0x2B` Mesh 广播帧实时汇总、去重、本地解密，电池/单火设备状态无需 GATT 连接也能毫秒级上报。
  3. **可选 `0x2B` ADV-Bearer 主动发包组件 (`esphome/components/xiaomi_mesh_adv`)**：针对「全屋 0 个常电 Mesh 代理节点，只有电池/单火设备」的极端场景，只需在 ESPHome YAML 引入该外部组件即可直发 `0x2B` Mesh 控制广播。
- **同时内置 MiBeacon (`0xFE95` v2–v5) 本地解密**：温湿度、光照、门窗、人体、水浸、烟雾、燃气、无线开关按键事件一次搞定。
- **完整协议栈，极简依赖**：
  - 纯 Python 实现 ESPHome Native API (`:6053`) — 同时支持 **明文** 与 **Noise 加密 (`Noise_NNpsk0_25519_ChaChaPoly_SHA256`)**、mDNS 自动发现 (`_esphomelib._tcp.local.`)。
  - 严格遵循 Bluetooth SIG Mesh Profile v1.0.1（`s1/k1/k2/k3/k4`、AES-CCM、Privacy 混淆、SAR 分包重组、分段传输）+ SIG 照明/开关模型 (`0x8201`–`0x8266`) + 小米 `0x038F` Vendor Model MIoT-Spec (`0xC1`–`0xCB`)。
  - 仅依赖 `cryptography` 一个三方库（可选 `bleak` 支持本机 USB 蓝牙适配器）。

---

## 架构总览

```mermaid
flowchart LR
  subgraph Devices["小米 BLE / Mesh 设备"]
    M1["常电 Mesh 灯 / 开关 / 插座<br/>(0x1828 GATT Proxy + 中继)"]
    M2["单火开关 / Mesh 传感器<br/>(0x2B Mesh ADV)"]
    MB["温湿度 / 门磁 / 人体 / 按键<br/>(0xFE95 MiBeacon)"]
  end

  subgraph Proxies["普通 ESP32 (标准 ESPHome bluetooth_proxy)"]
    E1["客厅 ESP32<br/>active: true"]
    E2["卧室 ESP32<br/>active: true"]
    E3["可选: xiaomi_mesh_adv<br/>(无常电节点时直发 0x2B)"]
  end

  subgraph Core["esphome-xiaomi-mesh"]
    HACS["方式 A: HACS 原生集成<br/>(直接复用 HA Bluetooth 栈)"]
    BR["方式 B/C: Docker / HAOS Add-on<br/>(纯 Python ESPHome API + Web UI :18090 + HA MQTT)"]
  end

  M1 <-->|"GATT 0x1828"| E1
  M2 -->|"AD 0x2B"| E2
  MB -->|"0xFE95"| E1
  MB -->|"0xFE95"| E2
  E3 -.->|"可选 0x2B TX"| M2
  E1 <--> Core
  E2 <--> Core
  E3 <--> Core
  Core <--> HA["Home Assistant<br/>light / switch / sensor / binary_sensor"]
```

---

## 三种部署方式（任选其一）

### 方式 A：Home Assistant HACS 原生集成（最推荐）

**最大优势**：直接接入 Home Assistant 内置的 `bluetooth` 栈，**零配置自动复用你在 HA 中已接入的所有 ESPHome Bluetooth Proxy 和本机蓝牙适配器**，无需再填 ESP32 IP 或 Noise 密钥！

1. 在 HACS → **自定义存储库** 中添加 `https://github.com/elvin-li/esphome-xiaomi-mesh`（类别选择 **Integration**）。
2. 安装 **ESPHome Xiaomi BLE Mesh** 并重启 Home Assistant。
3. 进入 **设置 → 设备与服务 → 添加集成 → ESPHome Xiaomi BLE Mesh**，填入 `NetKey` + `AppKey`（或一键粘贴 XiaomiHub / 网关导出 JSON，或留空生成本地离线密钥）。

### 方式 B：Docker / Docker Compose（带独立 Web UI + HA MQTT 自动发现）

适合希望独立运行、多平台部署、或希望通过 **被动 `0x2B` + 可选 `xiaomi_mesh_adv` 直发** 获得完整功能的用户：

```bash
docker compose up -d
```

打开浏览器访问 `http://<你的IP>:18090`：
1. 点击 **mDNS 扫描** 一键发现局域网内所有 ESPHome 蓝牙代理（或手动填写 IP + Noise 密钥）。
2. 填入或一键导入 Mesh `NetKey` / `AppKey` 与设备列表。
3. 填入 Home Assistant MQTT Broker 地址，设备秒级自动出现在 Home Assistant。

### 方式 C：Home Assistant OS 加载项（Add-on）

1. 在 Home Assistant → **设置 → 加载项 → 加载项商店 → 仓库** 添加 `https://github.com/elvin-li/esphome-xiaomi-mesh`。
2. 安装并启动 **ESPHome Xiaomi BLE Mesh**，点击 **打开 Web UI** 完成配置。

---

## ESPHome 配置示例

### 1. 标准蓝牙代理（推荐，95%+ 家庭适用，零自定义代码）

完整配置见 [`esphome/examples/stock_bluetooth_proxy.yaml`](esphome/examples/stock_bluetooth_proxy.yaml)：

```yaml
esp32_ble_tracker:
  scan_parameters:
    active: true
    interval: 1100ms
    window: 1100ms

bluetooth_proxy:
  active: true
```

### 2. 可选：启用 `0x2B` ADV-Bearer 主动直发（全屋无常电 Mesh 节点时使用）

完整配置见 [`esphome/examples/adv_bearer_proxy.yaml`](esphome/examples/adv_bearer_proxy.yaml)，无需修改任何标准代理行为，只需额外加入 `xiaomi_mesh_adv` 外部组件：

```yaml
external_components:
  - source: github://elvin-li/esphome-xiaomi-mesh@main
    path: esphome/components
    components: [xiaomi_mesh_adv]

xiaomi_mesh_adv:
  id: xiaomi_mesh_adv_tx
  tx_duration_ms: 80

api:
  services:
    - service: send_mesh_pdu
      variables:
        pdu_hex: string
      then:
        - lambda: |-
            id(xiaomi_mesh_adv_tx).send_mesh_pdu_hex(pdu_hex);
```

---

## 关于密钥（为什么不能像纯明文 BTHome 那样完全零密钥？）

与开放明文广播的 BTHome 不同，小米蓝牙 Mesh 1.0 / 2.0 与新版 MiBeacon 强制采用 **AES-128-CCM** 端到端加密：
- **Mesh 控制与解密** 需要网络的 `NetKey`（16 字节）+ `AppKey`（16 字节）以及设备单播地址 `pri_address`。
- **MiBeacon 加密传感器** 需要设备对应的 `beaconkey` / `bindkey`（16 字节）。

你可以通过以下任意一种方式获取并导入：
1. **已有 [XiaomiHub](https://github.com/elvin-li/xiaomihub) / Xiaomi Gateway 3 / 已 Root 网关**：直接将导出的 JSON 粘贴到 Web UI 或 HACS 配置向导中一键导入（自动兼容 `_sync.ble_mesh_ctl_info` 与标准 JSON 格式）。
2. **纯本地离线模式（零云端）**：点击「生成本地离线密钥」，完全脱离小米云组建私有 SIG Mesh 网络。

> **隐私与安全**：所有密钥仅以 `0600` 权限原子写入本地 `/data/config.json`（或 HA ConfigEntry），Web UI、状态接口与日志均自动脱敏，不向任何第三方上传。

---

## 本地开发与测试

```bash
pip install -r requirements.txt
python3 -m unittest discover -s tests -v
```

测试套件包含：
- Bluetooth SIG Mesh Profile v1.0.1 官方测试向量（`s1`/`k1`/`k2`/`k3`/`k4`、Network/Access AES-CCM、Privacy 混淆、SAR 分包、分段传输、`0x2B` 广播解密、小米 `0x038F` MIoT-Spec）
- MiBeacon v2–v5 加密解密与原始 BLE AD 结构解析（`0xFE95`/`0x1828`/`0x2B`/`0x2A`）
- 端到端环回 Fake ESPHome `:6053` 服务端测试（同时覆盖 **Plaintext** 与真实 **`Noise_NNpsk0_25519_ChaChaPoly_SHA256`** 握手、原始广播流、GATT 连接/服务发现/Notify/Write、自定义 `send_mesh_pdu` 服务）
- 多代理 RSSI 选优、跨代理去重、故障转移、MQTT 自动发现环回测试与 Web UI 密钥脱敏测试

---

## English Summary

**esphome-xiaomi-mesh** turns any stock ESP32 running **ESPHome `bluetooth_proxy` (`active: true`)** into a fully local **Xiaomi BLE Mesh 1.0 / 2.0 & MiBeacon (`0xFE95`)** bridge for Home Assistant — coexisting seamlessly with BTHome and existing HA Bluetooth integrations.

- **3 deployment options**: Native **HACS** integration (reuses HA's built-in Bluetooth / ESPHome proxies automatically), standalone **Docker** container with Web UI (`:18090`) & HA MQTT Auto-Discovery, or **HAOS Add-on**.
- **Pure-Python ESPHome Native API (`:6053`)**: Supports both Plaintext and **Noise encryption (`Noise_NNpsk0_25519_ChaChaPoly_SHA256`)**, raw BLE advertisement streaming (`0xFE95`, `0x1828`, `0x2B`, `0x2A`), GATT Proxy sessions (`0x2ADD` / `0x2ADE`), and optional `0x2B` ADV-Bearer TX via `esphome/components/xiaomi_mesh_adv`.
- **Standard SIG Mesh 1.0/2.0 + Xiaomi `0x038F` MIoT-Spec**: Works with lights, dimmers, CCT ceiling lamps, 1–4 gang switches, plugs, and MiBeacon sensors completely locally.
