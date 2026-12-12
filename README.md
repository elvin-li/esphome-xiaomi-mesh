# ESPHome Xiaomi BLE Mesh

> **用普通的 ESPHome 蓝牙代理（ESP32）直接搞定小米蓝牙 Mesh 1.0 / 2.0 与 MiBeacon（0xFE95），像 BTHome 一样原生、本地、零专有网关接入 Home Assistant！**

[![Tests](https://github.com/elvin-li/esphome-xiaomi-mesh/actions/workflows/tests.yml/badge.svg)](https://github.com/elvin-li/esphome-xiaomi-mesh/actions/workflows/tests.yml)
[![Docker](https://github.com/elvin-li/esphome-xiaomi-mesh/actions/workflows/docker-publish.yml/badge.svg)](https://github.com/elvin-li/esphome-xiaomi-mesh/actions/workflows/docker-publish.yml)
[![License: Source-Available NC-ND](https://img.shields.io/badge/License-Source--Available%20NC--ND-orange.svg)](LICENSE)

> **许可声明 / License**：本项目为 **源码公开・仅限个人非商用原样自用**（Source-Available, Personal Non-Commercial, No-Derivatives），非开源软件。未经 `elvin-li` 书面许可，禁止复制代码、私自修改衍生、再分发及任何商业用途。详见 [LICENSE](LICENSE)。

*English summary at the bottom.*

---

## 核心特性

- **零固件魔改，直接复用标准 ESPHome `bluetooth_proxy`**：家中已有的 ESP32 / ESP32-S3 / ESP32-C3 蓝牙代理无需单独刷写专有固件，**与 Home Assistant / BTHome 完美共存**。
- **Web UI 2.0 工作台、SSE 实时流与内置 ESP 发射器部署中心 (`v0.12.3`)**：Web UI 采用四标签页结构（设备控制 / 接入向导 / ESP 发射组件与代理部署 / MQTT 与日志），支持 `GET /api/events` SSE 毫秒级事件推送；无论在 Web UI 还是 HACS 集成「选项 → 生成 ESPHome 发射器 YAML」中，均内置支持 ESP32 / C3 / S3 / C6 / WT32-ETH01 / Olimex PoE 的一键固件配置生成、离线 `xiaomi_mesh_adv.zip` 组件包下载、`docker-compose.proxy.yml` 生成与一键 `0x2A TX` 发射自检。
- **开关误重置自动自愈 + 凌动 / 上电状态无感恢复 (`v0.12.3`)**：自动监测已保存开关/通断器意外恢复出厂广播（`0xFE95` / `0x1827` / AD `0x2B`）：标准 `0x1827` 设备直接通过 ESPHome 代理本地 PB-GATT 无网关原地重配；`0xFE95` 私有开关支持通过同家庭局域网小米蓝牙网关（UDP `:54321` `miIO.miot_scan_device` / `miot_bind_device`，择优挑选信号最强网关）自动重新入网。设备重入网分配新单播地址后，自动清理防重放窗口、原地更新单播映射（完整保留原 `did` 与所有 Home Assistant 实体 ID / 房间与个性化名称，不产生重复幽灵设备），并自动恢复复位前的 **凌动开关（Flex Mode）** 与 **通电默认状态**。
- **按代理信号就近自动分配房间 + 免密被动蓝牙传感器自动发现 (`v0.12.2`)**：米家扫码提取时自动同步家庭房间列表（`/v2/homeroom/gethome`），支持在 Web UI 或 HACS 选项中为各 ESPHome / HA 蓝牙代理标注所在房间；新接入或未归属房间的 Mesh / 被动蓝牙设备基于多代理近端 RSSI 与同房间已标注设备 KNN 信号指纹自动推断就近房间，并自动填充 Home Assistant `Area`（仅在用户尚未手动指定区域时填入，绝不覆盖手工设置）及 MQTT Discovery `suggested_area`；同时提供可选的「自动发现并加入附近免密被动蓝牙传感器」开关（`RSSI ≥ -75 dBm` 明文传感器/体重秤靠近自动入网建实体，手动删除后自动记入 `suppressed_macs` 不再重复弹出）。
- **自愈持久化、Q16.16 功率保护缩放、ESPHome `2026.11+` 适配与状态可靠性加固 (`v0.12.7`)**：
  - 新增 **ESPHome `2026.11+` `StringRef` 重载兼容**并移除 `xiaomi_mesh_adv` `stale_config_drops_` 发射锁死窗口；
  - 引入 **SIG Mesh `SEQ` 256 步块预留**，大幅降低常规控灯/开关写盘频率同时抗异常断电防重放冲突；
  - 完善 HA 实体 `_can_write_state()` / `async_will_remove_from_hass` / `add_to_platform_abort` 生命周期防写盘保护，与模块级 `_RELOAD_LOCKS` 并发重载串行锁；
  - 适配紫米 `zimi.plug.zncz01` `power-protect.power-value` Q16.16 整数缩放及 HACS `number` / MQTT / Web UI 双向数值转换，并补全 `-locked` 配置属性分类、插排 (`powerstrip`/`power-strip`/`powerbar`) 识别与失败 MIoT 索引 300s 离线退避；
  - 加固开关误重置自愈：识别 `.router.` 网关与 `-10000`/`-4004` 错误码，采用进程级单调递增值 miIO UDP ID 及 `-9999` 自动重试，支持重启持久化（`factory_reset_pending` / 冻结偏好 / 恢复历史）、25s 待自愈加速巡检、先读后清偏好恢复及删除设备彻底清理；待自愈设备在 HA 显示 `unavailable` 并拦截误发，指令超时无应答标记为失联（`_unreachable_dids`）并在收到实机回包后自动清除；
  - 修复同代理切换 GATT 目标与异常/取消路径下的 BLE 槽位泄漏，为 `elect_cluster_roles()` 增加 1.0s 指纹缓存，补全 macOS CoreBluetooth UUID 与 `0xFE95` 真实 MAC 关联，并过滤房间定位中的布尔型 RSSI。
- **全面内存 / 线程 / 句柄泄漏清理、事件循环加速与稳定性加固 (`v0.12.6`)**：修复独立模式 `_mb_meta` 接收加密/陌生 BLE 广播不淘汰导致的无界增长；修复 HACS `Store.async_delay_save` 延迟定时器与 `FINAL_WRITE` 监听器在摘要去重短路及卸载/重载后未清理导致的内存钉住与 SEQ 回滚；将 `ConfigFlow`/`OptionsFlow` 的 `async_remove` 改为同步 `@callback` 并为米家扫码结果池增设 60s 到期清理定时器与断网闭环释放；修复 `HaMqttBridge` 配置热重载复用 `_stop` Event 引起的僵尸线程与发现/状态字典上限；修复 Web UI SSE 无限写阻塞、前端 `status_dirty` 漏监听 / `#gwList` 渲染 / 扫码框 `setInterval` 泄漏、`device_trigger` 重载误触、HA 集群选举 `_ha_source_slugs` 记忆化、Raw HCI 拔除设备 100% CPU 自旋、mDNS 末尾点匹配、ESP32 `xiaomi_mesh_adv` 看门狗迟到事件防护、以及 SIG Mesh 历史 IV 信标重放与 `devices_by_mac` 索引清理等问题。
- **集群主/备自动选举、区域互补协同发包与底层性能/防写盘优化 (`v0.12.5`)**：多代理环境自动按综合评分选举 **主节点 (`主节点`)** 与跨房间/覆盖互补的 **备协同 (`备协同`)**，引入 `+12.0 / 60s` 迟滞防抖、`cluster_epoch` 纪元追踪与主节点离线秒级接管；单播控设备按每节点 `4 台` 软上限自动负载均衡（超出递增 `-0.6 dB`，上限 `-4.0 dB`），无特定目标组控广播协同 `[主节点, 备协同]` 以 `25 ms` 错峰发射，并错开 GATT 重连接与主发射角色权重；同步吸收 UniHome v0.3.2 优化——配置原子写盘字节一致短路与 `O_NOFOLLOW` 符号链接防护、代理种子 epsilon 区间与 `blake2b` 状态摘要防写盘去重、`0x1828` Node Identity AES 匹配缓存、`pb_decode_varint` 快路径 / Noise `memoryview` 零拷贝解密与核心类 `__slots__` 瘦身，以及 Home Assistant 数值 (`2.0s`) / 代理遥测 (`5.0s`) 状态合并节流与 HA `2026.12` `__slots__` 兼容性守卫。
- **多节点协同调度与端到端低延迟优化 (`v0.12.4`)**：模仿小米中枢与从网关分层协同模型，为每台设备维护 6 dB 迟滞防抖主/备代理归属（单主直发避免并发无线碰撞）；支持分区双路 `0x1828` GATT 协同长连接（预留 `connections_free ≥ 2` 槽位保护 + 断链 0 ms 无感切备 + `+8 dB / 45s` 空闲主动漫游）；仅有 `xiaomi_mesh_adv` 时启用零等待 `0x2A` 直发快路径、单次 RPC 批量合包发送、`0.15s` 快返拖尾防护与 ESP32 零 tick 立即起播，并按实测 ACK 往返耗时动态打分及在重试时自动跨通道（GATT / `0x2A`）切换；`当前 GATT 代理` 诊断实体与 Web UI 清晰显示 `adv_0x2a_ready` / `0x2A 广播直发就绪` 及单节点 ACK 耗时与归属设备数。
- **双通道覆盖 Mesh 1.0 & Mesh 2.0 + 链路自愈**：
  1. **GATT Proxy (`0x1828` / `0x2ADD` / `0x2ADE`)**：自动匹配属于你自家网络的 `NetworkID = k3(NetKey)`（支持 `Node Identity`、完整 `0x2902` CCCD 订阅与无 CCCD 容错），建链后自动下发 **Mesh Proxy Filter (`Blacklist`)**，支持 **Outbound/Inbound SAR 分段选择重传（Selective Retransmit）与 12 ms 节流发包**及自动回送 **Segment Ack**；多代理按断路器/槽位/RSSI/RTT 综合选优（并持久化健康种子），遇 HCI `0x3E` 僵尸连接自动断开重试并无缝切换。
  2. **被动 `AD Type 0x2A` 实时解密 + 异网/密钥诊断 + `IV Index` 双密钥自动纠偏 + 广播订阅自愈**：严格遵循蓝牙官方 Assigned Numbers（`0x2A` = Mesh Message，`0x2B` = Mesh Beacon），拆分辨别异网邻居 `NID` 与本网 `NetMIC` 失败，并通过 `NetKey` + `AppKey` 双密钥认证自动纠偏前向漂移的 `IV Index`；实时统计单设备跨代理 RSSI 矩阵，定向优先从信号最强的 `0x2A TX` 代理发包；结合 ESPHome `BluetoothScannerStateResponse` 监测与看门狗，断流或冲突时自动重订阅并在 UI / 诊断页及 **HA Repairs 修复中心** 告警。
  3. **增强版 `0x2A` ADV-Bearer 主动发包组件 (`esphome/components/xiaomi_mesh_adv`)**：针对「附近无广播 `0x1828` GATT Proxy 的常电节点（如部分单火/Mesh 2.0 开关）」场景，内置 32 槽异步队列，支持空格/分号批量多包与可调 `repeat_count` 重复发射；可在 Web UI 或 HACS 中直接生成完整 YAML 或下载离线组件压缩包部署。
  4. **MIoT (`0x038F`) + SIG (`0x8202`) 自动学习、下发后 ACK 闭环校验与自动重发 (`v0.10.2`)、Mesh 组控多播 (`0xC000–0xFEFF`) 与防重放独立控制地址**：收到 `0xC5 0x8F 0x03` 自动切换为小米 MIoT 控制，未学习前默认双协议下发；控灯/开关下发后自动校验目标状态回执 ACK，超时未达成时自动重发或回查状态；支持 **Mesh 组控地址（`0xC000`–`0xFEFF`）** 无 ACK 组播群控（同步提供 `esphome_xiaomi_mesh.send_group_command` HA 服务与 `POST /api/mesh/group` API，避免多灯 ACK 风暴）；支持一键切换高位控制端地址（如 `0x7E88`），彻底解决与在用小米网关 `0x0001` 的 SEQ 防重放冲突。
- **完整米家 MIoT-Spec v2 物模型库（离线内置 + 全量按需动态同步）**：
  - 内置压缩索引覆盖米家 **4,498 款** 已发布 BLE Mesh 型号（`:0000C8xx`）及 **337 套** 完整离线物模型（100% 覆盖领普 `linp.*` 全系开关/屏显/人在传感器、小米/紫米/平头熊/乐式/易来/伴宇等热门开关灯具、窗帘与人在传感器，总包体积仅约 58 KB），无需外网即可离线匹配；其余全量 **16,518 款** 米家型号首次使用时自动从 `miot-spec.org` 按需拉取并持久化缓存到本地，断网后继续生效。
  - **自动生成完整原生与扩展实体（HACS 原生集成 / HA MQTT / Web UI 三端同步）**：
    - `light` / `switch`：多通道调光/色温/RGB 彩光与灯效场景（`effect_list` / `rgb_color`），多键开关与插座（自动标注 `device_class: outlet`）；
    - `cover`：多通道原生窗帘 / 开窗器 / 电机控制器支持（打开 / 暂停 / 关闭、0–100% 目标位置与实时位置/运动状态，按规格自动匹配 `curtain` / `window` 设备类型）；
    - `climate`：原生空调 / 温控器 / 浴霸暖风控制（开关、HVAC 模式切换、目标温度调节、室温读取与风速挡位）；
    - `event` & **原生 Device Triggers**：无线开关 / 转无线模式按键事件（`click` 单击 / `double_click` 双击 / `long_press` 长按等），同时支持自动化面板原生设备触发器与 `esphome_xiaomi_mesh_event` 总线事件；
    - `switch`（配置类）：面板指示灯、夜间模式、继电器锁定、防闪烁/兼容模式、断电记忆等布尔设置；
    - `select`（配置类）：各路有线/无线模式切换、通电默认状态、面板背光/指示灯颜色、按键极速/多功能模式、雷达灵敏度等枚举选项；
    - `number`（配置类）：指示灯亮度、亮屏/灭灯时长、无人判定延时、雷达侦测距离等数值参数；
    - `sensor` / `binary_sensor`：精准单位与设备类型（光照 `lx`、目标距离 `m`、CO₂ `ppm`、门锁/防拆告警、屏显靠近感应等）。
  - 只需通过「米家扫码提取」自动带出设备 `model`（或在添加/编辑设备时填写型号如 `linp.switch.qh1db3`），全部扩展参数与按键事件即刻自动出现；HACS 集成支持 `reconfigure` 密钥重配与 `edit_mesh_device` 在线编辑设备信息。
- **小白零门槛：MAC 优先 + 按键识别多键开关**：彻底隐藏晦涩的单播地址概念——点击 **「按键识别添加开关 / 灯」**，走过去把领普等双键/三键开关各键按一遍，系统自动识别 **BLE MAC、路数（1/2/3 键）与底层地址**，起个名字即可保存；也支持仅填名称 + MAC 保存并在按键时自动绑定。
- **内置标准 SIG Mesh PB-GATT (`0x1827`) 纯本地离线配网器 + `DeviceKey` 自动配置**：针对支持标准 SIG Mesh / 开源固件的设备，无需任何云端或手机 App，直接通过 ESPHome 蓝牙代理完成 ECDH P-256 离线入网、自动分配空闲单播地址，并用 `DeviceKey` 自动执行 `Config Composition Data Get` → `Config AppKey Add` → `Config Model App Bind`。
- **实时扫描发现、自动寻址与防重放持久化**：
  - 自动扫描附近 `0x1828`（含 `NetworkID` 匹配 / 密钥不匹配诊断）、`0x1827` 待配网 SIG Mesh 设备、`0xFE95` 小米待入网设备与 MiBeacon 传感器；
  - 导入现有小米密钥后，按键或操作一次设备即可**自动发现其真实单播地址**并一键持久化保存；
  - 网关上线自动拉取设备初始状态，持久化 `SEQ` 并在重启时自动步进，避免重放保护导致重启后控制静默丢包。
- **同时内置 MiBeacon (`0xFE95` v2–v5) 及普通小米 / 多品牌被动 BLE 本地解密（64 位多代理防重放滑窗）**：支持小米体重秤 1/2 (`0x181D`)、体脂秤 1/2 (`0x181B`)、S400 (`0x6E16`)、花花草草 (`0xFD50` / `0x1008` / `0x1009`)、智能水壶 (`0x1005`)、驱蚊器 (`0x1013`)、牙刷 (`0x0010` / `0x3003`)、体温计 (`0x000A` / `0x2000`)、小米 MiBeacon、青萍 (`0xFDCD`)、ATC1441 / PVVX (`0x181A`)、BTHome v1/v2 (`0x181C` / `0xFCD2` 明文与 AES-CCM，含体重/PM2.5/湿度/旋钮) 及 SwitchBot (`0xFD3D` / `0x0969`)；支持一键批量勾选接入附近所有发现的蓝牙传感器与体重秤，并与米家云端扫码（自动精准分类 Mesh / 普通蓝牙 / 跳过 Wi-Fi 设备）无缝衔接。
- **完整协议栈，极简依赖**：
  - 纯 Python 实现 ESPHome Native API (`:6053`) — 同时支持 **明文** 与 **Noise 加密 (`Noise_NNpsk0_25519_ChaChaPoly_SHA256`)**、mDNS 自动发现 (`_esphomelib._tcp.local.`)。
  - 严格遵循 Bluetooth SIG Mesh Profile v1.0.1（`s1/k1/k2/k3/k4`、AES-CCM、Privacy 混淆、SAR 分包重组、分段传输）+ SIG 照明/开关模型 (`0x8201`–`0x8278`，含 Light HSL `0x1307`) + 小米 `0x038F` Vendor Model MIoT-Spec (`0xC1`–`0xCB`)。
  - 仅依赖 `cryptography` 一个三方库（可选 `bleak` 支持本机 USB 蓝牙适配器）。

---

## 架构总览

```mermaid
flowchart LR
  subgraph Devices["小米 BLE / Mesh 设备"]
    M1["常电 Mesh 灯 / 开关 / 插座<br/>(0x1828 GATT Proxy + 中继)"]
    M2["单火开关 / Mesh 传感器<br/>(0x2A Mesh ADV)"]
    MB["温湿度 / 门磁 / 人体 / 按键<br/>(0xFE95 MiBeacon)"]
  end

  subgraph Proxies["普通 ESP32 (标准 ESPHome bluetooth_proxy)"]
    E1["客厅 ESP32<br/>active: true"]
    E2["卧室 ESP32<br/>active: true"]
    E3["可选: xiaomi_mesh_adv<br/>(无 0x1828 节点时直发 0x2A)"]
  end

  subgraph Core["esphome-xiaomi-mesh"]
    HACS["方式 A: HACS 原生集成<br/>(直接复用 HA Bluetooth 栈)"]
    BR["方式 B/C: Docker / HAOS Add-on<br/>(纯 Python ESPHome API + Web UI :18090 + HA MQTT)"]
    PX["方式 D: Linux / N1 纯蓝牙代理 (:6053)<br/>(无状态透传 + Raw HCI 0x2A 收发)"]
  end

  M1 <-->|"GATT 0x1828"| E1
  M2 -->|"AD 0x2A"| E2
  M2 <-->|"可选 Raw HCI 0x2A"| PX
  MB -->|"0xFE95"| E1
  MB -->|"0xFE95"| E2
  E3 -.->|"可选 0x2A TX"| M2
  E1 <--> Core
  E2 <--> Core
  E3 <--> Core
  PX -.->|":6053"| HACS
  Core <--> HA["Home Assistant<br/>light / switch / cover / climate / select / number / event / sensor / binary_sensor"]
```

---

## 四种部署方式（任选其一）

### 方式 A：Home Assistant HACS 原生集成（最推荐，要求 Home Assistant `2026.9.0+`）

**最大优势**：直接接入 Home Assistant 内置的 `bluetooth` 栈，**零配置自动复用你在 HA 中已接入的所有 ESPHome Bluetooth Proxy 和本机蓝牙适配器**，无需再填 ESP32 IP 或 Noise 密钥！

> **重要排查提示（避免蓝牙广播订阅冲突）**：**请勿将同一台 ESP32 同时添加到 Home Assistant 内置的 ESPHome 集成和本集成的直连 `:6053` 代理池！** ESPHome `bluetooth_proxy` 同一时间只允许 **1 个**客户端订阅原始 BLE 广播，重复直连会导致广播丢包并触发「订阅冲突」告警。在 Home Assistant 内部使用时，让 `esphome_xiaomi_mesh` 自动复用 HA 的 `ha_bluetooth` 栈即可（直连 `:6053` 代理池仅用于独立 Docker/Add-on 部署、未接入 HA ESPHome 集成的专用 ESP32，或需要额外 `xiaomi_mesh_adv` `0x2A` TX 的节点）。

1. 已安装 HACS 可直接点击按钮一键添加仓库（或手动在 HACS → **自定义存储库** 中添加 `https://github.com/elvin-li/esphome-xiaomi-mesh`，类别选择 **Integration**）：

   [![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=elvin-li&repository=esphome-xiaomi-mesh&category=integration)

2. 下载安装 **ESPHome Xiaomi BLE Mesh** 并重启 Home Assistant。
3. 点击下方按钮一键添加集成（或进入 **设置 → 设备与服务 → 添加集成 → 搜索 `ESPHome Xiaomi BLE Mesh`**），勾选「米家扫码一键提取」、填入 `NetKey` + `AppKey` 或一键粘贴 JSON 导入：

   [![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=esphome_xiaomi_mesh)

### 方式 B：Docker / Docker Compose（带独立 Web UI + HA MQTT 自动发现）

- **轻量版（`latest`，推荐仅使用 ESPHome 蓝牙代理）**：

  ```bash
  docker compose up -d
  ```

- **蓝牙挂载版（`:ble`，推荐直接插在电视盒子 / 迷你主机 / Armbian 上复用本机 / USB 蓝牙）**：

  ```bash
  docker compose -f docker-compose.ble.yml up -d
  ```

  `docker-compose.ble.yml` 基于 `ghcr.io/elvin-li/esphome-xiaomi-mesh:ble`（内置 `dbus` + `bleak`），通过挂载 `/run/dbus:/run/dbus:ro` 直接驱动盒子自带或 USB 蓝牙适配器（默认 `EXM_LOCAL_BLE=true`，无需额外 ESP32 即可扫描 `0xFE95` 并直连常电 `0x1828` 节点；如直接 Python 安装可执行 `pip install ".[ble]"` 或 `pip install -r requirements-ble.txt`）。

打开浏览器访问 `http://<你的IP>:18090`：
1. 如需复用盒子本机蓝牙，页面顶部「启用本机 / 盒子自带蓝牙」默认已开启；如需搭配 ESP32 代理，点击 **mDNS 扫描** 一键发现（或手动填写 IP + Noise 密钥）。
2. 填入或一键导入 Mesh `NetKey` / `AppKey` 与设备列表。
3. 填入 Home Assistant MQTT Broker 地址，设备秒级自动出现在 Home Assistant。

### 方式 C：Home Assistant OS 加载项（Add-on）

1. 点击下方按钮一键添加加载项仓库（或在 Home Assistant → **设置 → 加载项 → 加载项商店 → 仓库** 手动添加 `https://github.com/elvin-li/esphome-xiaomi-mesh`）：

   [![Open your Home Assistant instance and show the add add-on repository dialog with a specific repository URL pre-filled.](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Felvin-li%2Fesphome-xiaomi-mesh)

2. 安装并启动 **ESPHome Xiaomi BLE Mesh**（默认已开启 `host_dbus: true` 与 `local_ble: true`，安装即默认勾选使用 HAOS 盒子自带 / USB 蓝牙；如无本机蓝牙或仅用 ESP32 代理，会自动安静回退或在加载项选项中关闭 `local_ble`），点击 **打开 Web UI** 完成配置。

### 方式 D：N1 盒子 / 树莓派 / Armbian Linux 纯蓝牙代理模式（对接 HA HACS 集成，`docker-compose.proxy.yml`）

如果你有一台自带蓝牙或插有 USB 蓝牙的 N1 盒子 / 树莓派（和 HA 不在同一台机器，或 HA 跑在无蓝牙的虚拟机上），只想让它像一台 **ESP32 ESPHome Bluetooth Proxy** 那样通过局域网给 **Home Assistant HACS 原生集成** 或 **HA 官方 ESPHome 集成** 提供远程蓝牙收发（**完全不开启控制器和 Web UI，彻底避免双控制器 SEQ 冲突**）：

```bash
docker compose -f docker-compose.proxy.yml up -d
```

（直接 Python 运行可执行 `esphome-xiaomi-mesh --proxy-only --proxy-port 6053`。）

- 暴露标准 ESPHome Native API（端口 `:6053`，支持明文与 Noise `NNpsk0` 加密，支持 mDNS 自动发现），同时支持主动 GATT 建链代理、`0xFE95` MiBeacon 广播转发；
- 当授予 `NET_RAW` + `NET_ADMIN` 能力时（`docker-compose.proxy.yml` 默认已带），还会自动启用 Linux Raw HCI **`0x2A` 广播接收 + `send_mesh_pdu` 广播发送**——即使家里单火开关附近没有 `0x1828` 常电节点，也能直接用 N1 本机蓝牙跨网控制全屋开关；
- HA 侧接入方式（二选一，不要重复添加）：
  1. 在 HACS `esphome_xiaomi_mesh` 集成「配置 → ESPHome 蓝牙代理与自动发现」填入 `<N1_IP>:6053`；
  2. 或直接在 HA **设置 → 设备与服务 → ESPHome** 中添加 `<N1_IP>:6053`（HACS 集成会自动复用它，此时 HACS 直连列表保持为空即可）。

---

## ESPHome 配置示例

### 1. 标准蓝牙代理（推荐，95%+ 家庭适用，零自定义代码）

完整配置见 [`esphome/examples/stock_bluetooth_proxy.yaml`](esphome/examples/stock_bluetooth_proxy.yaml)：

```yaml
esp32_ble_tracker:
  scan_parameters:
    active: true
    interval: 320ms
    window: 160ms

bluetooth_proxy:
  active: true
```

### 2. 可选：启用 `0x2A` ADV-Bearer 主动直发（附近无 `0x1828` GATT Proxy 节点时使用）

完整配置见 [`esphome/examples/adv_bearer_proxy.yaml`](esphome/examples/adv_bearer_proxy.yaml)，无需修改任何标准代理行为，只需额外加入 `xiaomi_mesh_adv` 外部组件：

```yaml
external_components:
  - source: github://elvin-li/esphome-xiaomi-mesh@main
    path: esphome/components
    components: [xiaomi_mesh_adv]

xiaomi_mesh_adv:
  id: xiaomi_mesh_adv_tx
  tx_duration_ms: 120

api:
  actions:
    - action: send_mesh_pdu
      variables:
        pdu_hex: string
      then:
        - lambda: |-
            id(xiaomi_mesh_adv_tx).send_mesh_pdu_hex(pdu_hex);
```

> **重要兼容性提示**：`xiaomi_mesh_adv` 直接接管底层 BLE 广播间隙槽位，**禁止**在同一份 ESPHome YAML 中同时启用 `esp32_ble_server`、`esp32_ble_beacon` 或 `esp32_improv`（编译校验会直接报组件互斥冲突，且与标准 `bluetooth_proxy` 控制互不依赖）。

#### 为什么「当前 GATT 代理」有时显示 `disconnected`？

1. **已启用 `xiaomi_mesh_adv` 无需 GATT 长连接**：单火开关及部分 Mesh 2.0 节点本身不广播 `0x1828` GATT Proxy；此时集成直接使用 `0x2A` 广播直发，诊断实体状态显示为 **`adv_0x2a_ready`**（Web UI 显示 **`0x2A 广播直发就绪`**），可毫秒级零等待直接控制，无需额外配置 `esp32_ble_server`。
2. **米家中枢/多模蓝牙网关占用了从节点 `0x1828` 连接槽位**：若家中有多个小米蓝牙网关同时运行，Mesh 常电节点广播的 `0x1828` Proxy 服务可能被已有网关抢占；保持部分设备走 `xiaomi_mesh_adv` 即可与现有网关共存。
3. **检查 ESPHome 代理配置与重复订阅**：确认代理 YAML 已启用 `bluetooth_proxy: active: true` 与推荐扫描参数（`interval: 320ms` / `window: 160ms`），且**切勿**将同一台已接入 HA ESPHome 的 ESP32 重复加入本集成直连 `:6053` 代理池。
4. **确认 `NetworkID` 一致**：可在诊断实体属性中查看 `network_id` 与 `mismatched_network_ids`；若出现异网/密钥不匹配提示，请重新通过家庭创建者账号扫码提取或导入当前家庭的真实 `NetKey` / `AppKey`。

---

## 关于密钥、两种使用模式与「设备单播地址」填写说明

与开放明文广播的 BTHome 不同，小米蓝牙 Mesh 1.0 / 2.0 与新版 MiBeacon 强制采用 **AES-128-CCM** 端到端加密：
- **Mesh 控制与解密** 需要网络的 `NetKey`（16 字节）+ `AppKey`（16 字节）以及设备单播地址 `pri_address`。
- **MiBeacon 加密传感器** 需要设备对应的 `beaconkey` / `bindkey`（16 字节，老版 v2/v3 为 12 字节）。

请根据你的设备类型选择对应的接入模式：

### 模式 1：接入已有的小米原厂 Mesh 1.0/2.0 设备（领普 / 米家 / 易来等）

> **关于领普开关、标准 ESPHome 蓝牙代理与「能看状态但不能控制」排查**：
> - **读状态（开关 → HA）**：原版标准 ESPHome `bluetooth_proxy` 原生接收解密 `0x2A` Mesh Message 广播与 `0x2B` Beacon，零火/单火开关状态都能直接看到。
> - **控设备（HA → 开关）需要发送通道**：优先通过附近广播 `0x1828` GATT Proxy 的常电 Mesh 设备中继控制；若「已入网 Mesh 节点 (`0x1828`)」列表为空（例如全屋只有单火开关或该批次领普/Mesh 2.0 开关关闭了 GATT Proxy），请给 1 台 ESP32 刷入 `esphome/components/xiaomi_mesh_adv` 直接发射标准 `0x2A` 广播控全屋。
> - **防重放（Replay Protection）**：若密钥是从仍在运行的小米网关（默认占用 `0x0001`）导出的，请在 Web UI 点击 **「切换独立控制地址 (防重放)」** 改用高位地址（如 `0x7E88`），避免开关将低 `SEQ` 控制包当成重放攻击静默丢弃。
> - **零小米硬件网关方案 & 首次入网**：市面上的领普等小米原厂固件在初始入网阶段强制校验小米云证书（`0xFE95` Secure Auth），**请不要点击「生成本地离线密钥」**；但你**不需要购买小米网关**——直接用**手机蓝牙在米家 App 配网一次**，然后在 HACS 集成或 Web UI 点击 **「米家扫码提取 (免网关)」** 即可一次性自动拉取家庭 `NetKey`、`AppKey`、开关 MAC 与多键路数（不存账密），**之后日常控制即可 100% 脱离小米网关与小米云纯本地断网控制**。

1. **方式一（免网关扫码提取，最推荐）**：先用手机蓝牙在米家 App 配网一次开关，随后在 **HACS 添加向导 → 勾选「米家扫码一键提取」**（或在 Web UI 点击 **「米家扫码提取 (免网关)」**），扫一扫自动拉取 `NetKey`、`AppKey`、开关 MAC/路数及 MiBeacon `Bindkey`。
2. **方式二（手工 / JSON 导入）**：也可从已有的 **[XiaomiHub](https://github.com/elvin-li/xiaomihub) / Xiaomi Gateway 3 / 已 Root 网关** 导出 `NetKey`、`AppKey`（或完整 JSON，自动兼容 `_sync.ble_mesh_ctl_info` 与标准 JSON 格式）并粘贴导入。
3. 观察 **附近蓝牙 / Mesh 扫描发现 → 已入网 Mesh 节点 (`0x1828`)**：若显示绿色「已匹配」且顶部 `GATT Proxy` 已连接，即说明密钥完全正确（若显示红色「密钥不匹配」，页面会直接提示扫到的 `NetworkID` 与当前密钥不一致）。
4. **用 MAC + 按键识别添加设备（全程不用懂单播地址）**：
   - 点击 **「按键识别添加开关 / 灯（推荐）」** → 走过去按一下你要添加的领普开关（双键/三键开关把每个按键各按一遍，系统会自动识别路数、对齐最小主地址并逐路学习 SIG / MIoT 协议）→ 填个中文名称点 **「保存此设备」** 即可！
   - 也可以在附近节点里直接点 **「按 MAC 添加」**，先填名称 + MAC 保存，之后把实体按键各按一遍即可自动绑定并对齐地址。

### 模式 2：纯本地离线模式（零云端私有 SIG Mesh 网络）

适用于 **支持标准 Bluetooth SIG Mesh PB-GATT (`0x1827`) 的通用设备 / 开源固件设备（如 ESP-BLE-MESH、Telink 开源固件等）**：

1. 在 Web UI 点击 **「生成本地离线密钥」**（或在 HACS 配置向导中将 `NetKey`/`AppKey` 留空）。弹窗会一次性展示刚生成的明文密钥 JSON（随时也可点「导出配置包」备份或迁移到 HACS / 手机 nRF Mesh）。
2. 将设备复位进入待配网状态，它会自动出现在 **附近蓝牙 / Mesh 扫描发现 → 待配网标准 SIG Mesh (`0x1827` PB-GATT)** 列表中。
3. 点击 **「一键离线配网」**（HACS 中点击 **配置 → 离线配网标准 SIG Mesh 设备**）：系统会自动填入建议的下一个空闲单播地址（如 `0x0010`），通过 ESPHome 蓝牙代理完成 ECDH P-256 离线入网，并在设备切入 `0x1828` 后自动用 `DeviceKey` 下发 `AppKey` 并绑定开关/调光/色温模型。
4. 如果你是用手机上的 **nRF Mesh** 等外部配网器将这组本地密钥写入设备的，则在添加设备时填入你在 nRF Mesh 里给该设备分配的**同一个单播地址**即可。

### 「设备单播地址 / Mesh 组控地址 (`pri_address`)」填写规则

| 项目 | 说明 |
| :--- | :--- |
| **含义** | SIG Mesh 网络中的 16 位目标地址：单播地址定位单台节点，组控地址用于单包无 ACK 群控多台节点。 |
| **有效范围** | **单播**：`0x0001` ～ `0x7FFF`（十进制 `1` ～ `32767`，`0x0001` 默认留给网关自身）；**Mesh 组控多播**：`0xC000` ～ `0xFEFF`（如 `0xC001`，不与控制端单播地址冲突，也无需填写 MAC）。 |
| **填写格式** | 十六进制（带 `0x` 前缀，如 `0x0010`、`0xC001`）或十进制（如 `16`）均可，系统自动解析。 |
| **多路设备** | 双键 / 三键开关（路数 `ele_num` 填 `2` 或 `3`）**只填第 1 路主地址**；其余路会自动按 `pri_address + 1`、`pri_address + 2` 顺延。例如双键开关填 `0x0010` 会占用 `0x0010` 和 `0x0011`，下一台设备应从 `0x0012` 起。 |
| **组控服务 / API** | 除可将组控地址保存为设备实体（`optimistic` / `assumed_state`）外，还可直接调用 HA 服务 `esphome_xiaomi_mesh.send_group_command`（支持 `group_address`、`on`、`brightness_pct`、`color_temp_k` 或任意 `siid`/`piid`/`value`）或独立版 `POST /api/mesh/group`。 |
| **自动防冲突** | Web UI 与 HACS 都会自动计算并展示 **建议空闲单播地址**，保存时自动拦截与网关或已有单播设备地址段重叠的输入（组控地址独立校验，不占用单播分配池）。 |

> **隐私与安全**：所有密钥（`net_key`、`app_key`、`dev_key`、`noise_psk`、`beaconkey`、MQTT 密码与网关 `token`）仅以 `0600` 权限原子写入本地 `/data/config.json`（或 HA ConfigEntry），`/api/status`、配置导出与 HA 诊断包均自动脱敏，不向任何第三方上传。

---

## 开关误重置自动自愈与凌动 / 上电状态恢复（v0.12.3）

日常使用中，墙壁开关或通断器（如乐式 `lemesh.switch.*`、领普 `linp.switch.*`、灵驹 `linju.switch.*` 等）常因连续开关断电浪涌、家人误触或长按按键意外恢复出厂设置而离线。设备重新入网分配新单播地址后，还常出现 `seq=1` 防重放丢包、产生重复幽灵实体导致已有自动化失效，以及复位前开启的 **凌动开关（Flex Mode）** 被恢复成普通断电模式从而导致智能灯具断电离线等问题。`v0.12.3` 对此提供完整闭环自愈能力：

1. **三种误重置广播实时识别（Web UI 独立版 + HACS 原生集成全覆盖）**：
   - 自动监测已保存 Mesh 开关 / 通断器 MAC 发出的未配网恢复出厂广播：`0xFE95`（小米 Mesh v5 未配网帧）、`0x1827`（标准 SIG Mesh PB-GATT）及 `AD Type 0x2B`（`0x00` 未配网信标）；
   - Web UI 设备卡片实时标记 `疑似误重置·自愈中`，收到设备正常加密 Mesh 报文后自动清除。
2. **双通道自动自愈重绑**：
   - **通道 A — 标准 `0x1827` PB-GATT 无网关本地原地重配**：无需任何小米硬件网关，直接通过 ESPHome 蓝牙代理或 Home Assistant 蓝牙栈在本地自动完成重配网。
   - **通道 B — `0xFE95` 小米私有开关局域网网关自动回绑（零持久化云端凭据）**：内置纯 Python `miIO v2`（UDP `:54321` AES-128-CBC）局域网客户端，自动向同家庭局域网小米多模网关 / 中枢网关 / 带蓝牙网关路由器发送 `miIO.miot_scan_device`，按实测 RSSI 择优挑选信号最强网关调用 `miIO.miot_bind_device` 自动回绑（含 60 秒单 MAC 冷却与不支持网关 1 小时负缓存）。
3. **防重放缓存自动清理 + 原地单播地址接管（零幽灵设备）**：
   - 检测到误重置与回绑后自动清空 `MeshEngine` 对应单播地址的 `_replay` / `_net_dedup` / `_segs` / `_raw_adv_dedup` 缓存窗口，使复位后从 `seq=1` 起步的状态报文立即生效；
   - 设备重新上线获得新单播地址后，通过被动 `0x2A` 广播或 `0x1828 Node Identity` 自动原地更新已保存设备的 `pri_address` 并清理孤立重复实体，**完整保留已有的 `did`、房间归属、自定义名称及全部 Home Assistant `entity_id`**。
4. **冻结快照与凌动开关（Flex Mode）/ 通电默认状态无感恢复**：
   - 检测到未配网广播时自动冻结复位前的 **凌动开关（`flex-switch` / `inteligent-switch`）** 与 **通电默认状态（`default-power-on-state`）** 持久化快照，不被设备刚入网上报的默认 `flex=0` 覆盖，并在设备恢复通信后自动写回。
5. **配置与手动触发入口**：
   - **HACS 原生集成**：进入 **设置 → 设备与服务 → ESPHome Xiaomi BLE Mesh → 配置 → ESPHome 蓝牙代理与自动发现设置**，默认已启用 **「开关误重置自动自愈（自动重绑并恢复凌动开关与上电状态）」**（同页也可配置 **「按蓝牙代理信号就近自动分配房间 / HA 区域」**）；米家扫码提取会自动写入同家庭局域网小米网关 `IP + Token`，也可在此手动新增或删除网关 `IP` 与 32 位 `Token`。
   - **独立版 Web UI 2.0**：在 **「接入向导」** 顶部默认开启 **「开关误重置自动自愈（重绑并恢复凌动 / 上电状态）」**，可展开 **「局域网小米网关自愈」** 管理本地网关 `IP/Token`，支持点击 **「立即扫描自愈」**（`POST /api/mesh/self-heal`）手动扫描并查看最近自愈记录。

---

## 传感器接入说明（人在 / 人体 / 温湿度 / 门磁 / 水浸等）

小米 / 领普生态的蓝牙传感器按底层通信协议分为**两类**，标准 ESPHome `bluetooth_proxy` 均无需额外刷固件即可被动接收、本地解密并推送到 Home Assistant：

| 传感器类型 | 常见型号示例 | 使用密钥 | 接入入口 |
| :--- | :--- | :--- | :--- |
| **BLE Mesh 传感器（`0x2A` 广播）** | 领普人在传感器 ES1 / ES1ZB（插电版）、小米 Mesh 人在传感器、Mesh 无线开关 | 共用家庭 `NetKey` + `AppKey` | Web UI **「Xiaomi / SIG Mesh 设备控制」** / HACS **「添加 Mesh 设备」** |
| **MiBeacon 传感器（`0xFE95` 广播）** | 领普 ES3（电池版）、小米人体传感器 2 / 2S、小米温湿度计 2 / 3、门磁 2、水浸、烟感、蓝牙无线开关 | 单设备 32 位 `BeaconKey / Bindkey`（明文传感器可留空） | Web UI **「MiBeacon (`0xFE95`) 传感器 Bindkey」** / HACS **「添加 MiBeacon 传感器」** |

> **如何快速区分我的传感器属于哪一类？**
> - 打开 Web UI 的 **「附近蓝牙 / Mesh 扫描发现」**：如果能在 **「附近 MiBeacon (`0xFE95`) 传感器」** 里看到它的 MAC，就是 **MiBeacon 传感器**；
> - 如果在传感器前挥手/走动后，它自动出现在 **「Xiaomi / SIG Mesh 设备控制」** 或 **「实时解密事件流」** 的 `[adv_0x2a]` 日志中，就是 **BLE Mesh 传感器**。

### 1. 接入 BLE Mesh 版人在传感器（如领普 ES1、小米 Mesh 人在）

1. 确保已完成家庭 `NetKey` + `AppKey` 导入。
2. 走到传感器前挥手触发一次（或点击 **「按键识别添加开关 / 灯（推荐）」**），系统会自动发现该传感器并记录其 MAC 与底层地址。
3. 保存（或编辑）该设备时，将 **设备类型** 选为 **「传感器 / 人在传感器 (`sensor`)」**，保存即可。
4. **Home Assistant 自动生成的实体**（MQTT 自动发现 & HACS 集成一致）：
   - `binary_sensor`（`occupancy`，`device_class: occupancy`）：实时反映 **有人 / 无人**（映射属性 `2:1`）。
   - `sensor`（各 `siid:piid` 数值传感器）：自动识别 4 字节 IEEE-754 浮点光照（lx）、雷达目标距离（m）、无人时长、电量（`3:1`）等遥测数据。
   - `sensor`（`Event` 事件传感器）：实时上报 `0xC8`/`0xCB` `miot_event`（如靠近/离开、或开关转无线模式的单击/双击/长按事件）。

### 2. 接入 MiBeacon (`0xFE95`) 电池版传感器（如领普 ES3、小米人体 2/2S、温湿度计、门磁）

1. 从 **[XiaomiHub](https://github.com/elvin-li/xiaomihub) / Xiaomi Cloud Token Extractor / Xiaomi Gateway 3** 导出该传感器的 32 位 `BeaconKey`（也叫 `Bindkey`；老款明文传感器留空即可，支持通过「一键导入 JSON」的 `mibeacon` / `bindkeys` 字段批量导入）。
2. 在 Web UI 的 **「附近 MiBeacon (`0xFE95`) 传感器」** 中找到对应 MAC，点击 **「填入表单」**，粘贴 32 位 `BeaconKey` 并点击 **「保存传感器」**（HACS 集成在 **配置 → 添加 MiBeacon 传感器** 中填入）。
3. **内置支持的 MiBeacon 数据类型与 HA 实体**：
   - **人在 / 人体移动 & 距离**：`occupancy`（`binary_sensor`，支持 `0x000F`、`0x100F`、`0x4A01`、`0x4A08` 含浮点光照、`0x484E` 领普 ES3 区域位图含目标距离 `distance` m、`0x4E16`/`0x4E17` 有人/无人事件）、近距离感应 `close_range`（`0x5413`）与 `no_motion_seconds`（`0x1017`、`0x4818` 无人时长，时长为 `0` 时自动置为有人、`>0` 置为无人）。
   - **环境 & 电量**：`temperature`（`0x1004`、`0x100D`、`0x4C01`）、`humidity`（`0x1006`、`0x100D`、`0x4C02`）、`co2`（`0x4C1D`，单位 `ppm`）、`illuminance`（lx，`0x1007`、`0x4807`、`0x000F`、`0x100F`、`0x4A08`）、光照强弱二值 `light`（`0x1018`）、`battery`（`0x100A`、`0x4803`、`0x4C03`）。
   - **门锁 / 安防 & 按键**：门窗与告警 `opening`/`tamper`（`0x1019`、`0x0007` 含超时未关/敲门/防拆/门卡滞）、蓝牙门锁 `lock`（`0x000B` 含开锁方式与钥匙 ID）、水浸 `moisture`（`0x1014`、`0x4A12`）、烟雾 `smoke`（`0x1015`）、燃气 `gas`（`0x1016`）、按键事件 `action`（`0x1001`、`0x4E01`–`0x4E0E`、`0x4A0C`–`0x4A0E`）。CO₂、距离、近距离感应、防拆、门锁等实体仅在设备实际广播对应对象时按需动态创建，避免冗余不可用实体。
4. **新型号调试**：如果某款新款传感器已填好 `BeaconKey` 并解密成功，但使用了未收录的私有对象 ID，Web UI 的 **「实时解密事件流」** 会直接打印 `raw eid=0xXXXX data=...`，将该行日志反馈到 Issue 即可快速补充适配。

---

## 本地开发与测试

```bash
pip install -r requirements.txt
python3 -m unittest discover -s tests -v
```

测试套件包含：
- Bluetooth SIG Mesh Profile v1.0.1 官方测试向量（`s1`/`k1`/`k2`/`k3`/`k4`、Network/Access AES-CCM、Privacy 混淆、SAR 分包、分段传输、`0x2A` 广播解密、`0x2B` Secure Network Beacon、小米 `0x038F` MIoT-Spec 自动学习与双协议回退）
- MiBeacon v2–v5 加密解密与原始 BLE AD 结构解析（`0xFE95`/`0x1828`/`0x2A`/`0x2B`）
- 端到端环回 Fake ESPHome `:6053` 服务端测试（同时覆盖 **Plaintext** 与真实 **`Noise_NNpsk0_25519_ChaChaPoly_SHA256`** 握手、原始广播流、GATT 连接/服务发现/`0x2902` CCCD 订阅/Notify/Write、自定义 `send_mesh_pdu` 服务）
- 多代理 RSSI 选优、跨代理去重、故障转移、MQTT 自动发现环回测试与 Web UI 密钥脱敏测试
- MIoT-Spec v2 离线物模型目录、环回 HTTP 动态拉取与持久化缓存、HACS 9 平台（`light`/`switch`/`cover`/`climate`/`select`/`number`/`event`/`sensor`/`binary_sensor`）、Mesh 组控多播及 MQTT/Web UI 端到端测试
- 蓝牙代理 RSSI + 同房设备 KNN 就近房间自动推断、免密被动蓝牙自动发现（含 `suppressed_macs` 删除记忆）及开关误重置双通道自愈环回测试（`0x1827` PB-GATT 重配、UDP `:54321` `miIO` 局域网网关择优回绑、防重放缓存清理、原地单播地址接管与凌动模式/上电状态恢复）

---

## English Summary

**esphome-xiaomi-mesh** turns any stock ESP32 running **ESPHome `bluetooth_proxy` (`active: true`)** into a fully local **Xiaomi BLE Mesh 1.0 / 2.0 & MiBeacon (`0xFE95`)** bridge for Home Assistant — coexisting seamlessly with BTHome and existing HA Bluetooth integrations.

- **Self-Heal Persistence, Q16.16 Scaling, ESPHome `2026.11+` & State Honesty (`v0.12.7`)**: Adds ESPHome `2026.11+` `StringRef` overloads and removes `stale_config_drops_` lockout in `xiaomi_mesh_adv`; introduces SIG Mesh 256-SEQ block pre-reservation to cut disk writes while remaining crash-safe; guards HA entity state writes across removal/abort/disable and serializes concurrent entry reloads without `hass.data`; supports bidirectional Q16.16 scaling on `zimi.plug.zncz01` `power-protect.power-value`, `-locked`/power-strip classification, and 300s offline MIoT index backoff; hardens reset self-healing with `.router.` matching, monotonic miIO UDP IDs (`-9999` retry, `-10000`/`-4004` detection), restart persistence, 25s pending watchdog, and atomic peek-then-pop restore; marks reset-pending/unacked devices unavailable or unreachable until live RX returns; closes GATT slot leaks in `EspHomeProxyPool`, adds 1.0s `elect_cluster_roles()` fingerprint caching, resolves CoreBluetooth UUIDs to `0xFE95` MACs on macOS, and rejects `bool` RSSI values in room inference.
- **Reliability, Lifecycle & Memory-Safety Hardening (`v0.12.6`)**: Bounds `BridgeApp._mb_meta`, `HaMqttBridge` discovery/retained caches, and `auto_discover_ble` (`_MAX_AUTO_MIBEACON = 64`), uses per-worker stop events in MQTT reconnects, ensures clean `Store.async_delay_save` listener teardown on HA unload/reload, fixes synchronous `@callback def async_remove` + 60s expiry sweep for Mi Cloud QR flows, memoizes HA device-registry lookups in `_elect_ha_adv_roles`, prevents self-cancellation 5s stalls on `EspHomeProxyClient.close()`, seals IV Update beacon replay & `MiBeaconCounterTracker` auth/passive isolation, enforces `fsync=True` even on byte-identical `KeyStore` saves, guards ESP32 `xiaomi_mesh_adv` stale GAP completions, and fixes Web UI SSE `status_dirty` / gateway list / reload trigger edge cases.
- **4 deployment options**: Native **HACS** integration (requires Home Assistant `2026.9.0+`; reuses HA's built-in Bluetooth / ESPHome proxies automatically — **do not** also add the same ESP32 to the direct `:6053` proxy pool because ESPHome `bluetooth_proxy` allows only one raw advertisement subscriber at a time), standalone **Docker** container with Web UI (`:18090`) & HA MQTT Auto-Discovery (slim `latest` image plus a `:ble` Bluetooth-mounted variant `Dockerfile.ble` / `docker-compose.ble.yml` with `/run/dbus` + `bleak` for host/TV-box BLE adapters), **HAOS Add-on** (`host_dbus: true` & `local_ble: true` enabled by default with graceful fallback), or stateless **Linux `:6053` pure BLE Proxy mode** (`docker-compose.proxy.yml` / `--proxy-only`, exposing ESPHome Native API + optional Linux Raw HCI `0x2A` RX & `send_mesh_pdu` TX for N1/Raspberry Pi/Armbian hosts with zero dual-controller SEQ conflicts).
- **Zero-Gateway Mi Home QR Sync, Web UI 2.0 & Built-In ESP Transmitter Deployment Center**: One-time RAM-only Mi Home QR login extracts `NetKey`/`AppKey`, Mesh devices, room lists, MiBeacon `bindkey`s, and optional LAN gateway tokens with zero persistent cloud credentials; 4-tab Web UI 2.0 with `GET /api/events` SSE live streaming plus one-click ESPHome `xiaomi_mesh_adv` YAML / offline `.zip` / `docker-compose.proxy.yml` generation and `0x2A TX` self-test (available in both Web UI and HACS Options).
- **Proximity Room Auto-Assignment, Optional Passive BLE Auto-Discovery & Switch Reset Self-Healing**: Infers device room / HA `Area` (`suggested_area`) from multi-proxy RSSI + KNN peer fingerprints without overwriting user-assigned areas, with optional `RSSI >= -75 dBm` unencrypted passive BLE auto-join (`suppressed_macs` deletion memory); detects factory-reset Mesh switches (`0xFE95` / `0x1827` / AD `0x2B`) and self-heals via local `0x1827` PB-GATT or LAN Xiaomi gateway `miIO` UDP `:54321` (`miot_scan_device` / `miot_bind_device`), purging replay caches, rebinding the new unicast address in-place (preserving `did` & HA `entity_id`s), and automatically restoring pre-reset **Flex Mode (`凌动开关`)** and **power-on default state**.
- **Pure-Python ESPHome Native API (`:6053`) & Multi-Node Coordination**: Supports both Plaintext and **Noise encryption (`Noise_NNpsk0_25519_ChaChaPoly_SHA256`)**, `HelloResponse` keepalive negotiation, raw BLE advertisement streaming (`0xFE95`, `0x1828`, `0x2A` Mesh Message, `0x2B` Mesh Beacon) with `BluetoothScannerStateResponse` stale-subscription self-healing (plus HA Repairs issues on proxy slot conflicts), automatic Cluster Primary/Secondary election (`+12.0` hysteresis / `60s` hold, instant failover, zone-diverse Secondary, soft-cap load balancing, `25 ms` staggered `[Primary, Secondary]` group co-TX), zone-aware dual GATT Proxy sessions (`0x2ADD` / `0x2ADE` + `0x2902` CCCD + `connections_free >= 2` slot guard + 0 ms failover + `+8 dB / 45s` idle roaming + `Blacklist` filter + SAR selective retransmit), 6 dB hysteresis per-device proxy affinity with real ACK latency feedback, zero-stall `0x2A` ADV-Bearer TX fast path (`xiaomi_mesh_adv` zero-tick TX kickoff, batched single-RPC `pdu_hex`, `0.15s` fast-return straggler drain, cross-bearer retry failover, `adv_0x2a_ready` status), `0x1828` match cache, byte-identical atomic disk-write & state-digest dedup, protobuf/Noise zero-copy fast paths, and HA numeric/telemetry state coalescing, while strictly warning against mixing `esp32_ble_server` with `xiaomi_mesh_adv`.
- **Standard SIG Mesh 1.0/2.0, Light HSL (`0x1307`), Multi-Brand Passive BLE & Xiaomi `0x038F` MIoT-Spec v2 Library**: Auto-learns MIoT vs SIG protocol per device with dual-protocol fallback, post-command ACK verification with automatic retry & fallback state query (`v0.10.2`), unacknowledged `AppKey` Mesh group multicast (`esphome_xiaomi_mesh.send_group_command` service & `POST /api/mesh/group` with `rgb_color`), SIG Light HSL (`0x1307` / `rgb_light`) color control & PB-GATT auto-binding, replay-safe independent controller address rotation (`0x7E88`), HACS `reconfigure` & `edit_mesh_device` flows, native HA Device Triggers, multi-brand ecosystem manufacturer attribution (26+ prefixes), multi-brand passive BLE decoding (`0xFE95` MiBeacon v2–v5, Xiaomi Weight/Body-Fat Scales `0x181D`/`0x181B`/S400, Flower Care/Kettle/Toothbrush `0xFD50`, `0xFDCD` Qingping, `0x181A` ATC1441/PVVX, `0xFCD2` BTHome v2 plaintext & AES-CCM, `0xFD3D`/`0x0969` SwitchBot) with dynamic `pressure`/`pm25`/`pm10`/`voltage` sensors, and a full MIoT-Spec v2 catalog (4,498 BLE Mesh models indexed, 337 bundled offline specs plus on-demand `miot-spec.org` caching) exposing native `light` (multi-channel, RGB, effects), `cover` (multi-channel curtain/window-opener), `climate` (AC/thermostat/bath-heater), `switch` (`outlet` device class), `event`, `select`, `number`, `sensor`, and `binary_sensor` entities across HACS, MQTT, and Web UI.

---

## License / 许可协议

Copyright (c) 2026 elvin-li. All rights reserved.

本项目为 **源码公开・仅限个人非商用原样自用**（Source-Available, Personal Non-Commercial, No-Derivatives），**并非开源软件**。未经著作权人书面许可，禁止复制代码、私自修改衍生、再分发、发布第三方镜像/HACS/加载项仓库或用于任何商业用途（含硬件预装与收费代装）。完整条款见 [LICENSE](LICENSE)。
