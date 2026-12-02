# ESPHome Xiaomi BLE Mesh Add-on

通过家中已有的 **标准 ESPHome Bluetooth Proxy (ESP32)**（无需刷 `xiaomi_mesh_adv`）直接接入并控制 **领普 / 小米蓝牙 Mesh 1.0 & 2.0**、**标准 SIG Mesh (`0x1827` PB-GATT)** 与 **MiBeacon (`0xFE95`)** 设备，无需专有小米多模网关。

## 快速使用（小白 MAC + 按键识别流程）

1. 启动本加载项，点击 **打开 Web UI**（默认端口 `18090`）。
2. 在 **ESPHome 蓝牙代理** 中点击 **mDNS 扫描** 或手动填入标准 ESP32 蓝牙代理的 IP 与 Noise 加密密钥。
3. 在 **Mesh 网络密钥** 中按设备类型选择：
   - **领普 / 米家原厂 Mesh 开关**：导入家庭真实的 `NetKey` + `AppKey` 或 XiaomiHub / Gateway 3 导出 JSON（不要点「生成本地离线密钥」；导入后日常控制 100% 本地断网，不再需要小米网关和小米云）。
   - **纯本地离线标准 SIG Mesh 设备 (`0x1827`)**：点击 **生成本地离线密钥**，再在「附近扫描发现」点击 **一键离线配网**。
4. **添加设备（不用懂单播地址）**：
   - 点击 **「按键识别添加开关 / 灯（推荐）」**，把领普开关的各路按键各按一遍，系统自动识别 **MAC 地址与 1/2/3 路数**，填个名字保存即可；
   - 或直接只填 **名称 + MAC** 保存，按一下实体开关即自动绑定底层 Mesh 地址。
5. **如能看状态但不能控制**：
   - 查看页面顶部诊断横幅：如果附近没有广播 `0x1828` GATT Proxy 的常电 Mesh 节点，请给 1 台 ESP32 刷入 `esphome/components/xiaomi_mesh_adv`（直接发 `0x2A` 广播控全屋）；
   - 如果密钥是从在用小米网关导出的，请点击 **「切换独立控制地址 (防重放)」** 改用 `0x7E88` 等高位地址，避开与原网关 `0x0001` 的 SEQ 重放保护冲突。
6. 在 **Home Assistant MQTT 自动发现** 中填入 Mosquitto Broker 地址，设备秒级出现在 Home Assistant 中。
