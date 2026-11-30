# ESPHome Xiaomi BLE Mesh Add-on

通过家中已有的 **ESPHome Bluetooth Proxy (ESP32)** 直接接入并控制 **小米蓝牙 Mesh 1.0 / 2.0** 与 **MiBeacon (0xFE95)** 设备，无需专有小米多模网关。

## 快速使用

1. 启动本加载项，点击 **打开 Web UI**（默认端口 `18090`）。
2. 在 **ESPHome 蓝牙代理** 卡片中点击 **mDNS 扫描** 或手动填入 ESP32 IP 与 Noise 加密密钥。
3. 在 **Mesh 网络密钥** 卡片中填入 `NetKey` + `AppKey`（或一键粘贴 XiaomiHub / 网关导出 JSON，或点击生成本地离线密钥）。
4. 在 **Home Assistant MQTT 自动发现** 中填入 Mosquitto Broker 地址，设备将自动出现在 Home Assistant 中。
