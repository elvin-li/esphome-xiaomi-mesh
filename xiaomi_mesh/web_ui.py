"""Lightweight zero-dependency Web UI & REST API (:18090) for esphome-xiaomi-mesh.

Pure Python `http.server` + `ThreadingHTTPServer` serving a single self-contained
dark-mode dashboard (zero external CDN resources) and JSON APIs to:
  - Auto-discover ESPHome Bluetooth Proxies via mDNS and add Noise PSKs
  - Configure/import Mesh 1.0/2.0 keys, generate standalone local keys, or export JSON
  - Inspect nearby BLE/Mesh devices (`0x1828` NetworkID diagnostics, `0x1827` SIG PB-GATT,
    `0xFE95` Xiaomi unprovisioned & MiBeacon sensors)
  - Provision standard SIG Mesh (`0x1827`) devices offline with automatic unicast allocation
    and `DeviceKey` AppKey/Model binding
  - Add, edit, auto-discover-save, query (`GET`), and control Mesh devices & MiBeacon sensors
  - Configure Home Assistant MQTT Auto-Discovery
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import gzip
import hashlib
import json
import logging
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from . import __version__
from .key_store import normalize_mac, parse_address
from .mesh_crypto import is_group_address

if TYPE_CHECKING:
    from .app import BridgeApp

_LOGGER = logging.getLogger(__name__)
_MAX_BODY_BYTES = 256 * 1024

_INDEX_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark">
<title>ESPHome Xiaomi Mesh Bridge</title>
<style>
:root{
  color-scheme:dark;
  --bg:#0d1117;--card:#161b22;--card-2:#12171e;--border:#30363d;
  --fg:#e6edf3;--muted:#8b949e;--acc:#38bdf8;--ok:#3fb950;--warn:#d29922;--err:#f85149;
  scrollbar-color:#484f58 var(--bg);
}
*{box-sizing:border-box}
[hidden]{display:none !important}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
header{padding:14px 20px;border-bottom:1px solid var(--border);display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between;background:var(--card)}
header h1{margin:0;font-size:17px;display:flex;align-items:center;gap:8px}
.pill{display:inline-flex;align-items:center;gap:4px;padding:2px 8px;border-radius:999px;font-size:12px;border:1px solid var(--border);color:var(--muted);white-space:nowrap}
.pill.ok{color:var(--ok);border-color:rgba(63,185,80,.4);background:rgba(63,185,80,.1)}
.pill.warn{color:var(--warn);border-color:rgba(210,153,34,.4);background:rgba(210,153,34,.1)}
.pill.err{color:var(--err);border-color:rgba(248,81,73,.45);background:rgba(248,81,73,.12)}
.pill.info{color:var(--acc);border-color:rgba(56,189,248,.4);background:rgba(56,189,248,.1)}
main{max-width:1240px;margin:0 auto;padding:16px;display:grid;grid-template-columns:repeat(auto-fit,minmax(370px,1fr));gap:14px}
.card{background:var(--card);border:1px solid var(--border);border-radius:10px;padding:16px}
.card.wide{grid-column:1/-1}
h2{margin:0 0 12px;font-size:15px;display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px}
h3{margin:12px 0 8px;font-size:13px;color:var(--muted);font-weight:600}
.diag-list{display:flex;flex-direction:column;gap:8px}
.banner{padding:10px 12px;border-radius:8px;border:1px solid var(--border);font-size:13px;line-height:1.5}
.banner.ok{border-color:rgba(63,185,80,.45);background:rgba(63,185,80,.08);color:#c7f5cf}
.banner.warn{border-color:rgba(210,153,34,.45);background:rgba(210,153,34,.08);color:#f6d992}
.banner.err{border-color:rgba(248,81,73,.55);background:rgba(248,81,73,.12);color:#ffc4c1}
.accordion details{border:1px solid var(--border);border-radius:8px;background:var(--card-2);margin-bottom:8px;padding:0 12px}
.accordion details:last-child{margin-bottom:0}
.accordion summary{list-style:none;display:flex;align-items:center;gap:8px;padding:10px 0;cursor:pointer;font-weight:500;font-size:13px}
.accordion summary::-webkit-details-marker{display:none}
.accordion summary::before{content:"▸";display:inline-block;transition:rotate .2s;color:var(--acc)}
.accordion details[open]>summary::before{rotate:90deg}
.accordion details::details-content{interpolate-size:allow-keywords;overflow:clip;contain:layout}
.accordion details:not([open])::details-content{block-size:0}
@media (prefers-reduced-motion:no-preference){
  .accordion details::details-content{transition:block-size .25s ease,content-visibility .25s allow-discrete}
}
.guide-body{padding:0 0 12px;font-size:13px;color:#c9d1d9}
.guide-body ol,.guide-body ul{margin:6px 0 0;padding-inline-start:20px}
.guide-body li{margin-block-end:4px}
.guide-body code{background:#0d1117;border:1px solid var(--border);border-radius:4px;padding:1px 5px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px}
.table-wrapper{overflow:auto;max-inline-size:100%;max-block-size:360px;container-type:inline-size;border:1px solid var(--border);border-radius:8px}
.table-wrapper:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
table{width:100%;border-collapse:separate;border-spacing:0;font-size:13px}
thead{position:sticky;inset-block-start:0;z-index:1;background:#1c2128}
th,td{padding:8px 10px;border-bottom:1px solid var(--border);text-align:left;vertical-align:middle}
tbody tr:last-child td{border-bottom:none}
th{color:var(--muted);font-weight:500;white-space:nowrap}
.field{display:flex;flex-direction:column;gap:4px;margin-block-end:10px}
.field label{font-size:12px;color:#c9d1d9;font-weight:500}
.hint{font-size:12px;color:var(--muted);line-height:1.4}
.row{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px}
.row3{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:10px}
input,select,textarea{
  background:#0d1117;color:var(--fg);border:1px solid var(--border);border-radius:6px;
  padding:8px 10px;font:inherit;width:100%;min-height:38px;
}
input:focus-visible,select:focus-visible,textarea:focus-visible,button:focus-visible,a:focus-visible,summary:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
input:not([type="range"]):not([type="color"]):user-invalid,select:user-invalid,textarea:user-invalid{border-color:var(--err)}
input[type="checkbox"]{width:18px;height:18px;min-height:18px;accent-color:var(--acc)}
button,.btn{
  background:#21262d;color:var(--fg);border:1px solid var(--border);border-radius:6px;
  padding:6px 11px;cursor:pointer;font:inherit;min-height:34px;white-space:nowrap;
}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;text-decoration:none}
.btn.secondary{background:#21262d;border-color:var(--border);color:var(--fg)}
button.sm,.btn.sm{padding:4px 8px;font-size:12px;min-height:28px}
button.primary,.btn.primary{background:#0284c7;border-color:#0284c7;color:#fff}
button.ok{background:rgba(63,185,80,.15);border-color:rgba(63,185,80,.5);color:#7ee787}
button.danger{color:var(--err);border-color:rgba(248,81,73,.35)}
button:hover,.btn:hover{filter:brightness(1.15)}
button:disabled{opacity:.55;cursor:not-allowed}
.btn-group{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.muted{color:var(--muted);font-size:12px}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px}
.log{max-height:240px;overflow:auto;background:#0d1117;border:1px solid var(--border);border-radius:8px;padding:10px;font:12px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace;contain:layout style paint}
.msg{margin-top:8px;font-size:12px;color:var(--acc);min-height:18px}
.msg.err{color:var(--err)}
.ctrl-box,.ctrl-primary{display:flex;flex-direction:column;gap:6px}
.ctrl-row{display:flex;flex-wrap:wrap;gap:5px;align-items:center}
.curtain-pos-inp{width:68px;min-height:28px;padding:2px 6px;font-size:12px}
.climate-temp-inp{width:64px;min-height:28px;padding:2px 6px;font-size:12px}
.rgb-picker{width:42px;min-height:28px;height:28px;padding:2px;cursor:pointer;forced-color-adjust:none}
.compact-sel{width:auto;min-height:28px;padding:2px 6px;font-size:12px}
.tip-btn{min-width:24px;min-height:24px;padding:0 6px;border-radius:999px;font-size:11px;line-height:1}
.tip-pop{
  background:var(--card);color:var(--fg);border:1px solid var(--warn);border-radius:8px;
  padding:8px 10px;max-width:280px;font-size:12px;line-height:1.45;white-space:normal;
  box-shadow:0 10px 28px rgba(0,0,0,.55);
}
@supports (position-area:block-start){
  .tip-pop[popover]{inset:auto;margin:0;margin-block-end:6px;position-area:block-start;position-try-fallbacks:flip-block}
}
@supports not selector(:popover-open){
  [popover]:not(.\:popover-open){display:none}
}
.spec-details{margin-top:4px;border:1px solid var(--border);border-radius:6px;padding:4px 8px;background:var(--card-2)}
.spec-details summary{cursor:pointer;font-size:12px;color:var(--acc)}
.spec-grid{display:flex;flex-direction:column;gap:6px;margin-top:6px}
.spec-item{display:flex;flex-wrap:wrap;align-items:center;gap:6px;font-size:12px}
.spec-item select,.spec-item input{width:auto;min-height:28px;padding:2px 6px;font-size:12px}
dialog{
  background:var(--card);color:var(--fg);border:1px solid var(--border);border-radius:12px;
  padding:18px;max-width:560px;width:calc(100vw - 32px);box-shadow:0 20px 50px rgba(0,0,0,.6);
}
dialog[open]{display:flex;flex-direction:column;gap:12px}
dialog:modal{overscroll-behavior:contain}
dialog::backdrop{background:rgba(0,0,0,.65);backdrop-filter:blur(2px);overflow:hidden;overscroll-behavior:contain}
dialog h1{margin:0;font-size:16px}
.dialog-actions{display:flex;justify-content:flex-end;gap:8px;margin-top:4px}
.check-line{display:flex;align-items:center;gap:8px;margin-block:8px;font-size:13px}
.local-ble-bar{
  display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin:0 0 10px;
  padding:8px 10px;border:1px solid var(--border);border-radius:8px;background:var(--card-2);
}
.local-ble-toggle{display:inline-flex;align-items:center;gap:6px;font-size:12px;font-weight:500;cursor:pointer}
.local-ble-bar input[type="checkbox"][switch]{accent-color:var(--acc);cursor:pointer}
.local-ble-inp{max-width:190px;min-height:32px;padding:4px 8px;font-size:12px}
.nearby-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:12px}
.defer-card{content-visibility:auto;contain-intrinsic-size:auto 300px}
@supports not (content-visibility:auto){.defer-card{contain:layout style paint}}
</style>
</head>
<body>
<header>
  <h1>ESPHome Xiaomi Mesh Bridge <span class="pill" id="ver">v__EXM_VERSION__</span></h1>
  <div class="btn-group">
    <span class="pill" id="gattBadge">GATT Proxy: --</span>
    <span class="pill" id="mqttBadge">MQTT: --</span>
    <button type="button" id="btnRefresh">刷新</button>
  </div>
</header>

<main>
  <section class="card wide" id="connCard" hidden>
    <div class="banner err" id="connBanner" role="alert">与后端服务通信失败，正在重试...</div>
  </section>

  <section class="card wide" id="diagCard" hidden>
    <div class="diag-list" id="diagList" role="status" aria-live="polite"></div>
  </section>

  <section class="card wide accordion" aria-labelledby="guideHeading">
    <h2 id="guideHeading">小白快速上手指南（MAC 识别 &amp; 标准 ESPHome 蓝牙代理）</h2>
    <details>
      <summary>没刷 xiaomi_mesh_adv，只用标准 ESPHome 蓝牙代理能控领普开关吗？</summary>
      <div class="guide-body">
        <ul>
          <li><strong>读状态（开关 → HA）</strong>：标准 ESPHome <code>bluetooth_proxy</code> 原生转发 <code>0x2A</code> Mesh Message 广播与 <code>0x2B</code> Beacon，<strong>零火/单火领普开关状态都能直接读</strong>。</li>
          <li><strong>双向控制（HA → 开关）</strong>：需要任一发送通道——① 附近有广播 <code>0x1828</code> GATT Proxy 的常电 Mesh 节点（标准 ESPHome 代理连上即可中继控全屋）；或 ② 给 1 台 ESP32 刷入 <code>esphome/components/xiaomi_mesh_adv</code> 直接发射 <code>0x2A</code> 广播（适用于部分不广播 <code>0x1828</code> 的单火/Mesh 2.0 开关）。</li>
          <li><strong>能看状态却点不动开关？</strong>请看页面顶部诊断横幅，常见原因已自动处理或可一键修复：① 导入在用小米网关密钥时点「切换独立控制地址 (防重放)」避开 <code>0x0001</code> 低 SEQ 重放丢包；② 协议已支持自动识别/双发 <code>MIoT 0x038F</code> 与 <code>SIG 0x8202</code>。</li>
        </ul>
      </div>
    </details>
    <details>
      <summary>场景 A：领普 / 米家原厂 Mesh 开关（添加只需按一下开关，不用懂单播地址）</summary>
      <div class="guide-body">
        <ol>
          <li>添加你的标准 ESPHome <code>bluetooth_proxy</code>（ESP32）。</li>
          <li><strong>无需买小米网关</strong>：新买的领普/小米 Mesh 开关先用<strong>手机蓝牙</strong>在米家 App 添加一次；然后在本页点击 <strong>「米家扫码提取 (免网关)」</strong>，扫码自动拉取家庭真实 <code>NetKey</code> + <code>AppKey</code>、设备 MAC 与路数（不保存账号密码，拉取后日常控制 100% 纯本地断网运行；已有 XiaomiHub / Gateway 3 也可继续粘贴 JSON 导入）。</li>
          <li>若还有未绑底层地址的设备，在「Mesh 设备控制」点 <strong>「按键识别添加开关 / 灯」</strong> 把各键按一遍即自动绑定——<strong>全程不用手填单播地址</strong>！</li>
        </ol>
      </div>
    </details>
    <details>
      <summary>场景 B：纯本地离线私有 SIG Mesh 网络（标准 0x1827 设备 / 开源固件）</summary>
      <div class="guide-body">
        <ol>
          <li>点击「生成本地离线密钥」创建私有 <code>NetKey</code> / <code>AppKey</code>（弹窗会一次性展示明文密钥，也可点「导出配置包」给 HACS / nRF Mesh 使用）。</li>
          <li>若设备复位后出现在下方「待配网标准 SIG Mesh (<code>0x1827</code>)」，点<strong>「一键离线配网」</strong>即可纯离线入网并自动分配内部地址、绑定模型。</li>
          <li>如果领普开关复位后出现在「小米待入网设备 (<code>0xFE95</code>)」，说明该批次固件锁定了小米证书认证，需按场景 A 先完成一次入网导出密钥，之后即可脱离小米网关纯本地断网运行。</li>
        </ol>
      </div>
    </details>
    <details>
      <summary>人在传感器（领普 ES1/ES3、小米人在/人体传感器）怎么接入？</summary>
      <div class="guide-body">
        <ul>
          <li><strong>蓝牙 Mesh 版人在传感器</strong>（如领普 ES1 插电版、小米 Mesh 人在传感器）：共用本页的 <code>NetKey</code>/<code>AppKey</code>。走到传感器前触发一次（或点「按键识别添加」），它会自动出现在「Mesh 设备控制」列表，保存时把设备类型选为 <strong>传感器 / 人在传感器 (<code>sensor</code>)</strong>，系统会自动以 <code>binary_sensor</code>（有人/无人）与 <code>sensor</code>（光照、距离、电量、事件等）推送到 Home Assistant。</li>
          <li><strong>MiBeacon (<code>0xFE95</code>) 电池版人在/人体传感器</strong>（如领普 ES3 电池版、小米人体传感器 2/2S、门磁、温湿度计）：这类传感器走 <code>0xFE95</code> 加密广播（不走 Mesh <code>NetKey</code>）。在下方「附近 MiBeacon (<code>0xFE95</code>) 传感器」找到对应 MAC 点 <strong>「填入表单」</strong>，粘贴该设备的 32 位 <code>BeaconKey / Bindkey</code> 保存即可秒级上报有人/无人、光照、无人时长与电量。</li>
        </ul>
      </div>
    </details>
    <details>
      <summary>三键开关有一路控不到怎么办？</summary>
      <div class="guide-body">
        <ol>
          <li>确认该设备的「开关路数」为 <code>3</code>，且高级选项中的「控制协议」保持为 <strong>自动识别 / SIG+MIoT 双协议</strong>（部分三键开关存在 SIG <code>0x8202</code> 与小米 MIoT <code>0x038F</code> 混用，系统支持逐路独立学习与双发）。</li>
          <li>走过去把<strong>实体开关的 3 个按键各按一遍</strong>：若先按了中键/右键导致主地址偏移，或第 3 路使用了非常规 <code>siid</code>，系统会自动对齐最小主地址并补齐对应路数按钮。</li>
          <li>检查米家 App 中第 3 键是否被设置成了「转无线开关」（转无线模式下该键仅上报事件，不驱动物理继电器）。</li>
        </ol>
      </div>
    </details>
    <details>
      <summary>高级说明：底层单播地址 (<code>0x0001–0x7FFF</code>) 与 Mesh 组控地址 (<code>0xC000–0xFEFF</code>)</summary>
      <div class="guide-body">
        <ul>
          <li>蓝牙 SIG Mesh 单播设备使用 16 位单播地址（<code>0x0001</code>～<code>0x7FFF</code>），本工具已支持<strong>按 MAC 地址区分设备 + 按键自动学习绑定</strong>，日常添加开关/灯可将地址留空。</li>
          <li>如需添加 <strong>Mesh 组控多播地址</strong>（<code>0xC000</code>～<code>0xFEFF</code>，如 <code>0xC001</code>，一次同时控制多盏灯或窗帘且无 ACK 风暴），展开「高级选项」直接填写组控地址即可（无需填 MAC）。</li>
        </ul>
      </div>
    </details>
  </section>

  <section class="card">
    <h2 id="proxyHeading">ESPHome 蓝牙代理 <button type="button" id="btnScanMdns">mDNS 扫描</button></h2>
    <div class="local-ble-bar" aria-label="本机 / 盒子自带蓝牙设置">
      <label class="local-ble-toggle">
        <input type="checkbox" id="localBleChk" switch checked>
        <span>启用本机 / 盒子自带蓝牙 (Local BLE)</span>
      </label>
      <input id="localBleAdapter" class="local-ble-inp" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="适配器 (默认自动，如 hci0)">
      <button type="button" id="saveLocalBleBtn" class="sm secondary">应用本机蓝牙</button>
      <span id="localBlePill" class="pill">本机蓝牙: 检测中</span>
    </div>
    <div tabindex="0" role="region" aria-labelledby="proxyHeading" class="table-wrapper">
      <table>
        <thead><tr><th scope="col">节点</th><th scope="col">地址</th><th scope="col">状态</th><th scope="col">操作</th></tr></thead>
        <tbody id="proxyList"></tbody>
      </table>
    </div>
    <div id="mdnsOut" class="muted" style="margin:8px 0" role="status" aria-live="polite"></div>
    <form id="proxyForm" aria-labelledby="proxyHeading" novalidate>
      <div class="row">
        <div class="field">
          <label for="pHost">ESP32 IP 或主机名 *</label>
          <input id="pHost" name="host" required autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="如 192.0.2.50">
        </div>
        <div class="field">
          <label for="pPort">API 端口</label>
          <input id="pPort" name="port" inputmode="numeric" value="6053" placeholder="6053">
        </div>
      </div>
      <div class="row">
        <div class="field">
          <label for="pName">备注名称（可选）</label>
          <input id="pName" name="name" placeholder="如 客厅蓝牙代理">
        </div>
        <div class="field">
          <label for="pPsk">Noise 加密密钥（无加密可留空）</label>
          <input id="pPsk" name="noise_psk" type="password" autocomplete="off" placeholder="ESPHome api.encryption.key">
        </div>
      </div>
      <button type="submit" class="primary">添加 / 更新代理</button>
      <div class="msg" id="proxyMsg" role="status" aria-live="polite"></div>
    </form>
  </section>

  <section class="card">
    <h2 id="meshKeyHeading">
      Mesh 网络密钥 (1.0 / 2.0)
      <span class="btn-group">
        <button type="button" class="primary" id="btnCloudQr">米家扫码提取 (免网关)</button>
        <button type="button" id="btnGenKeys">生成本地离线密钥</button>
        <button type="button" id="btnExportJson">导出配置包</button>
      </span>
    </h2>
    <div id="meshSummary" class="muted" style="margin-bottom:10px"></div>
    <form id="meshKeyForm" aria-labelledby="meshKeyHeading" novalidate>
      <div class="row">
        <div class="field">
          <label for="netKey">NetKey（32 位十六进制）</label>
          <input id="netKey" name="net_key" type="password" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="留空则保持当前不变">
        </div>
        <div class="field">
          <label for="appKey">AppKey（32 位十六进制）</label>
          <input id="appKey" name="app_key" type="password" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="留空则保持当前不变">
        </div>
      </div>
      <div class="row">
        <div class="field">
          <label for="ivIndex">IV Index</label>
          <input id="ivIndex" name="iv_index" inputmode="numeric" value="0">
        </div>
        <div class="field">
          <label for="uniAddr">控制端单播地址（支持 1 或 0x7E88）</label>
          <input id="uniAddr" name="unicast_address" aria-describedby="uniAddrHelp" autocorrect="off" autocapitalize="none" spellcheck="false" value="1">
          <span id="uniAddrHelp" class="hint">导入在用小米网关密钥时，点下方「切换独立控制地址」改用高位地址，可避免与原网关 0x0001 的防重放冲突。</span>
        </div>
      </div>
      <div class="btn-group">
        <button type="submit" class="primary">保存密钥</button>
        <button type="button" id="btnRotateAddr">切换独立控制地址 (防重放)</button>
      </div>
    </form>
    <form id="importForm" aria-label="导入 JSON 配置包" style="margin-top:12px" novalidate>
      <div class="field">
        <label for="importJson">一键导入 JSON（XiaomiHub / Gateway 3 / 本工具导出包）</label>
        <textarea id="importJson" name="import_json" rows="3" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder='粘贴含 primary_netkey/ctl_appkey 或 net_key/app_key 的 JSON'></textarea>
      </div>
      <button type="submit">一键导入 JSON</button>
    </form>
    <div class="msg" id="meshMsg" role="status" aria-live="polite"></div>
  </section>

  <section class="card wide defer-card">
    <h2 id="nearbyHeading">附近蓝牙 / Mesh 扫描发现 &amp; 离线配网 <span class="muted" id="nearbyStats"></span></h2>
    <div class="nearby-grid">
      <div>
        <h3>待配网标准 SIG Mesh (<code>0x1827</code> PB-GATT)</h3>
        <div tabindex="0" role="region" aria-label="待配网标准 SIG Mesh 设备" class="table-wrapper">
          <table>
            <thead><tr><th scope="col">MAC / 名称</th><th scope="col">RSSI</th><th scope="col">代理</th><th scope="col">操作</th></tr></thead>
            <tbody id="unprovSigList"></tbody>
          </table>
        </div>
      </div>
      <div>
        <h3>已入网 Mesh 节点 (<code>0x1828</code> GATT Proxy)</h3>
        <div tabindex="0" role="region" aria-label="附近已入网 Mesh 代理节点" class="table-wrapper">
          <table>
            <thead><tr><th scope="col">MAC</th><th scope="col">NetworkID</th><th scope="col">RSSI</th><th scope="col">匹配 / 操作</th></tr></thead>
            <tbody id="nearbyProxyList"></tbody>
          </table>
        </div>
      </div>
      <div>
        <h3>小米待入网设备 (<code>0xFE95</code>)</h3>
        <div tabindex="0" role="region" aria-label="附近小米待入网设备" class="table-wrapper">
          <table>
            <thead><tr><th scope="col">MAC</th><th scope="col">PDID</th><th scope="col">RSSI</th><th scope="col">说明</th></tr></thead>
            <tbody id="unprovMiList"></tbody>
          </table>
        </div>
      </div>
      <div>
        <h3>附近 MiBeacon (<code>0xFE95</code>) 传感器</h3>
        <div tabindex="0" role="region" aria-label="附近 MiBeacon 传感器" class="table-wrapper">
          <table>
            <thead><tr><th scope="col">MAC / PDID</th><th scope="col">RSSI</th><th scope="col">状态</th><th scope="col">操作</th></tr></thead>
            <tbody id="nearbyMbList"></tbody>
          </table>
        </div>
      </div>
    </div>
  </section>

  <section class="card wide">
    <h2 id="meshDevHeading">
      Xiaomi / SIG Mesh 设备控制
      <span class="btn-group">
        <button type="button" class="primary" id="btnStartLearn">按键识别添加开关 / 灯（推荐）</button>
        <button type="button" id="btnQueryAll">查询全部状态</button>
      </span>
    </h2>
    <div tabindex="0" role="region" aria-labelledby="meshDevHeading" class="table-wrapper">
      <table>
        <thead><tr><th scope="col">名称 / MAC</th><th scope="col">连接标识</th><th scope="col">类型</th><th scope="col">当前状态</th><th scope="col">快捷控制</th><th scope="col">管理</th></tr></thead>
        <tbody id="meshDevs"></tbody>
      </table>
    </div>

    <form id="meshDevForm" aria-labelledby="meshDevHeading" style="margin-top:14px" novalidate>
      <input type="hidden" id="dEditDid" name="did" value="">
      <div class="row3">
        <div class="field">
          <label for="dName">设备名称 *</label>
          <input id="dName" name="name" required placeholder="如 客厅领普双键开关 / 卧室吸顶灯">
        </div>
        <div class="field">
          <label for="dMac">设备 BLE MAC 地址（单播设备推荐；组控可留空）</label>
          <input id="dMac" name="mac" aria-describedby="dMacHelp" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="AA:BB:CC:DD:EE:FF（可从上方扫描点选）">
          <span id="dMacHelp" class="hint">单播设备只填名称和 MAC 即可保存，按一下开关后自动绑定底层地址；若添加 Mesh 组控（0xC000–0xFEFF），可留空 MAC 并在高级选项填入组播地址。</span>
        </div>
        <div class="field">
          <label for="dCat">设备类型</label>
          <select id="dCat" name="category"></select>
        </div>
      </div>
      <div class="row">
        <div class="field">
          <label for="dEle">开关路数（按键数量）</label>
          <input id="dEle" name="ele_num" inputmode="numeric" value="1" aria-describedby="dEleHelp">
          <span id="dEleHelp" class="hint">单键开关/灯填 1；领普双键开关填 2、三键填 3。</span>
        </div>
        <div class="field">
          <label for="dModel">米家型号 Model（可选，解锁扩展参数与按键事件）</label>
          <input id="dModel" name="model" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="如 linp.switch.q33 / zimi.switch.dhkg02">
          <span class="hint">米家扫码提取会自动填入；手填后自动匹配内置 MIoT-Spec 规格库（指示灯/模式/按键事件等）。</span>
        </div>
        <div class="field">
          <details id="advAddrDetails" style="border:1px solid var(--border);border-radius:8px;padding:8px 10px;background:var(--card-2)">
            <summary style="cursor:pointer;font-size:12px;color:var(--muted)">高级选项：底层单播 / 组控地址 &amp; 控制协议（单播可留空自动识别）</summary>
            <div class="field" style="margin-top:8px">
              <label for="dAddr">
                单播 / 组控地址 (pri_address)
                <button type="button" class="sm" id="btnFillNextAddr" style="margin-inline-start:6px">填入建议单播</button>
                <span class="pill info" id="nextAddrPill" style="margin-inline-start:4px">建议: 0x0010</span>
              </label>
              <input id="dAddr" name="pri_address" aria-describedby="dAddrHelp" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="留空自动识别，或填单播 0x0010 / 组控 0xC001">
              <span id="dAddrHelp" class="hint">单播范围 0x0001～0x7FFF（不可与控制端冲突）；组控多播范围 0xC000～0xFEFF（如 0xC001，同时控多设备且无需 MAC）。只填 MAC 时请留空，按键后自动绑定。</span>
            </div>
            <div class="field" style="margin-bottom:0">
              <label for="dProto">控制协议</label>
              <select id="dProto" name="proto">
                <option value="auto">自动识别 / SIG+MIoT 双协议（推荐）</option>
                <option value="miot">小米 MIoT 0x038F (0xC3 / 0xC5)</option>
                <option value="sig">标准 SIG Mesh (0x8202 / 0x8204)</option>
              </select>
            </div>
          </details>
        </div>
      </div>
      <div class="btn-group">
        <button type="submit" class="primary" id="btnSaveDev">添加设备</button>
        <button type="button" id="btnCancelEdit" hidden>取消编辑</button>
      </div>
      <div class="msg" id="devMsg" role="status" aria-live="polite"></div>
    </form>
  </section>

  <section class="card defer-card">
    <h2 id="mbHeading">MiBeacon (0xFE95) 传感器 Bindkey</h2>
    <div tabindex="0" role="region" aria-labelledby="mbHeading" class="table-wrapper">
      <table>
        <thead><tr><th scope="col">名称</th><th scope="col">MAC</th><th scope="col">密钥</th><th scope="col">最新读数</th><th scope="col">操作</th></tr></thead>
        <tbody id="mbDevs"></tbody>
      </table>
    </div>
    <form id="mbForm" aria-labelledby="mbHeading" style="margin-top:12px" novalidate>
      <div class="row">
        <div class="field">
          <label for="mbMac">传感器 MAC *</label>
          <input id="mbMac" name="mac" required autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="AA:BB:CC:DD:EE:FF">
        </div>
        <div class="field">
          <label for="mbName">设备名称</label>
          <input id="mbName" name="name" placeholder="如 客厅温湿度计">
        </div>
      </div>
      <div class="field">
        <label for="mbKey">BeaconKey / Bindkey（32 位或 24 位 Hex，明文传感器可留空）</label>
        <input id="mbKey" name="beaconkey" type="password" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="留空表示明文或保持原密钥不变">
      </div>
      <button type="submit" class="primary">保存传感器</button>
      <div class="msg" id="mbMsg" role="status" aria-live="polite"></div>
    </form>
  </section>

  <section class="card defer-card">
    <h2 id="mqttHeading">Home Assistant MQTT 自动发现</h2>
    <form id="mqttForm" aria-labelledby="mqttHeading" novalidate>
      <div class="row">
        <div class="field">
          <label for="mHost">MQTT Broker IP / 主机名</label>
          <input id="mHost" name="host" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="如 192.0.2.10">
        </div>
        <div class="field">
          <label for="mPort">端口</label>
          <input id="mPort" name="port" inputmode="numeric" value="1883">
        </div>
      </div>
      <div class="row">
        <div class="field">
          <label for="mUser">用户名（可选）</label>
          <input id="mUser" name="username" autocomplete="username">
        </div>
        <div class="field">
          <label for="mPass">密码（留空保持不变）</label>
          <input id="mPass" name="password" type="password" autocomplete="current-password">
        </div>
      </div>
      <div class="check-line">
        <input id="mEn" name="enabled" type="checkbox">
        <label for="mEn">启用 Home Assistant MQTT 自动发现</label>
      </div>
      <div class="check-line">
        <input id="mTls" name="tls" type="checkbox">
        <label for="mTls">启用 TLS 加密连接（常见端口 8883）</label>
      </div>
      <button type="submit" class="primary">保存并重连</button>
      <div class="msg" id="mqttMsg" role="status" aria-live="polite"></div>
    </form>
  </section>

  <section class="card wide defer-card">
    <h2>实时解密事件流 (GATT 0x1828 + 被动 0x2A + PB-GATT + 多品牌 BLE 广播)</h2>
    <div class="log" id="evtLog">等待 BLE 广播或 Mesh 事件...</div>
  </section>
</main>

<dialog id="keyDialog" closedby="any" aria-labelledby="keyDialogTitle">
  <h1 id="keyDialogTitle">本地 Mesh 配置包 / 密钥</h1>
  <p id="keyDialogDesc" class="hint" style="margin:0"></p>
  <div class="field" style="margin:0">
    <label for="keyDialogText">JSON 内容（可直接粘贴到 HACS 集成「一键导入 JSON」或抄录给 nRF Mesh）</label>
    <textarea id="keyDialogText" rows="9" readonly class="mono"></textarea>
  </div>
  <div class="check-line" id="exportSecretRow">
    <input id="exportIncludeSecrets" type="checkbox">
    <label for="exportIncludeSecrets">包含明文 NetKey / AppKey / Bindkey（仅在可信局域网备份或迁移时勾选）</label>
  </div>
  <div class="msg" id="keyDialogMsg" role="status" aria-live="polite"></div>
  <form method="dialog" class="dialog-actions">
    <button type="button" id="btnCopyKeyJson" class="primary">复制 JSON</button>
    <button value="close" autofocus>关闭</button>
  </form>
</dialog>

<dialog id="learnDialog" closedby="any" aria-labelledby="learnDialogTitle">
  <h1 id="learnDialogTitle">按键识别添加开关 / 灯（免填单播地址）</h1>
  <div id="learnStatusBanner" class="banner warn" role="status" aria-live="polite">
    等待按一下你要添加的领普开关（双键/三键开关把每个按键都按一遍，系统会自动识别路数）...
  </div>
  <div class="log" id="learnHitsLog" style="max-height:130px">正在监听 ESPHome 蓝牙代理上报...</div>
  <form id="learnSaveForm" aria-labelledby="learnDialogTitle" novalidate>
    <input type="hidden" id="learnAddr" value="">
    <input type="hidden" id="learnTargetDid" value="">
    <div class="row">
      <div class="field">
        <label for="learnName">给设备起个名字 *</label>
        <input id="learnName" name="name" required placeholder="如 客厅领普三键开关">
      </div>
      <div class="field">
        <label for="learnMac">识别到的 MAC 地址</label>
        <input id="learnMac" name="mac" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="自动识别或可手动补充">
      </div>
    </div>
    <div class="row">
      <div class="field">
        <label for="learnCat">设备类型</label>
        <select id="learnCat" name="category"></select>
      </div>
      <div class="field">
        <label for="learnEle">识别到的路数</label>
        <input id="learnEle" name="ele_num" inputmode="numeric" value="1">
      </div>
    </div>
    <div class="msg" id="learnMsg" role="status" aria-live="polite"></div>
    <div class="dialog-actions">
      <button type="submit" class="primary" id="btnSaveLearn" disabled>保存此设备</button>
      <button type="button" id="btnCloseLearn" autofocus>关闭</button>
    </div>
  </form>
</dialog>

<dialog id="provDialog" closedby="any" aria-labelledby="provDialogTitle">
  <h1 id="provDialogTitle">PB-GATT (0x1827) 本地离线配网</h1>
  <p class="hint" style="margin:0">
    通过在线 ESPHome 蓝牙代理执行标准 Bluetooth SIG Mesh v1.0.1 ECDH 离线入网，并在入网后自动使用 DeviceKey 下发 AppKey 与绑定照明/开关模型。
  </p>
  <form id="provForm" aria-labelledby="provDialogTitle" novalidate>
    <input type="hidden" id="provProxy" name="proxy_key" value="">
    <div class="row">
      <div class="field">
        <label for="provMac">设备 BLE MAC *</label>
        <input id="provMac" name="mac" required readonly class="mono">
      </div>
      <div class="field">
        <label for="provAddr">分配单播地址 *</label>
        <input id="provAddr" name="pri_address" required autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="0x0010">
      </div>
    </div>
    <div class="row">
      <div class="field">
        <label for="provName">设备名称</label>
        <input id="provName" name="name" placeholder="如 书房筒灯">
      </div>
      <div class="field">
        <label for="provCat">默认设备类型（读取 Composition Data 后可自动校正）</label>
        <select id="provCat" name="category"></select>
      </div>
    </div>
    <div class="msg" id="provMsg" role="status" aria-live="polite"></div>
    <div class="log" id="provSteps" hidden></div>
    <div class="dialog-actions">
      <button type="submit" class="primary" id="btnRunProv">开始离线配网</button>
      <button type="button" id="btnCloseProv" autofocus>关闭</button>
    </div>
  </form>
</dialog>

<dialog id="cloudQrDialog" closedby="any" aria-labelledby="cloudQrTitle">
  <h1 id="cloudQrTitle">米家扫码提取 NetKey / AppKey 与蓝牙设备（免网关）</h1>
  <p class="hint" style="margin:0">
    手机米家 App 先用手机蓝牙配网开关后，扫码确认即可一次性拉取家庭 <code>NetKey</code> / <code>AppKey</code>、Mesh 开关 MAC/路数及 MiBeacon 传感器 Bindkey。仅在内存一次性提取，<strong>不保存账号密码或 Token</strong>，拉取后可随时断网纯本地运行。
  </p>
  <div class="row">
    <div class="field">
      <label for="qrRegion">米家账号区域</label>
      <select id="qrRegion">
        <option value="cn" selected>中国大陆 (cn)</option>
        <option value="sg">新加坡 (sg)</option>
        <option value="de">欧洲 (de)</option>
        <option value="us">美国 (us)</option>
        <option value="ru">俄罗斯 (ru)</option>
        <option value="in">印度 (in)</option>
        <option value="tw">中国台湾 (tw)</option>
      </select>
    </div>
    <div class="field" style="justify-content:flex-end">
      <button type="button" id="btnRefreshQr">刷新 / 重新获取二维码</button>
    </div>
  </div>
  <div id="qrStatusBanner" class="banner warn" role="status" aria-live="polite">正在向小米账号服务请求登录二维码...</div>
  <div style="display:flex;flex-direction:column;align-items:center;gap:8px">
    <div style="background:#fff;padding:10px;border-radius:10px;min-height:220px;min-width:220px;display:flex;align-items:center;justify-content:center">
      <img id="qrImg" alt="米家扫码登录二维码" width="200" height="200" style="display:none;max-width:200px;max-height:200px">
      <span id="qrPlaceholder" class="muted" style="color:#444">加载中...</span>
    </div>
    <a id="qrLink" href="#" target="_blank" rel="noopener noreferrer" class="btn secondary" hidden>在浏览器直接打开小米登录确认链接（不挑扫码工具）</a>
  </div>
  <div class="dialog-actions">
    <button type="button" id="btnCloseCloudQr" autofocus>关闭</button>
  </div>
</dialog>

<script>
const APP_VER = '__EXM_VERSION__';
const DEVICE_CATEGORIES = [
  ['switch', '开关 (switch)'],
  ['light', '调光灯 (light)'],
  ['cct_light', '色温吸顶灯 (cct_light)'],
  ['rgb_light', '彩光灯 (rgb_light)'],
  ['plug', '插座 (plug)'],
  ['dimmer', '调光器 (dimmer)'],
  ['sensor', '传感器 / 人在传感器 (sensor)'],
  ['curtain', '窗帘 (curtain)'],
  ['climate', '空调/温控 (climate)'],
];
const state = {
  status: null,
  statusEtag: '',
  nextAddrHex: '0x0010',
  devicesByDid: {},
  refreshInFlight: false,
  pollTimer: null,
  pollErrorCount: 0,
  dirty: { meshKeys: false, mqtt: false },
  lastHtml: {},
  lastText: {},
  lastEvtId: 0,
  evtInit: false,
  evtEmpty: true,
  provRunning: false,
};
const $ = id => document.getElementById(id);
const ESC_MAP = {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'};

{
  const optsHtml = DEVICE_CATEGORIES.map(([v, label]) => `<option value="${v}">${label}</option>`).join('');
  for(const id of ['dCat', 'learnCat', 'provCat']){
    const sel = $(id);
    if(sel) sel.innerHTML = optsHtml;
  }
}

function apiUrl(p){
  const clean = String(p || '').replace(/^\/+/, '');
  const hrefNoQuery = window.location.href.split(/[?#]/)[0];
  const base = window.location.pathname.endsWith('.html')
    ? hrefNoQuery
    : (hrefNoQuery.endsWith('/') ? hrefNoQuery : (hrefNoQuery + '/'));
  return new URL(clean, base).toString();
}

async function api(url, opts={}){
  const method = (opts.method || 'GET').toUpperCase();
  const isStatus = method === 'GET' && url === 'api/status';
  const headers = { ...(opts.headers || {}) };
  if(method !== 'GET' && method !== 'HEAD' && !headers['Content-Type']) headers['Content-Type'] = 'application/json';
  if(isStatus && state.statusEtag) headers['If-None-Match'] = state.statusEtag;
  const r = await fetch(apiUrl(url), { ...opts, headers });
  if(isStatus && r.status === 304) return null;
  if(isStatus){
    const etag = r.headers.get('ETag');
    if(etag) state.statusEtag = etag;
  }
  const text = await r.text();
  let j = null;
  try{
    j = text ? JSON.parse(text) : {};
  }catch(_err){
    throw new Error(`HTTP ${r.status}: ${text.slice(0, 120) || r.statusText || '非 JSON 响应'}`);
  }
  if(!r.ok) throw new Error((j && j.error) || ('HTTP ' + r.status));
  return j;
}

function setHtmlIfChanged(id, html){
  if(state.lastHtml[id] === html) return;
  const el = $(id);
  if(!el) return;
  el.innerHTML = html;
  state.lastHtml[id] = html;
  delete state.lastText[id];
}

function setTextIfChanged(id, text){
  if(state.lastText[id] === text) return;
  const el = $(id);
  if(!el) return;
  el.textContent = text;
  state.lastText[id] = text;
  delete state.lastHtml[id];
}

function esc(s){
  return String(s ?? '').replace(/[&<>"]/g, c => ESC_MAP[c]);
}

function fmtHexAddr(n){
  return '0x' + Number(n || 0).toString(16).toUpperCase().padStart(4, '0');
}

function isGroupAddr(n){
  const v = Number(n);
  return Number.isInteger(v) && v >= 0xc000 && v <= 0xfeff;
}

function parseAddrClient(raw, allowGroup=false){
  const s = String(raw || '').trim().toLowerCase();
  if(!s) return null;
  const n = s.startsWith('0x') ? (/^0x[0-9a-f]+$/.test(s) ? parseInt(s, 16) : NaN) : (/^\d+$/.test(s) ? parseInt(s, 10) : NaN);
  if(!Number.isInteger(n)) return null;
  if(n >= 1 && n <= 0x7fff) return n;
  if(allowGroup && isGroupAddr(n)) return n;
  return null;
}

function normalizeCurtainObj(c){
  const src = c || {};
  const intOr = (v, def) => (v === null ? null : (Number.isInteger(Number(v)) && v !== undefined && v !== '' ? Number(v) : def));
  return {
    siid: Number.isInteger(Number(src.siid)) && src.siid ? Number(src.siid) : 2,
    motorPiid: intOr(src.motor_control_piid, 1),
    targetPiid: intOr(src.target_position_piid, 2),
    currentPiid: intOr(src.current_position_piid, 3),
    statusPiid: src.status_piid === null || src.status_piid === undefined ? null : Number(src.status_piid),
    openVal: Number.isInteger(Number(src.open_val)) && src.open_val !== undefined ? Number(src.open_val) : 1,
    closeVal: Number.isInteger(Number(src.close_val)) && src.close_val !== undefined ? Number(src.close_val) : 2,
    stopVal: Number.isInteger(Number(src.stop_val)) && src.stop_val !== undefined ? Number(src.stop_val) : 0,
    openingVal: Number.isInteger(Number(src.opening_val)) && src.opening_val !== undefined ? Number(src.opening_val) : 1,
    closingVal: Number.isInteger(Number(src.closing_val)) && src.closing_val !== undefined ? Number(src.closing_val) : 2,
    stoppedVal: Number.isInteger(Number(src.stopped_val)) && src.stopped_val !== undefined ? Number(src.stopped_val) : 0,
  };
}

function curtainSpec(d){
  return normalizeCurtainObj((d && d.spec && d.spec.curtain) || (d && d.curtain) || {});
}

function curtainSpecsFor(d){
  if(d && d.spec && Array.isArray(d.spec.curtains) && d.spec.curtains.length){
    return d.spec.curtains.map(normalizeCurtainObj);
  }
  if(d && d.category === 'curtain'){
    return [curtainSpec(d)];
  }
  return [];
}

function normalizePairs(raw){
  const out = [];
  const seen = new Set();
  const pushPair = (v, lbl) => {
    const n = Number(v);
    const s = String(lbl ?? '').trim();
    if(Number.isInteger(n) && s && !seen.has(n)){
      seen.add(n);
      out.push({ value: n, label: s });
    }
  };
  if(Array.isArray(raw)){
    for(const item of raw){
      if(item && typeof item === 'object' && !Array.isArray(item) && 'value' in item && ('label' in item || 'mode' in item)){
        pushPair(item.value, 'label' in item ? item.label : item.mode);
      }else if(Array.isArray(item) && item.length >= 2){
        if(Number.isInteger(Number(item[0]))) pushPair(item[0], item[1]);
        else pushPair(item[1], item[0]);
      }
    }
  }else if(raw && typeof raw === 'object'){
    for(const [k, v] of Object.entries(raw)){
      if(/^-?\d+$/.test(k)) pushPair(k, v);
      else pushPair(v, k);
    }
  }
  return out;
}

function u32ToHexColor(val){
  const n = Number(val);
  if(!Number.isFinite(n)) return '#ffffff';
  return '#' + (Math.round(n) & 0xffffff).toString(16).padStart(6, '0');
}

function fmtAddrSpan(pri, ele){
  const p = Number(pri) || 0;
  const n = Math.max(1, Number(ele) || 1);
  const start = fmtHexAddr(p);
  if(n === 1) return `${start} (${p})`;
  return `${start}–${fmtHexAddr(p + n - 1)} (${p})`;
}

function lightRanges(d){
  const sp = d && d.spec;
  const br = sp && Array.isArray(sp.brightness_range) && sp.brightness_range.length >= 2 ? sp.brightness_range : null;
  const cr = sp && Array.isArray(sp.color_temp_range) && sp.color_temp_range.length >= 2 ? sp.color_temp_range : null;
  const briMin = br && Number(br[0]) >= 0 ? Number(br[0]) : 1;
  const briMax = br && Number(br[1]) >= 1 ? Number(br[1]) : 100;
  const ctMin = cr && Number(cr[0]) >= 1000 && Number(cr[1]) > Number(cr[0]) ? Number(cr[0]) : 2700;
  const ctMax = cr && Number(cr[0]) >= 1000 && Number(cr[1]) > Number(cr[0]) ? Number(cr[1]) : 6500;
  return { briMin, briMax, ctMin, ctMax };
}

function lightSpecsFor(d){
  if(d && d.spec && Array.isArray(d.spec.lights) && d.spec.lights.length){
    return d.spec.lights.map(ls => {
      const br = Array.isArray(ls.brightness_range) && ls.brightness_range.length >= 2 ? ls.brightness_range : null;
      const cr = Array.isArray(ls.color_temp_range) && ls.color_temp_range.length >= 2 ? ls.color_temp_range : null;
      return {
        siid: Number(ls.siid) || 2,
        onPiid: ls.on_piid === null || ls.on_piid === undefined ? null : Number(ls.on_piid),
        briPiid: ls.brightness_piid === null || ls.brightness_piid === undefined ? null : Number(ls.brightness_piid),
        ctPiid: ls.color_temp_piid === null || ls.color_temp_piid === undefined ? null : Number(ls.color_temp_piid),
        colorPiid: ls.color_piid === null || ls.color_piid === undefined ? null : Number(ls.color_piid),
        modePiid: ls.mode_piid === null || ls.mode_piid === undefined ? null : Number(ls.mode_piid),
        briMin: br && Number(br[0]) >= 0 ? Number(br[0]) : 1,
        briMax: br && Number(br[1]) >= 1 ? Number(br[1]) : 100,
        ctMin: cr && Number(cr[0]) >= 1000 && Number(cr[1]) > Number(cr[0]) ? Number(cr[0]) : 2700,
        ctMax: cr && Number(cr[0]) >= 1000 && Number(cr[1]) > Number(cr[0]) ? Number(cr[1]) : 6500,
        effects: normalizePairs(ls.effects),
      };
    });
  }
  if(d && (d.category.includes('light') || d.category === 'dimmer')){
    const { briMin, briMax, ctMin, ctMax } = lightRanges(d);
    return [{
      siid: 2,
      onPiid: 1,
      briPiid: 2,
      ctPiid: d.category === 'cct_light' ? 3 : null,
      colorPiid: null,
      modePiid: null,
      briMin,
      briMax,
      ctMin,
      ctMax,
      effects: [],
    }];
  }
  return [];
}

function climateSpecsFor(d){
  if(d && d.spec && Array.isArray(d.spec.climates) && d.spec.climates.length){
    return d.spec.climates.map(cl => {
      const siid = Number(cl.siid) || 2;
      const tr = Array.isArray(cl.temp_range) && cl.temp_range.length >= 2 ? cl.temp_range : [16, 30, 1];
      const curPiid = cl.current_temp_piid === null || cl.current_temp_piid === undefined ? null : Number(cl.current_temp_piid);
      const curSiid = cl.current_temp_siid === null || cl.current_temp_siid === undefined ? (curPiid !== null ? siid : null) : Number(cl.current_temp_siid);
      const fanPiid = cl.fan_piid === null || cl.fan_piid === undefined ? null : Number(cl.fan_piid);
      const fanSiid = cl.fan_siid === null || cl.fan_siid === undefined ? (fanPiid !== null ? siid : null) : Number(cl.fan_siid);
      return {
        siid,
        onPiid: cl.on_piid === null || cl.on_piid === undefined ? null : Number(cl.on_piid),
        modePiid: cl.mode_piid === null || cl.mode_piid === undefined ? null : Number(cl.mode_piid),
        targetTempPiid: cl.target_temp_piid === null || cl.target_temp_piid === undefined ? null : Number(cl.target_temp_piid),
        currentTempSiid: curSiid,
        currentTempPiid: curPiid,
        fanSiid,
        fanPiid,
        tMin: Number(tr[0]) || 16,
        tMax: Number(tr[1]) || 32,
        tStep: Number(tr[2]) > 0 ? Number(tr[2]) : 1,
        hvacModes: normalizePairs(cl.hvac_modes),
        fanModes: normalizePairs(cl.fan_modes),
      };
    });
  }
  if(d && d.category === 'climate'){
    return [{
      siid: 2,
      onPiid: 1,
      modePiid: 2,
      targetTempPiid: 4,
      currentTempSiid: null,
      currentTempPiid: null,
      fanSiid: null,
      fanPiid: null,
      tMin: 16,
      tMax: 32,
      tStep: 1,
      hvacModes: [
        { value: 0, label: 'auto' },
        { value: 1, label: 'cool' },
        { value: 2, label: 'dry' },
        { value: 3, label: 'heat' },
        { value: 4, label: 'fan_only' },
      ],
      fanModes: [],
    }];
  }
  return [];
}

function fmtValues(d){
  const vals = d.values || {};
  const keys = Object.keys(vals);
  if(!keys.length && !d.last_event) return '<span class="muted">暂无上报</span>';
  if(d.category === 'sensor'){
    const pills = [];
    if('2:1' in vals){
      const occ = !!vals['2:1'];
      pills.push(`<span class="pill ${occ ? 'ok' : ''}">${occ ? '有人 / 触发' : '无人 / 正常'}</span>`);
    }
    for(const k of keys){
      if(k === '2:1') continue;
      pills.push(`<span class="pill mono">${esc(k)}=${esc(vals[k])}</span>`);
    }
    if(d.last_event) pills.push(`<span class="pill info">事件 ${esc(d.last_event)}</span>`);
    return `<div class="btn-group">${pills.join('')}</div>`;
  }
  const parts = [];
  const curtains = curtainSpecsFor(d);
  const lights = lightSpecsFor(d);
  const climates = climateSpecsFor(d);
  if(climates.length){
    climates.forEach((cl, i) => {
      const tag = climates.length > 1 ? `温控${i+1}:` : '';
      if(cl.onPiid !== null && `${cl.siid}:${cl.onPiid}` in vals){
        parts.push(tag + (vals[`${cl.siid}:${cl.onPiid}`] ? '开' : '关'));
      }
      if(cl.modePiid !== null && `${cl.siid}:${cl.modePiid}` in vals){
        const mv = Number(vals[`${cl.siid}:${cl.modePiid}`]);
        const found = cl.hvacModes.find(m => m.value === mv);
        parts.push(`模式 ${found ? found.label : mv}`);
      }
      if(cl.targetTempPiid !== null && `${cl.siid}:${cl.targetTempPiid}` in vals){
        parts.push(`目标 ${vals[`${cl.siid}:${cl.targetTempPiid}`]}°C`);
      }
      if(cl.currentTempPiid !== null && `${cl.currentTempSiid}:${cl.currentTempPiid}` in vals){
        parts.push(`室温 ${vals[`${cl.currentTempSiid}:${cl.currentTempPiid}`]}°C`);
      }
    });
  }
  if(curtains.length){
    curtains.forEach((c, i) => {
      const tag = curtains.length > 1 ? `窗帘${i+1}:` : '';
      const curKey = c.currentPiid !== null ? `${c.siid}:${c.currentPiid}` : '';
      const tgtKey = c.targetPiid !== null ? `${c.siid}:${c.targetPiid}` : '';
      const posRaw = (curKey && curKey in vals) ? vals[curKey] : ((tgtKey && tgtKey in vals) ? vals[tgtKey] : null);
      if(posRaw !== null && posRaw !== undefined){
        parts.push(`${tag}位置 ${posRaw}%`);
      }
      if(c.statusPiid !== null){
        const stKey = `${c.siid}:${c.statusPiid}`;
        if(stKey in vals){
          const sv = Number(vals[stKey]);
          if(sv === c.openingVal) parts.push(`${tag}打开中`);
          else if(sv === c.closingVal) parts.push(`${tag}关闭中`);
          else if(sv === c.stoppedVal) parts.push(`${tag}已停止`);
        }
      }
    });
  }
  if(lights.length){
    lights.forEach((ls, i) => {
      const tag = lights.length > 1 ? `灯${i+1}:` : '';
      const onKey = ls.onPiid !== null ? `${ls.siid}:${ls.onPiid}` : '';
      const briKey = ls.briPiid !== null ? `${ls.siid}:${ls.briPiid}` : '';
      const ctKey = ls.ctPiid !== null ? `${ls.siid}:${ls.ctPiid}` : '';
      const colKey = ls.colorPiid !== null ? `${ls.siid}:${ls.colorPiid}` : '';
      const modeKey = ls.modePiid !== null ? `${ls.siid}:${ls.modePiid}` : '';
      if(onKey && onKey in vals) parts.push(tag + (vals[onKey] ? '开' : '关'));
      if(briKey && briKey in vals){
        const rawBri = Number(vals[briKey]);
        const pct = Number.isFinite(rawBri) ? Math.round(rawBri * 100 / ls.briMax) : vals[briKey];
        parts.push(`${tag}亮度 ${pct}%`);
      }
      if(ctKey && ctKey in vals) parts.push(`色温 ${vals[ctKey]}K`);
      if(colKey && colKey in vals) parts.push(`RGB ${u32ToHexColor(vals[colKey])}`);
      if(modeKey && modeKey in vals && ls.effects.length){
        const mv = Number(vals[modeKey]);
        const eff = ls.effects.find(e => e.value === mv);
        parts.push(`灯效 ${eff ? eff.label : mv}`);
      }
    });
  }
  if(!climates.length && !curtains.length && !lights.length){
    const channels = Array.isArray(d.channels) && d.channels.length
      ? d.channels
      : Array.from({length: Math.max(1, d.ele_num || 1)}, (_, i) => 2 + i);
    channels.forEach((siid, i) => {
      const k = `${siid}:1`;
      if(k in vals){
        const tag = channels.length > 1 ? (siid === 2 + i ? `第${i+1}路:` : `路${i+1}(s${siid}):`) : '';
        parts.push(tag + (vals[k] ? '开' : '关'));
      }
    });
  }
  if(d.last_event) parts.push(`事件:${d.last_event}`);
  return parts.length ? esc(parts.join(' · ')) : `<span class="mono">${esc(JSON.stringify(vals))}</span>`;
}

function renderPrimaryControls(d){
  if(d.category === 'sensor'){
    return '<span class="muted">传感器（自动同步到 HA binary_sensor / sensor）</span>';
  }
  const did = esc(d.did);
  const dName = esc(d.name || d.did);
  const vals = d.values || {};
  const rows = [];
  const curtains = curtainSpecsFor(d);
  const lights = lightSpecsFor(d);
  const climates = climateSpecsFor(d);

  if(climates.length){
    climates.forEach((cl, i) => {
      const pfx = climates.length > 1 ? `温控${i+1} ` : '';
      const row1 = [];
      if(cl.onPiid !== null){
        row1.push(`<button type="button" class="sm ok" data-act="ctrl" data-did="${did}" data-siid="${cl.siid}" data-piid="${cl.onPiid}" data-val="true" aria-label="开启 ${dName} ${pfx}">${pfx}开</button>`);
        row1.push(`<button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${cl.siid}" data-piid="${cl.onPiid}" data-val="false" aria-label="关闭 ${dName} ${pfx}">${pfx}关</button>`);
      }
      if(cl.modePiid !== null && cl.hvacModes.length){
        const curMode = vals[`${cl.siid}:${cl.modePiid}`];
        const opts = cl.hvacModes.map(m => `<option value="${m.value}"${Number(curMode) === m.value ? ' selected' : ''}>${esc(m.label)}</option>`).join('');
        row1.push(`<select class="compact-sel" data-act="ctrl-select" data-did="${did}" data-siid="${cl.siid}" data-piid="${cl.modePiid}" aria-label="${dName} ${pfx}模式">${opts}</select>`);
      }
      if(cl.fanPiid !== null && cl.fanModes.length){
        const curFan = vals[`${cl.fanSiid}:${cl.fanPiid}`];
        const fOpts = cl.fanModes.map(f => `<option value="${f.value}"${Number(curFan) === f.value ? ' selected' : ''}>${esc(f.label)}</option>`).join('');
        row1.push(`<select class="compact-sel" data-act="ctrl-select" data-did="${did}" data-siid="${cl.fanSiid}" data-piid="${cl.fanPiid}" aria-label="${dName} ${pfx}风速">${fOpts}</select>`);
      }
      if(row1.length) rows.push(`<div class="ctrl-row">${row1.join('')}</div>`);
      if(cl.targetTempPiid !== null){
        const rawT = vals[`${cl.siid}:${cl.targetTempPiid}`];
        const curT = Number.isFinite(Number(rawT)) ? Math.max(cl.tMin, Math.min(cl.tMax, Number(rawT))) : Math.round((cl.tMin + cl.tMax) / 2);
        const keyT = `${did}_${cl.siid}_${cl.targetTempPiid}`;
        rows.push(`<div class="ctrl-row">
          <button type="button" class="sm" data-act="ctrl-step" data-did="${did}" data-siid="${cl.siid}" data-piid="${cl.targetTempPiid}" data-delta="-${cl.tStep}" data-target="${keyT}" aria-label="降低 ${dName} ${pfx}温度">-</button>
          <input type="number" class="climate-temp-inp" min="${cl.tMin}" max="${cl.tMax}" step="${cl.tStep}" inputmode="decimal" value="${curT}" aria-label="${dName} ${pfx}目标温度" data-num-for="${keyT}">
          <span class="muted">°C</span>
          <button type="button" class="sm" data-act="ctrl-step" data-did="${did}" data-siid="${cl.siid}" data-piid="${cl.targetTempPiid}" data-delta="${cl.tStep}" data-target="${keyT}" aria-label="升高 ${dName} ${pfx}温度">+</button>
          <button type="button" class="sm" data-act="ctrl-num" data-did="${did}" data-siid="${cl.siid}" data-piid="${cl.targetTempPiid}" aria-label="设置 ${dName} ${pfx}目标温度">设</button>
        </div>`);
      }
    });
  }

  if(curtains.length){
    curtains.forEach((c, i) => {
      const pfx = curtains.length > 1 ? `窗帘${i+1} ` : '';
      const curKey = c.currentPiid !== null ? `${c.siid}:${c.currentPiid}` : '';
      const tgtKey = c.targetPiid !== null ? `${c.siid}:${c.targetPiid}` : '';
      const posRaw = (curKey && curKey in vals) ? Number(vals[curKey]) : ((tgtKey && tgtKey in vals) ? Number(vals[tgtKey]) : 50);
      const posClamped = Number.isFinite(posRaw) ? Math.max(0, Math.min(100, Math.round(posRaw))) : 50;
      if(c.motorPiid !== null){
        rows.push(`<div class="ctrl-row">
          <button type="button" class="sm ok" data-act="ctrl" data-did="${did}" data-siid="${c.siid}" data-piid="${c.motorPiid}" data-val="${c.openVal}" aria-label="打开 ${dName} ${pfx}">${pfx}打开</button>
          <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${c.siid}" data-piid="${c.motorPiid}" data-val="${c.stopVal}" aria-label="暂停 ${dName} ${pfx}">暂停</button>
          <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${c.siid}" data-piid="${c.motorPiid}" data-val="${c.closeVal}" aria-label="关闭 ${dName} ${pfx}">关闭</button>
        </div>`);
      }else if(c.targetPiid !== null){
        rows.push(`<div class="ctrl-row">
          <button type="button" class="sm ok" data-act="ctrl" data-did="${did}" data-siid="${c.siid}" data-piid="${c.targetPiid}" data-val="100" aria-label="打开 ${dName} ${pfx}">${pfx}打开</button>
          <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${c.siid}" data-piid="${c.targetPiid}" data-val="0" aria-label="关闭 ${dName} ${pfx}">关闭</button>
        </div>`);
      }
      if(c.targetPiid !== null){
        rows.push(`<div class="ctrl-row">
          <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${c.siid}" data-piid="${c.targetPiid}" data-val="0" aria-label="${dName} ${pfx}位置 0%">0%</button>
          <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${c.siid}" data-piid="${c.targetPiid}" data-val="50" aria-label="${dName} ${pfx}位置 50%">50%</button>
          <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${c.siid}" data-piid="${c.targetPiid}" data-val="100" aria-label="${dName} ${pfx}位置 100%">100%</button>
          <input type="number" class="curtain-pos-inp" min="0" max="100" step="1" inputmode="numeric" value="${posClamped}" aria-label="${dName} ${pfx}目标位置百分比" data-num-for="${did}_${c.siid}_${c.targetPiid}">
          <span class="muted">%</span>
          <button type="button" class="sm" data-act="ctrl-num" data-did="${did}" data-siid="${c.siid}" data-piid="${c.targetPiid}" aria-label="设置 ${dName} ${pfx}目标位置">设</button>
        </div>`);
      }
    });
  }

  if(lights.length){
    lights.forEach((ls, i) => {
      const pfx = lights.length > 1 ? `灯${i+1} ` : '';
      const row1 = [];
      if(ls.onPiid !== null){
        row1.push(`<button type="button" class="sm ok" data-act="ctrl" data-did="${did}" data-siid="${ls.siid}" data-piid="${ls.onPiid}" data-val="true">${pfx}开</button>`);
        row1.push(`<button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${ls.siid}" data-piid="${ls.onPiid}" data-val="false">${pfx}关</button>`);
      }
      if(ls.briPiid !== null){
        const rawBri = Number((vals[`${ls.siid}:${ls.briPiid}`]) ?? Math.round(ls.briMax * 0.5));
        const briPct = Math.max(0, Math.min(100, Math.round(rawBri * 100 / ls.briMax)));
        const b20 = Math.max(ls.briMin, Math.round(ls.briMax * 0.2));
        const b60 = Math.max(ls.briMin, Math.round(ls.briMax * 0.6));
        row1.push(`<button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${ls.siid}" data-piid="${ls.briPiid}" data-val="${b20}">20%</button>`);
        row1.push(`<button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${ls.siid}" data-piid="${ls.briPiid}" data-val="${b60}">60%</button>`);
        row1.push(`<button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${ls.siid}" data-piid="${ls.briPiid}" data-val="${ls.briMax}">100%</button>`);
        row1.push(`<span class="muted">${briPct}%</span>`);
      }
      if(row1.length) rows.push(`<div class="ctrl-row">${row1.join('')}</div>`);
      if(ls.ctPiid !== null){
        const ctMid = (ls.ctMin === 2700 && ls.ctMax === 6500) ? 4000 : Math.round((ls.ctMin + ls.ctMax) / 200) * 100;
        rows.push(`<div class="ctrl-row">
          <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${ls.siid}" data-piid="${ls.ctPiid}" data-val="${ls.ctMin}">暖光 ${ls.ctMin}K</button>
          <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${ls.siid}" data-piid="${ls.ctPiid}" data-val="${ctMid}">自然 ${ctMid}K</button>
          <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${ls.siid}" data-piid="${ls.ctPiid}" data-val="${ls.ctMax}">白光 ${ls.ctMax}K</button>
        </div>`);
      }
      if(ls.colorPiid !== null || (ls.modePiid !== null && ls.effects.length)){
        const rowExtra = [];
        if(ls.colorPiid !== null){
          const hexCol = u32ToHexColor(vals[`${ls.siid}:${ls.colorPiid}`]);
          rowExtra.push(`<input type="color" class="rgb-picker" value="${hexCol}" data-act="ctrl-color" data-did="${did}" data-siid="${ls.siid}" data-piid="${ls.colorPiid}" aria-label="${dName} ${pfx}RGB 颜色">`);
          rowExtra.push(`<span class="mono muted">${hexCol}</span>`);
        }
        if(ls.modePiid !== null && ls.effects.length){
          const curEff = vals[`${ls.siid}:${ls.modePiid}`];
          const effOpts = ls.effects.map(ef => `<option value="${ef.value}"${Number(curEff) === ef.value ? ' selected' : ''}>${esc(ef.label)}</option>`).join('');
          rowExtra.push(`<select class="compact-sel" data-act="ctrl-select" data-did="${did}" data-siid="${ls.siid}" data-piid="${ls.modePiid}" aria-label="${dName} ${pfx}灯效/场景">${effOpts}</select>`);
        }
        rows.push(`<div class="ctrl-row">${rowExtra.join('')}</div>`);
      }
    });
  }

  if(!climates.length && !curtains.length && !lights.length){
    const channels = Array.isArray(d.channels) && d.channels.length
      ? d.channels.slice(0, 8)
      : Array.from({length: Math.max(1, Math.min(8, Number(d.ele_num) || 1))}, (_, i) => 2 + i);
    const btns = [];
    channels.forEach((siid, i) => {
      const prefix = channels.length > 1 ? (siid === 2 + i ? `路${i+1}` : `路${i+1}(s${siid})`) : '';
      btns.push(`<button type="button" class="sm ok" data-act="ctrl" data-did="${did}" data-siid="${siid}" data-piid="1" data-val="true">${prefix}开</button>`);
      btns.push(`<button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${siid}" data-piid="1" data-val="false">${prefix}关</button>`);
    });
    rows.push(`<div class="ctrl-row">${btns.join('')}</div>`);
  }
  return rows.join('');
}

function buildSpecItemEl(d, p){
  const item = document.createElement('div');
  item.className = 'spec-item';
  item.dataset.sp = `${p.siid}_${p.piid}`;
  item._kind = p.kind;
  const did = esc(d.did);
  const label = `<span class="muted">${esc(p.name)}:</span>`;
  if(p.kind === 'switch'){
    item.innerHTML = `${label}
      <button type="button" class="sm ok" data-act="ctrl" data-did="${did}" data-siid="${p.siid}" data-piid="${p.piid}" data-val="true">开</button>
      <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${p.siid}" data-piid="${p.piid}" data-val="false">关</button>`;
    item._onBtn = item.querySelector('button[data-val="true"]');
  }else if(p.kind === 'select' && Array.isArray(p.options)){
    item.innerHTML = `${label}<select data-act="ctrl-select" data-did="${did}" data-siid="${p.siid}" data-piid="${p.piid}"></select>`;
    item._sel = item.querySelector('select');
  }else if(p.kind === 'number'){
    item.innerHTML = `${label}
      <input type="number" style="width:76px" data-num-for="${did}_${p.siid}_${p.piid}">
      ${p.unit ? `<span class="muted">${esc(p.unit)}</span>` : ''}
      <button type="button" class="sm" data-act="ctrl-num" data-did="${did}" data-siid="${p.siid}" data-piid="${p.piid}">设</button>`;
    item._inp = item.querySelector('input');
  }else{
    item.innerHTML = `${label}<span class="pill mono"></span>`;
    item._pill = item.querySelector('.pill');
  }
  patchSpecItemEl(item, p);
  return item;
}

function patchSpecItemEl(item, p){
  if(p.kind === 'switch' && item._onBtn){
    item._onBtn.classList.toggle('primary', p.value === true);
    item._onBtn.classList.toggle('ok', p.value !== true);
  }else if(p.kind === 'select' && item._sel && Array.isArray(p.options)){
    const sel = item._sel;
    if(document.activeElement === sel) return;
    const optsSig = p.options.map(o => `${o.value}:${o.label}`).join('|');
    if(item._optsSig !== optsSig){
      sel.innerHTML = p.options.map(o => `<option value="${o.value}">${esc(o.label)}</option>`).join('');
      item._optsSig = optsSig;
    }
    if(p.value !== undefined && p.value !== null){
      const nextVal = String(p.value);
      if(sel.value !== nextVal) sel.value = nextVal;
    }
  }else if(p.kind === 'number' && item._inp){
    const inp = item._inp;
    if(document.activeElement === inp) return;
    const lo = String(p.min ?? 0), hi = String(p.max ?? 100), st = String(p.step ?? 1);
    const cur = String(p.value ?? p.min ?? 0);
    if(inp.min !== lo) inp.min = lo;
    if(inp.max !== hi) inp.max = hi;
    if(inp.step !== st) inp.step = st;
    if(inp.value !== cur) inp.value = cur;
  }else if(item._pill){
    const disp = String(p.value_label ?? (p.value === undefined || p.value === null ? '--' : (String(p.value) + (p.unit ? ' ' + p.unit : ''))));
    if(item._pill.textContent !== disp) item._pill.textContent = disp;
  }
}

function patchSpecDetails(ctrlBox, d){
  const props = (d.spec && Array.isArray(d.spec.props)) ? d.spec.props : [];
  if(!props.length){
    if(ctrlBox._specDetails){
      ctrlBox._specDetails.remove();
      ctrlBox._specDetails = null;
    }
    return;
  }
  let details = ctrlBox._specDetails;
  if(!details){
    details = document.createElement('details');
    details.className = 'spec-details';
    const sum = document.createElement('summary');
    const grid = document.createElement('div');
    grid.className = 'spec-grid';
    details.append(sum, grid);
    details._sum = sum;
    details._grid = grid;
    ctrlBox.appendChild(details);
    ctrlBox._specDetails = details;
  }
  const sumTxt = `MIoT 扩展参数与设置 (${props.length})`;
  if(details._sum.textContent !== sumTxt) details._sum.textContent = sumTxt;

  const grid = details._grid;
  const existing = new Map();
  for(const ch of grid.children){
    if(ch.dataset && ch.dataset.sp) existing.set(ch.dataset.sp, ch);
  }
  const nextKeys = new Set(props.map(p => `${p.siid}_${p.piid}`));
  for(const [k, node] of existing){
    if(!nextKeys.has(k)) node.remove();
  }
  props.forEach((p, idx) => {
    const k = `${p.siid}_${p.piid}`;
    let node = existing.get(k);
    if(!node || node._kind !== p.kind){
      const fresh = buildSpecItemEl(d, p);
      if(node) node.replaceWith(fresh);
      else grid.insertBefore(fresh, grid.children[idx] || null);
      node = fresh;
    }else{
      if(grid.children[idx] !== node) grid.insertBefore(node, grid.children[idx] || null);
      patchSpecItemEl(node, p);
    }
  });
}

function patchCellHtml(td, html){
  if(td._h === html) return;
  td.innerHTML = html;
  td._h = html;
}

function patchKeyedRows(tbodyId, items, getKey, colSpan, emptyText, renderCells, skipCellFn){
  const tbody = $(tbodyId);
  if(!tbody) return;
  if(!items || !items.length){
    if(!tbody.querySelector('tr[data-empty="1"]')){
      tbody.innerHTML = `<tr data-empty="1"><td colspan="${colSpan}" class="muted">${esc(emptyText)}</td></tr>`;
    }
    return;
  }
  const emptyRow = tbody.querySelector('tr[data-empty="1"]');
  if(emptyRow) emptyRow.remove();

  const existing = new Map();
  for(const tr of tbody.children){
    if(tr.dataset && tr.dataset.rowKey !== undefined) existing.set(tr.dataset.rowKey, tr);
  }
  const nextKeys = new Set();
  items.forEach((item, idx) => {
    const key = String(getKey(item, idx));
    nextKeys.add(key);
  });
  for(const [k, tr] of existing){
    if(!nextKeys.has(k)) tr.remove();
  }
  items.forEach((item, idx) => {
    const key = String(getKey(item, idx));
    let tr = existing.get(key);
    if(!tr){
      tr = document.createElement('tr');
      tr.dataset.rowKey = key;
      for(let i = 0; i < colSpan; i++) tr.appendChild(document.createElement('td'));
    }
    if(tbody.children[idx] !== tr) tbody.insertBefore(tr, tbody.children[idx] || null);
    const cellsHtml = renderCells(item, idx);
    for(let i = 0; i < colSpan; i++){
      const td = tr.cells[i];
      if(skipCellFn && skipCellFn(td, i)) continue;
      patchCellHtml(td, cellsHtml[i] ?? '');
    }
  });
}

function patchMeshDevices(devices){
  const tbody = $('meshDevs');
  if(!tbody) return;
  if(!devices.length){
    if(!tbody.querySelector('tr[data-empty="1"]')){
      tbody.innerHTML = '<tr data-empty="1"><td colspan="6" class="muted">尚未添加 Mesh 设备：点右上角「按键识别添加开关 / 灯」，按一下领普开关即可自动识别保存！</td></tr>';
    }
    return;
  }
  const emptyRow = tbody.querySelector('tr[data-empty="1"]');
  if(emptyRow) emptyRow.remove();

  const existing = new Map();
  for(const tr of tbody.children){
    if(tr.dataset && tr.dataset.did) existing.set(tr.dataset.did, tr);
  }
  const nextDids = new Set(devices.map(d => d.did));
  for(const [did, tr] of existing){
    if(!nextDids.has(did)) tr.remove();
  }

  devices.forEach((d, idx) => {
    let tr = existing.get(d.did);
    if(!tr){
      tr = document.createElement('tr');
      tr.dataset.did = d.did;
      for(let i = 0; i < 6; i++) tr.appendChild(document.createElement('td'));
    }
    if(tbody.children[idx] !== tr) tbody.insertBefore(tr, tbody.children[idx] || null);

    const did = esc(d.did);
    const pending = !d.pri_address;
    const isGroup = !!(d.is_group || isGroupAddr(d.pri_address));
    const badges = [];
    if(isGroup) badges.push('<span class="pill info">组控</span>');
    if(!d.saved) badges.push('<span class="pill warn">自动发现·未保存</span>');
    if(pending) badges.push('<span class="pill warn">待按键绑定</span>');
    const effProto = (d.proto && d.proto !== 'auto') ? d.proto : (d.learned_proto || '');
    if(!isGroup && effProto === 'miot') badges.push('<span class="pill info">MIoT 0x038F</span>');
    else if(!isGroup && effProto === 'sig') badges.push('<span class="pill info">SIG</span>');
    if(d.has_dev_key) badges.push('<span class="pill info">DevKey</span>');
    const macLine = d.mac ? `<div class="mono muted">${esc(d.mac)}</div>` : '';
    const addrCol = pending
      ? '<span class="pill warn">尚未绑定（请按一下开关）</span>'
      : (isGroup
        ? `<div class="mono">${esc(fmtHexAddr(d.pri_address))}</div><div class="muted">Mesh 组播</div>`
        : `<div class="mono">${esc(d.mac || fmtAddrSpan(d.pri_address, d.ele_num))}</div>${d.mac ? `<div class="muted mono">内部 ${esc(fmtAddrSpan(d.pri_address, d.ele_num))}</div>` : ''}`);

    patchCellHtml(tr.cells[0], `<div>${esc(d.name)}</div>${macLine}<div class="btn-group" style="margin-top:3px">${badges.join('')}</div>`);
    patchCellHtml(tr.cells[1], addrCol);
    patchCellHtml(tr.cells[2], isGroup ? `${esc(d.category)} (组控)` : `${esc(d.category)} (${d.ele_num}路)`);
    patchCellHtml(tr.cells[3], fmtValues(d));

    const ctrlCell = tr.cells[4];
    if(pending){
      ctrlCell._ctrlBox = null;
      patchCellHtml(ctrlCell, `<button type="button" class="sm primary" data-act="bind-learn" data-did="${did}" data-name="${esc(d.name)}">按键绑定</button>`);
    }else{
      let box = ctrlCell._ctrlBox;
      if(!box){
        ctrlCell.textContent = '';
        ctrlCell._h = '';
        box = document.createElement('div');
        box.className = 'ctrl-box';
        const prim = document.createElement('div');
        prim.className = 'ctrl-primary';
        box.appendChild(prim);
        box._prim = prim;
        box._specDetails = null;
        ctrlCell.appendChild(box);
        ctrlCell._ctrlBox = box;
      }
      const primHtml = renderPrimaryControls(d);
      const actEl = document.activeElement;
      const primFocused = !!(actEl && box._prim.contains(actEl) && (actEl.tagName === 'INPUT' || actEl.tagName === 'SELECT'));
      if(!primFocused && box._prim._h !== primHtml){
        box._prim.innerHTML = primHtml;
        box._prim._h = primHtml;
      }
      patchSpecDetails(box, d);
    }

    patchCellHtml(tr.cells[5], `<div class="btn-group">
      ${!d.saved ? `<button type="button" class="sm primary" data-act="save-disc" data-did="${did}">保存</button>` : ''}
      ${!pending && !isGroup ? `<button type="button" class="sm" data-act="query-dev" data-did="${did}">查状态</button>` : ''}
      <button type="button" class="sm" data-act="edit-dev" data-did="${did}">编辑</button>
      ${d.has_dev_key && !pending && !isGroup ? `<button type="button" class="sm" data-act="cfg-dev" data-did="${did}">下发AppKey</button>` : ''}
      <button type="button" class="sm danger" data-act="del-dev" data-did="${did}">删</button>
    </div>`);
  });
}

function makeEvtRow(e){
  const row = document.createElement('div');
  const ts = document.createElement('span');
  ts.className = 'muted';
  ts.textContent = e.ts || '';
  row.append(ts, ` [${e.kind || ''}] ${e.summary || ''}`);
  return row;
}

function patchEvtLog(events){
  const el = $('evtLog');
  if(!el) return;
  if(!events.length){
    if(!state.evtInit || !state.evtEmpty){
      el.textContent = '等待 BLE 广播或 Mesh 事件...';
      state.evtInit = true;
      state.evtEmpty = true;
      state.lastEvtId = 0;
    }
    return;
  }
  const latestId = Number(events[events.length - 1].id || 0);
  const firstId = Number(events[0].id || 0);
  if(!latestId){
    const html = events.slice().reverse().map(e =>
      `<div><span class="muted">${esc(e.ts)}</span> [${esc(e.kind)}] ${esc(e.summary)}</div>`
    ).join('');
    setHtmlIfChanged('evtLog', html);
    state.evtInit = true;
    state.evtEmpty = false;
    return;
  }
  if(state.evtInit && !state.evtEmpty && latestId === state.lastEvtId) return;
  if(!state.evtInit || state.evtEmpty || firstId > state.lastEvtId){
    const frag = document.createDocumentFragment();
    for(let i = events.length - 1; i >= 0; i--) frag.appendChild(makeEvtRow(events[i]));
    el.textContent = '';
    el.appendChild(frag);
    state.lastEvtId = latestId;
    state.evtInit = true;
    state.evtEmpty = false;
    return;
  }
  const added = events.filter(e => Number(e.id || 0) > state.lastEvtId);
  if(!added.length) return;
  const prevTop = el.scrollTop;
  const prevHeight = el.scrollHeight;
  const frag = document.createDocumentFragment();
  for(let i = added.length - 1; i >= 0; i--) frag.appendChild(makeEvtRow(added[i]));
  el.prepend(frag);
  while(el.childElementCount > 80) el.lastElementChild.remove();
  if(prevTop > 4) el.scrollTop = prevTop + (el.scrollHeight - prevHeight);
  state.lastEvtId = latestId;
}

function setMsg(id, text, isErr=false){
  const el = $(id);
  if(!el) return;
  el.textContent = text;
  el.classList.toggle('err', !!isErr);
}

function clearPollTimer(){
  if(state.pollTimer){ clearTimeout(state.pollTimer); state.pollTimer = null; }
}

function nextPollDelayMs(){
  const dlg = $('learnDialog');
  const baseMs = (dlg && dlg.open) ? 1000 : 4000;
  return state.pollErrorCount > 0
    ? Math.min(30000, baseMs * Math.pow(2, Math.min(state.pollErrorCount, 4)))
    : baseMs;
}

function scheduleNextPoll(){
  clearPollTimer();
  if(document.visibilityState === 'hidden') return;
  state.pollTimer = setTimeout(refresh, nextPollDelayMs());
}

async function refresh(){
  if(state.refreshInFlight) return;
  clearPollTimer();
  state.refreshInFlight = true;
  try{
    const s = await api('api/status');
    $('connCard').hidden = true;
    state.pollErrorCount = 0;
    if(!s) return;
    state.status = s;
    state.nextAddrHex = s.mesh.next_free_address_hex || '0x0010';
    state.devicesByDid = {};
    for(const d of (s.mesh.devices || [])) state.devicesByDid[d.did] = d;

    setTextIfChanged('ver', 'v' + (s.version || APP_VER));
    setTextIfChanged('nextAddrPill', `建议空闲地址: ${state.nextAddrHex} (${s.mesh.next_free_address || 16})`);

    const gb = $('gattBadge');
    if(s.pool.gatt_session){
      gb.className = 'pill ok';
      setTextIfChanged('gattBadge', `GATT Proxy: ${s.pool.gatt_session.ble_mac} (${s.pool.gatt_session.proxy})`);
      gb.title = '';
    }else if(s.local_ble && s.local_ble.connected){
      gb.className = 'pill ok';
      setTextIfChanged('gattBadge', `GATT Proxy: ${s.local_ble.ble_mac || 'local'} (本机 BLE)`);
      gb.title = '';
    }else{
      gb.className = 'pill warn';
      setTextIfChanged('gattBadge', `GATT Proxy: 未连接 (匹配候选 ${s.pool.candidates})`);
      gb.title = s.pool.last_gatt_error || '';
    }

    const mb = $('mqttBadge');
    mb.className = s.mqtt.connected ? 'pill ok' : (s.mqtt.last_error ? 'pill err' : 'pill');
    setTextIfChanged('mqttBadge', s.mqtt.connected
      ? `MQTT: 已连接 (${s.mqtt.published})`
      : (s.config.mqtt.enabled ? (`MQTT: ${s.mqtt.last_error || '重连中'}`) : 'MQTT: 未启用'));

    // Local host / TV-box BLE bar
    const lb = s.local_ble || {};
    const lbChk = $('localBleChk');
    const lbInp = $('localBleAdapter');
    const lbPill = $('localBlePill');
    if(lbChk && document.activeElement !== lbChk) lbChk.checked = lb.enabled !== false;
    if(lbInp && document.activeElement !== lbInp && (lbInp.value === '' || lbInp.value === (lb.adapter || ''))){
      lbInp.value = lb.adapter || '';
    }
    if(lbPill){
      if(lb.connected){
        lbPill.className = 'pill ok';
        setTextIfChanged('localBlePill', `已连接 0x1828 (${lb.ble_mac || 'local'})`);
      }else if(lb.active){
        lbPill.className = 'pill info';
        setTextIfChanged('localBlePill', '扫描监听中');
      }else if(lb.enabled === false){
        lbPill.className = 'pill';
        setTextIfChanged('localBlePill', '已关闭');
      }else if(lb.error){
        lbPill.className = 'pill warn';
        setTextIfChanged('localBlePill', lb.error);
      }else{
        lbPill.className = 'pill warn';
        setTextIfChanged('localBlePill', '未启动');
      }
    }

    // Diagnostics banners
    const diagCard = $('diagCard');
    const diags = s.diagnostics || [];
    diagCard.hidden = diags.length === 0;
    setHtmlIfChanged('diagList', diags.map(d =>
      `<div class="banner ${esc(d.level)}">${esc(d.message)}</div>`
    ).join(''));

    // Proxies table (keyed patching preserves open popover tooltips and focused buttons)
    const conflictTip = 'ESPHome 蓝牙代理同一时间仅允许单个原始广播订阅者（如 HA 内置 ESPHome / Xiaomi BLE 正在使用）。建议在 HA 中安装本项目的 HACS 集成以零冲突共享 HA 蓝牙管线。';
    patchKeyedRows(
      'proxyList',
      s.pool.proxies || [],
      p => `${p.host}:${p.port}`,
      4,
      '尚未添加 ESPHome 代理',
      (p, idx) => {
        const tipId = `proxyConflictTip_${idx}`;
        const conflictBadge = p.subscription_conflict
          ? ` <span class="pill warn" title="${esc(conflictTip)}">订阅冲突</span>`
            + `<button type="button" class="sm tip-btn" interestfor="${tipId}" popovertarget="${tipId}" popovertargetaction="show" aria-expanded="false" aria-label="查看 ${esc(p.name)} 订阅冲突说明">?</button>`
            + `<div id="${tipId}" popover="hint" role="tooltip" class="tip-pop">${esc(conflictTip)}</div>`
          : '';
        return [
          `${esc(p.name)}${p.supports_adv_tx ? ' <span class="pill ok">0x2A TX</span>' : ''}`,
          `<span class="mono">${esc(p.host)}:${p.port}</span>`,
          `<div class="btn-group"><span class="pill ${p.connected ? 'ok' : 'warn'}">${p.connected ? `在线 · 广播 ${p.adv_count} · 槽 ${p.connections_free}/${p.connections_limit}` : esc(p.last_error || '连接中')}</span>${conflictBadge}</div>`,
          `<button type="button" class="sm danger" data-act="del-proxy" data-host="${esc(p.host)}" data-port="${p.port}">删</button>`,
        ];
      },
      (td, colIdx) => colIdx === 2 && !!(td.querySelector(':popover-open') || (document.activeElement && td.contains(document.activeElement))),
    );

    // Mesh key summary
    const m = s.mesh;
    const st = s.pool.stats || {};
    const ctlHex = fmtHexAddr(m.unicast_address || 1);
    setHtmlIfChanged('meshSummary', m.keys_ready
      ? `状态: <b style="color:var(--ok)">已就绪</b> · 控制地址: <span class="mono">${ctlHex}</span> · NetworkID: <span class="mono">${esc(m.network_id)}</span> · NID: <span class="mono">0x${m.nid.toString(16)}</span> · IV: ${m.iv_index} · SEQ: ${m.seq} · 收包 GATT:${st.mesh_gatt_rx || 0} / 0x2A:${st.mesh_adv_rx || 0}${st.mesh_adv_rx_unmatched ? ` (<span style="color:var(--warn)">未解密:${st.mesh_adv_rx_unmatched}</span>)` : ''}`
      : '状态: <b style="color:var(--warn)">未配置 NetKey / AppKey</b>');
    if(!state.dirty.meshKeys){
      if(document.activeElement !== $('ivIndex')) $('ivIndex').value = m.iv_index;
      if(document.activeElement !== $('uniAddr')) $('uniAddr').value = m.unicast_address > 1 ? ctlHex : String(m.unicast_address);
    }

    // Nearby discovery tables (keyed patching prevents scrollbar/focus loss)
    const nb = s.pool.nearby || {};
    setTextIfChanged(
      'nearbyStats',
      `累计广播 ${st.adv_total || 0} · 0x1828:${(nb.mesh_proxies||[]).length} · 0x1827:${(nb.unprov_sig||[]).length} · 被动传感器:${(nb.mibeacon||[]).length}`
    );

    patchKeyedRows(
      'unprovSigList',
      nb.unprov_sig || [],
      u => u.mac,
      4,
      '暂未扫到待配网 0x1827 标准 SIG Mesh 设备',
      u => [
        `<div class="mono">${esc(u.mac)}</div><div class="muted">${esc(u.local_name || (u.uuid ? 'UUID:' + u.uuid.slice(0,12) + '…' : 'SIG PB-GATT'))}</div>`,
        `<span class="mono">${u.rssi} dBm</span>`,
        `<span class="muted">${esc(u.proxy)}</span>`,
        `<button type="button" class="sm primary" data-act="open-prov" data-mac="${esc(u.mac)}" data-proxy="${esc(u.proxy)}" data-name="${esc(u.local_name || '')}">一键离线配网</button>`,
      ],
    );

    patchKeyedRows(
      'nearbyProxyList',
      nb.mesh_proxies || [],
      p => p.mac,
      4,
      '暂未扫到 0x1828 Mesh Proxy 节点',
      p => [
        `<div class="mono">${esc(p.mac)}</div>${p.saved_name ? `<div class="muted">${esc(p.saved_name)}</div>` : ''}`,
        `<span class="mono">${esc(p.network_id || (p.id_type === 1 ? 'NodeIdentity' : '--'))}</span>`,
        `<span class="mono">${p.rssi} dBm</span>`,
        `<div class="btn-group">${p.matches_network
          ? `<span class="pill ok">已匹配</span><button type="button" class="sm" data-act="fill-mesh-mac" data-mac="${esc(p.mac)}">按 MAC 添加</button>`
          : (m.keys_ready ? (p.is_saved_device ? '<span class="pill err">自家设备·密钥不匹配</span>' : '<span class="pill warn">其他网络/邻居</span>') : '<span class="pill warn">未配密钥</span>')}</div>`,
      ],
    );

    patchKeyedRows(
      'unprovMiList',
      nb.unprov_xiaomi || [],
      u => u.mac,
      4,
      '暂未扫到小米待入网设备',
      u => [
        `<span class="mono">${esc(u.mac)}</span>`,
        `<span class="mono">${u.pdid}</span>`,
        `<span class="mono">${u.rssi} dBm</span>`,
        '<span class="muted">小米原厂待入网（需先在米家/XiaomiHub 入网）</span>',
      ],
    );

    patchKeyedRows(
      'nearbyMbList',
      nb.mibeacon || [],
      b => b.mac,
      4,
      '暂未扫到被动 BLE / MiBeacon 传感器',
      b => [
        `<div class="mono">${esc(b.mac)}</div><div class="muted">${b.pdid ? `PDID ${b.pdid} · v${b.version}` : esc(b.local_name || '多品牌被动 BLE')}</div>`,
        `<span class="mono">${b.rssi} dBm</span>`,
        b.saved ? '<span class="pill ok">已添加</span>' : (b.encrypted ? '<span class="pill warn">加密·缺Key</span>' : '<span class="pill info">明文</span>'),
        `<button type="button" class="sm" data-act="fill-mb" data-mac="${esc(b.mac)}" data-name="${esc(b.saved_name || b.local_name || ('BLE ' + b.mac.slice(-5)))}">填入表单</button>`,
      ],
    );

    // Mesh devices table (keyed incremental patching preserves open <details> & active inputs)
    patchMeshDevices(s.mesh.devices || []);

    // Sync live Learn Mode dialog if open
    renderLearnState(s.mesh.learn);

    // Saved MiBeacon table
    patchKeyedRows(
      'mbDevs',
      s.mibeacon || [],
      b => b.mac,
      5,
      '暂无已保存的被动 BLE / MiBeacon 传感器',
      b => [
        esc(b.name),
        `<span class="mono">${esc(b.mac)}</span>`,
        b.has_beaconkey ? '<span class="pill ok">已配Key</span>' : '<span class="pill">明文</span>',
        `<span class="mono">${esc(JSON.stringify(b.readings || {}))}</span>`,
        `<button type="button" class="sm danger" data-act="del-mb" data-mac="${esc(b.mac)}">删</button>`,
      ],
    );

    // Sync MQTT fields only when form is not dirty
    const mq = s.config.mqtt;
    if(!state.dirty.mqtt){
      $('mHost').value = mq.host || '';
      $('mPort').value = mq.port || 1883;
      $('mUser').value = mq.username || '';
      $('mEn').checked = !!mq.enabled;
      $('mTls').checked = !!mq.tls;
    }

    patchEvtLog(s.recent_events || []);
  }catch(e){
    console.error(e);
    state.pollErrorCount += 1;
    const waitS = Math.round(nextPollDelayMs() / 1000);
    $('connBanner').textContent = `与后端服务通信失败（${e.message || '网络异常'}），将在 ${waitS} 秒后重试...`;
    $('connCard').hidden = false;
  }finally{
    state.refreshInFlight = false;
    scheduleNextPoll();
  }
}

// Track unsaved edits in polled forms so background refresh never reverts user input
for(const id of ['netKey', 'appKey', 'ivIndex', 'uniAddr']){
  const el = $(id);
  el.addEventListener('input', () => { state.dirty.meshKeys = true; });
  el.addEventListener('change', () => { state.dirty.meshKeys = true; });
}
for(const id of ['mHost', 'mPort', 'mUser', 'mPass', 'mEn', 'mTls']){
  const el = $(id);
  el.addEventListener('input', () => { state.dirty.mqtt = true; });
  el.addEventListener('change', () => { state.dirty.mqtt = true; });
}

// Dialog light-dismiss fallback for browsers without native HTMLDialogElement.closedBy
if(!('closedBy' in HTMLDialogElement.prototype)){
  const outside = (e, dlg) => {
    const r = dlg.getBoundingClientRect();
    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
  };
  for(const dlg of document.querySelectorAll('dialog[closedby="any"]')){
    let pressedOutside = false;
    dlg.addEventListener('pointerdown', e => {
      pressedOutside = outside(e, dlg);
    });
    dlg.addEventListener('pointerup', e => {
      if(dlg.id === 'provDialog' && state.provRunning) return;
      if(pressedOutside && outside(e, dlg)) dlg.close();
    });
  }
}
for(const dlg of document.querySelectorAll('dialog')){
  dlg.addEventListener('close', () => { dlg.returnValue = ''; });
}

// Toggletip popover="hint" fallback & aria-expanded synchronization
{
  const probe = document.createElement('div');
  if('popover' in probe){
    probe.popover = 'hint';
    if(probe.popover !== 'hint'){
      document.addEventListener('beforetoggle', e => {
        const tgt = e.target;
        if(e.newState === 'open' && tgt && tgt.getAttribute && tgt.getAttribute('popover') === 'hint' && tgt.id){
          if(document.querySelector(`[popovertarget="${CSS.escape(tgt.id)}"]`)){
            tgt.popover = 'auto';
          }
        }
      }, true);
    }
    document.addEventListener('toggle', e => {
      const tgt = e.target;
      if(!tgt || !tgt.id || !tgt.hasAttribute || !tgt.hasAttribute('popover')) return;
      const expanded = e.newState === 'open' ? 'true' : 'false';
      for(const btn of document.querySelectorAll(`[popovertarget="${CSS.escape(tgt.id)}"]`)){
        btn.setAttribute('aria-expanded', expanded);
      }
    }, true);
  }
}

// Validation helpers for unicast / Mesh group address (validate on blur/submit, clear on input)
const dAddrEl = $('dAddr');
function validateAddrField(el){
  const v = el.value.trim();
  if(!v){ el.setCustomValidity(''); el.removeAttribute('aria-invalid'); return false; }
  if(parseAddrClient(v, true) === null){
    el.setCustomValidity('请输入单播地址 0x0001～0x7FFF 或组控地址 0xC000～0xFEFF（如 0x0010、0xC001）');
    el.setAttribute('aria-invalid', 'true');
    return false;
  }
  el.setCustomValidity('');
  el.removeAttribute('aria-invalid');
  return true;
}
dAddrEl.addEventListener('blur', () => { if(dAddrEl.value.trim()) validateAddrField(dAddrEl); });
dAddrEl.addEventListener('input', () => { dAddrEl.setCustomValidity(''); dAddrEl.removeAttribute('aria-invalid'); });

// Header & toolbar actions
$('btnRefresh').addEventListener('click', () => {
  state.statusEtag = '';
  state.pollErrorCount = 0;
  refresh();
});

$('btnScanMdns').addEventListener('click', async () => {
  const out = $('mdnsOut');
  out.textContent = '正在扫描局域网 _esphomelib._tcp.local. ...';
  try{
    const r = await api('api/discover/esphome');
    if(!r.devices.length){
      out.textContent = '未扫描到 ESPHome 设备（Docker 环境需使用 host 网络，也可手动填 IP）';
      return;
    }
    out.innerHTML = '发现: ' + r.devices.map(d =>
      `<button type="button" class="sm" data-act="fill-proxy" data-host="${esc(d.host)}" data-port="${d.port}" data-name="${esc(d.name)}">${esc(d.name)} (${esc(d.host)})</button>`
    ).join(' ');
  }catch(e){
    out.textContent = '扫描失败: ' + e.message;
  }
});

$('mdnsOut').addEventListener('click', e => {
  const btn = e.target.closest('button[data-act="fill-proxy"]');
  if(!btn) return;
  $('pHost').value = btn.dataset.host || '';
  $('pPort').value = btn.dataset.port || '6053';
  $('pName').value = btn.dataset.name || '';
  $('pPsk').focus();
});

async function saveLocalBle(){
  try{
    const r = await api('api/local_ble', {
      method: 'POST',
      body: JSON.stringify({
        enabled: !!$('localBleChk').checked,
        adapter: $('localBleAdapter').value.trim(),
      }),
    });
    const lb = r.local_ble || {};
    setMsg(
      'proxyMsg',
      lb.error
        ? lb.error
        : (lb.enabled ? '已启用本机 / 盒子自带蓝牙扫描' : '已关闭本机蓝牙'),
      !!lb.error
    );
    refresh();
  }catch(err){ setMsg('proxyMsg', '设置本机蓝牙失败: ' + err.message, true); }
}

$('saveLocalBleBtn').addEventListener('click', saveLocalBle);
$('localBleChk').addEventListener('change', saveLocalBle);

$('proxyForm').addEventListener('submit', async e => {
  e.preventDefault();
  const host = $('pHost').value.trim();
  if(!host){ setMsg('proxyMsg', '请填写 ESP32 IP 或主机名', true); $('pHost').focus(); return; }
  try{
    await api('api/proxies', {
      method: 'POST',
      body: JSON.stringify({
        host,
        port: +$('pPort').value || 6053,
        name: $('pName').value,
        noise_psk: $('pPsk').value,
      }),
    });
    $('pPsk').value = '';
    setMsg('proxyMsg', '已保存代理配置');
    refresh();
  }catch(err){ setMsg('proxyMsg', '错误: ' + err.message, true); }
});

$('meshKeyForm').addEventListener('submit', async e => {
  e.preventDefault();
  try{
    const uniVal = parseAddrClient($('uniAddr').value);
    if(uniVal === null){
      setMsg('meshMsg', '控制端单播地址格式无效（请输入 1～32767 或 0x0001～0x7FFF）', true);
      $('uniAddr').focus();
      return;
    }
    const r = await api('api/mesh/keys', {
      method: 'POST',
      body: JSON.stringify({
        net_key: $('netKey').value,
        app_key: $('appKey').value,
        iv_index: +$('ivIndex').value || 0,
        unicast_address: uniVal,
      }),
    });
    $('netKey').value = '';
    $('appKey').value = '';
    state.dirty.meshKeys = false;
    setMsg('meshMsg', `Mesh 密钥已更新 (NetworkID: ${r.network_id})`);
    refresh();
  }catch(err){ setMsg('meshMsg', '错误: ' + err.message, true); }
});

$('btnRotateAddr').addEventListener('click', async () => {
  try{
    const r = await api('api/mesh/rotate-addr', { method: 'POST', body: '{}' });
    state.dirty.meshKeys = false;
    setMsg('meshMsg', `已切换为独立控制地址 ${r.unicast_address_hex}（SEQ 已重置为 ${r.seq}，可避免与原小米网关 0x0001 发生防重放冲突）`);
    refresh();
  }catch(err){ setMsg('meshMsg', '切换失败: ' + err.message, true); }
});

$('importForm').addEventListener('submit', async e => {
  e.preventDefault();
  try{
    const obj = JSON.parse($('importJson').value);
    const r = await api('api/import', { method: 'POST', body: JSON.stringify(obj) });
    $('importJson').value = '';
    state.dirty.meshKeys = false;
    setMsg('meshMsg', '导入成功: ' + (r.imported || []).join(', '));
    refresh();
  }catch(err){ setMsg('meshMsg', '导入失败: ' + err.message, true); }
});

const keyDialog = $('keyDialog');
const exportIncludeSecrets = $('exportIncludeSecrets');

async function loadExportIntoDialog(includeSecrets){
  const r = await api('api/export', { method: 'POST', body: JSON.stringify({ include_secrets: !!includeSecrets }) });
  $('keyDialogText').value = JSON.stringify(r.bundle, null, 2);
}

$('btnGenKeys').addEventListener('click', async () => {
  const hasKeys = !!(state.status && state.status.mesh && state.status.mesh.keys_ready);
  const warnText = hasKeys
    ? '当前已配置 Mesh 密钥！生成新的本地离线密钥会覆盖现有 NetKey / AppKey，导致已导入的小米设备无法解密/控制。确定继续吗？'
    : '将生成一组全新的纯本地私有 SIG Mesh 密钥（仅适用于标准 0x1827 设备或开源固件；米家已入网设备请改用导入密钥）。确定生成吗？';
  if(!window.confirm(warnText)) return;
  try{
    const r = await api('api/mesh/generate', { method: 'POST', body: '{}' });
    state.dirty.meshKeys = false;
    setMsg('meshMsg', '已生成本地离线密钥 (NetworkID: ' + r.network_id + ')');
    $('keyDialogTitle').textContent = '已生成本地离线 SIG Mesh 密钥（一次性展示）';
    $('keyDialogDesc').textContent =
      '这组密钥仅适用于支持标准 0x1827 PB-GATT 离线配网或开源固件的设备。请妥善保存下方 JSON（可直接导入 HACS 集成或抄录 NetKey/AppKey 到 nRF Mesh）：';
    $('exportSecretRow').hidden = true;
    $('keyDialogText').value = JSON.stringify({
      network_id: r.network_id,
      mesh: {
        net_key: r.net_key,
        app_key: r.app_key,
        iv_index: r.iv_index,
        unicast_address: r.unicast_address,
      },
    }, null, 2);
    setMsg('keyDialogMsg', '');
    keyDialog.showModal();
    refresh();
  }catch(err){ setMsg('meshMsg', '生成失败: ' + err.message, true); }
});

$('btnExportJson').addEventListener('click', async () => {
  try{
    $('keyDialogTitle').textContent = '导出配置包 JSON（备份 / 迁移到 HACS）';
    $('keyDialogDesc').textContent =
      '默认仅导出设备单播地址与拓扑结构（不含明文密钥）；如需完整迁移到 HACS 集成或 nRF Mesh，请勾选下方包含密钥选项。';
    $('exportSecretRow').hidden = false;
    exportIncludeSecrets.checked = false;
    await loadExportIntoDialog(false);
    setMsg('keyDialogMsg', '');
    keyDialog.showModal();
  }catch(err){ setMsg('meshMsg', '导出失败: ' + err.message, true); }
});

exportIncludeSecrets.addEventListener('change', async () => {
  try{
    await loadExportIntoDialog(exportIncludeSecrets.checked);
  }catch(err){ setMsg('keyDialogMsg', '导出失败: ' + err.message, true); }
});

$('btnCopyKeyJson').addEventListener('click', async () => {
  const el = $('keyDialogText');
  const txt = el.value;
  if(navigator.clipboard && window.isSecureContext){
    try{
      await navigator.clipboard.writeText(txt);
      setMsg('keyDialogMsg', '已复制到剪贴板');
      return;
    }catch(_e){}
  }
  el.focus();
  el.select();
  const ok = typeof document.execCommand === 'function' && document.execCommand('copy');
  setMsg('keyDialogMsg', ok ? '已复制到剪贴板' : '浏览器禁止自动复制，请按 Ctrl+C / Cmd+C 手动复制上方文本', !ok);
});

// Mi Home QR login & one-click Mesh key/device extractor
const cloudQrDialog = $('cloudQrDialog');
let qrFlowId = '';
let qrPollTimer = null;
let qrPolling = false;

function stopQrPoll(){
  if(qrPollTimer){ clearInterval(qrPollTimer); qrPollTimer = null; }
  qrPolling = false;
}

async function startCloudQrFlow(){
  stopQrPoll();
  const banner = $('qrStatusBanner');
  const img = $('qrImg');
  const ph = $('qrPlaceholder');
  const lnk = $('qrLink');
  banner.className = 'banner warn';
  banner.textContent = '正在向小米账号服务请求二维码...';
  img.style.display = 'none';
  img.removeAttribute('src');
  ph.hidden = false;
  ph.textContent = '正在加载二维码...';
  lnk.hidden = true;
  qrFlowId = '';
  try{
    const region = $('qrRegion').value || 'cn';
    const r = await api('api/cloud/qr/start', { method: 'POST', body: JSON.stringify({ region }) });
    qrFlowId = r.flow_id || '';
    const src = r.qr_data_uri || r.qr_image_url || '';
    if(src){
      img.src = src;
      img.style.display = 'block';
      ph.hidden = true;
    }else{
      ph.textContent = '请点击下方链接确认登录';
    }
    if(r.login_url){
      lnk.href = r.login_url;
      lnk.hidden = false;
    }
    banner.className = 'banner warn';
    banner.textContent = `请用小米手机「设置→小米账号→扫一扫」/ 手机相机扫码，或直接点下方链接在浏览器登录确认（${region} 区）...`;
    qrPollTimer = setInterval(pollCloudQrOnce, 1500);
  }catch(err){
    banner.className = 'banner err';
    banner.textContent = '获取二维码失败: ' + err.message;
    ph.textContent = '加载失败';
  }
}

async function pollCloudQrOnce(){
  if(document.visibilityState === 'hidden' || !cloudQrDialog.open || !qrFlowId || qrPolling) return;
  qrPolling = true;
  try{
    const r = await api('api/cloud/qr/poll', { method: 'POST', body: JSON.stringify({ flow_id: qrFlowId }) });
    const banner = $('qrStatusBanner');
    if(r.state === 'done'){
      stopQrPoll();
      const s = r.summary || {};
      const warn = s.warning ? `（提示：${s.warning}）` : '';
      const nidNote = (s.has_mesh_keys && s.network_id) ? `（NetworkID: ${s.network_id}）` : '';
      const msg = `提取成功（${s.region || 'cn'} 区）：Mesh 设备 ${s.mesh_devices || 0} 台、MiBeacon ${s.mibeacon_devices || 0} 台${s.has_mesh_keys ? '，已导入 NetKey/AppKey' : ''}${nidNote}${warn}`;
      banner.className = s.warning ? 'banner warn' : 'banner ok';
      banner.textContent = msg;
      setMsg('meshMsg', msg);
      refresh();
      if(!s.warning){ setTimeout(() => { if(cloudQrDialog.open) cloudQrDialog.close(); }, 1500); }
    }else if(r.state === 'expired' || r.state === 'error'){
      stopQrPoll();
      banner.className = 'banner err';
      banner.textContent = r.error || '扫码提取失败，请点击上方按钮重新获取二维码';
    }
  }catch(_err){
    // Ignore transient network errors during poll
  }finally{
    qrPolling = false;
  }
}

$('btnCloudQr').addEventListener('click', () => {
  cloudQrDialog.showModal();
  startCloudQrFlow();
});
$('btnRefreshQr').addEventListener('click', startCloudQrFlow);
$('qrRegion').addEventListener('change', () => {
  if(cloudQrDialog.open) startCloudQrFlow();
});
$('btnCloseCloudQr').addEventListener('click', () => cloudQrDialog.close());
cloudQrDialog.addEventListener('close', () => {
  stopQrPoll();
  qrFlowId = '';
});

// Device form: add / edit / fill next free address
function resetDevForm(){
  $('dEditDid').value = '';
  $('dName').value = '';
  $('dAddr').value = '';
  $('dCat').value = 'switch';
  $('dEle').value = '1';
  $('dMac').value = '';
  $('dModel').value = '';
  $('dProto').value = 'auto';
  $('btnSaveDev').textContent = '添加设备';
  $('btnCancelEdit').hidden = true;
}

$('btnFillNextAddr').addEventListener('click', () => {
  dAddrEl.value = state.nextAddrHex;
  validateAddrField(dAddrEl);
  dAddrEl.focus();
});

$('btnCancelEdit').addEventListener('click', resetDevForm);

$('btnQueryAll').addEventListener('click', async () => {
  try{
    const r = await api('api/mesh/query', { method: 'POST', body: '{}' });
    setMsg('devMsg', r.queried ? `已向 ${r.queried} 台设备发送状态查询` : '当前无可用 GATT Proxy 或无设备可查询', !r.queried);
  }catch(err){ setMsg('devMsg', '查询失败: ' + err.message, true); }
});

$('meshDevForm').addEventListener('submit', async e => {
  e.preventDefault();
  const name = $('dName').value.trim();
  const mac = $('dMac').value.trim();
  const addrRaw = dAddrEl.value.trim();
  if(!name){ setMsg('devMsg', '请填写设备名称', true); $('dName').focus(); return; }
  if(!mac && !addrRaw){
    setMsg('devMsg', '请填写设备 MAC 地址（或展开高级选项填写单播 / 组控地址），也可直接用「按键识别添加」', true);
    $('dMac').focus();
    return;
  }
  if(addrRaw && !validateAddrField(dAddrEl)){
    setMsg('devMsg', dAddrEl.validationMessage || '地址格式错误（单播 0x0001～0x7FFF 或组控 0xC000～0xFEFF）', true);
    $('advAddrDetails').open = true;
    dAddrEl.focus();
    return;
  }
  const payload = {
    name,
    mac,
    model: $('dModel').value.trim(),
    pri_address: addrRaw || 0,
    category: $('dCat').value,
    ele_num: +$('dEle').value || 1,
    proto: $('dProto').value || 'auto',
  };
  const editDid = $('dEditDid').value.trim();
  if(editDid) payload.did = editDid;
  try{
    const r = await api('api/mesh/devices', { method: 'POST', body: JSON.stringify(payload) });
    resetDevForm();
    const pendingMsg = r.device && !r.device.pri_address ? '（按一下实体开关或点「按键绑定」即可自动完成地址绑定）' : '';
    setMsg('devMsg', (editDid ? '设备已更新' : '已保存设备') + pendingMsg);
    refresh();
  }catch(err){ setMsg('devMsg', '错误: ' + err.message, true); }
});

$('mbForm').addEventListener('submit', async e => {
  e.preventDefault();
  try{
    await api('api/mibeacon/devices', {
      method: 'POST',
      body: JSON.stringify({
        mac: $('mbMac').value,
        name: $('mbName').value,
        beaconkey: $('mbKey').value,
      }),
    });
    $('mbKey').value = '';
    setMsg('mbMsg', '已保存传感器');
    refresh();
  }catch(err){ setMsg('mbMsg', '错误: ' + err.message, true); }
});

$('mqttForm').addEventListener('submit', async e => {
  e.preventDefault();
  try{
    await api('api/mqtt', {
      method: 'POST',
      body: JSON.stringify({
        enabled: $('mEn').checked,
        tls: $('mTls').checked,
        host: $('mHost').value,
        port: +$('mPort').value || 1883,
        username: $('mUser').value,
        password: $('mPass').value,
      }),
    });
    $('mPass').value = '';
    state.dirty.mqtt = false;
    setMsg('mqttMsg', 'MQTT 配置已更新');
    refresh();
  }catch(err){ setMsg('mqttMsg', '错误: ' + err.message, true); }
});

// Interactive Switch-Press Learn Mode Dialog
const learnDialog = $('learnDialog');
let learnHadHit = false;
let learnProto = 'auto';

function renderLearnState(learn){
  if(!learnDialog.open || !learn) return;
  const banner = $('learnStatusBanner');
  const hits = learn.hits || [];
  const sug = learn.suggested;
  if(hits.length){
    setHtmlIfChanged('learnHitsLog', hits.slice().reverse().map(h =>
      `<div><span class="muted">${esc(h.ts)}</span> ${h.mac ? `<span class="mono">${esc(h.mac)}</span> · ` : ''}内部 ${esc(h.src_hex)} · ${esc(h.summary)} (${esc(h.bearer)})</div>`
    ).join(''));
  }else{
    setTextIfChanged(
      'learnHitsLog',
      learn.active
        ? `正在监听... 剩余 ${Math.ceil(learn.remaining_s)} 秒（请按一下开关或在米家点一下该设备）`
        : '尚未收到按键信号，可关闭后重新开启或检查上方密钥是否匹配。'
    );
  }
  let bannerCls = 'banner warn';
  let bannerTxt = '识别窗口已结束。如未收到信号，请确认上方 GATT Proxy 已连接且 NetKey 匹配。';
  if(sug){
    learnProto = sug.proto || 'auto';
    bannerCls = 'banner ok';
    bannerTxt = `已识别到设备！${sug.mac ? `MAC: ${sug.mac} · ` : ''}检测到 ${sug.ele_num} 路 (${(sug.channels_seen||[]).join(', ')})${learnProto !== 'auto' ? ` · 协议 ${learnProto.toUpperCase()}` : ''}。如果是多键开关，可继续按其他按键自动累加路数，确认后起名保存即可。`;
    $('learnAddr').value = String(sug.pri_address);
    if(sug.mac && document.activeElement !== $('learnMac') && !$('learnMac').value){
      $('learnMac').value = sug.mac;
    }
    if(document.activeElement !== $('learnEle')){
      const curEle = Number($('learnEle').value) || 1;
      $('learnEle').value = String(Math.max(curEle, Number(sug.ele_num) || 1));
    }
    if(document.activeElement !== $('learnCat') && !$('learnTargetDid').value){
      $('learnCat').value = sug.category || 'switch';
    }
    $('btnSaveLearn').disabled = false;
    if(!learnHadHit){
      learnHadHit = true;
      if(!$('learnName').value){
        $('learnName').focus();
      }
    }
  }else if(learn.active){
    bannerTxt = `监听中（剩余 ${Math.ceil(learn.remaining_s)} 秒）：请走过去按一下你要添加的领普开关（双键/三键把各键各按一遍可自动识别路数）...`;
  }
  if(banner.className !== bannerCls) banner.className = bannerCls;
  if(banner.textContent !== bannerTxt) banner.textContent = bannerTxt;
}

async function openLearnDialog(targetDid='', targetName=''){
  learnHadHit = false;
  const existing = targetDid ? state.devicesByDid[targetDid] : null;
  learnProto = (existing && existing.proto) ? existing.proto : 'auto';
  $('learnTargetDid').value = targetDid || '';
  $('learnAddr').value = '';
  $('learnName').value = (existing && existing.name) || targetName || '';
  $('learnMac').value = (existing && existing.mac) || '';
  $('learnCat').value = (existing && existing.category) || 'switch';
  $('learnEle').value = String((existing && existing.ele_num) || 1);
  $('btnSaveLearn').disabled = true;
  setMsg('learnMsg', '');
  try{
    const r = await api('api/mesh/learn/start', { method: 'POST', body: JSON.stringify({ duration_s: 45, target_did: targetDid }) });
    learnDialog.showModal();
    renderLearnState(r.learn);
    scheduleNextPoll();
  }catch(err){
    setMsg('devMsg', '开启按键识别失败: ' + err.message, true);
  }
}

$('btnStartLearn').addEventListener('click', () => openLearnDialog());
$('btnCloseLearn').addEventListener('click', () => learnDialog.close());
learnDialog.addEventListener('close', () => {
  scheduleNextPoll();
  api('api/mesh/learn/stop', { method: 'POST', body: '{}' }).catch(() => {});
});

$('learnSaveForm').addEventListener('submit', async e => {
  e.preventDefault();
  const name = $('learnName').value.trim();
  const pri = $('learnAddr').value.trim();
  const tdid = $('learnTargetDid').value.trim();
  if(!name){ setMsg('learnMsg', '请先给设备起个名字', true); $('learnName').focus(); return; }
  if(!pri){ setMsg('learnMsg', '尚未收到设备按键信号', true); return; }
  const payload = {
    name,
    mac: $('learnMac').value.trim(),
    pri_address: Number(pri),
    category: $('learnCat').value,
    ele_num: +$('learnEle').value || 1,
    proto: learnProto || 'auto',
  };
  if(tdid) payload.did = tdid;
  try{
    await api('api/mesh/devices', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
    setMsg('devMsg', `已保存设备「${name}」`);
    learnDialog.close();
    refresh();
  }catch(err){ setMsg('learnMsg', '保存失败: ' + err.message, true); }
});

// PB-GATT Provisioning Dialog
const provDialog = $('provDialog');
const btnCloseProv = $('btnCloseProv');
btnCloseProv.addEventListener('click', () => { if(!state.provRunning) provDialog.close(); });
provDialog.addEventListener('cancel', e => { if(state.provRunning) e.preventDefault(); });

$('provForm').addEventListener('submit', async e => {
  e.preventDefault();
  if(state.provRunning) return;
  const btn = $('btnRunProv');
  const stepsEl = $('provSteps');
  state.provRunning = true;
  btn.disabled = true;
  btnCloseProv.disabled = true;
  provDialog.setAttribute('closedby', 'none');
  stepsEl.hidden = false;
  stepsEl.textContent = '正在通过 ESPHome 蓝牙代理连接 0x1827 并执行 ECDH 离线配网（最多约 25 秒）...';
  setMsg('provMsg', '配网中，请保持设备处于可配网状态...');
  try{
    const r = await api('api/mesh/provision', {
      method: 'POST',
      body: JSON.stringify({
        mac: $('provMac').value,
        name: $('provName').value,
        pri_address: $('provAddr').value,
        category: $('provCat').value,
        proxy_key: $('provProxy').value,
        auto_configure: true,
      }),
    });
    stepsEl.textContent = (r.steps || []).join('\n');
    setMsg('provMsg', r.configured
      ? `离线配网并自动绑定成功！单播地址 ${fmtHexAddr(r.device.pri_address)}`
      : '设备已入网保存；自动下发 AppKey 暂未确认，稍后可在设备表点「下发AppKey」重试');
    refresh();
  }catch(err){
    setMsg('provMsg', '配网失败: ' + err.message, true);
    stepsEl.textContent = '失败原因: ' + err.message;
  }finally{
    state.provRunning = false;
    btn.disabled = false;
    btnCloseProv.disabled = false;
    provDialog.setAttribute('closedby', 'any');
  }
});

// Delegated table actions (no inline onclick)
document.addEventListener('click', async e => {
  const btn = e.target.closest('button[data-act]');
  if(!btn) return;
  const act = btn.dataset.act;
  try{
    if(act === 'del-proxy'){
      if(!window.confirm(`确定删除代理 ${btn.dataset.host}:${btn.dataset.port} 吗？`)) return;
      await api('api/proxies', { method: 'DELETE', body: JSON.stringify({ host: btn.dataset.host, port: +btn.dataset.port }) });
      refresh();
    }else if(act === 'ctrl'){
      const valRaw = btn.dataset.val;
      const value = valRaw === 'true' ? true : (valRaw === 'false' ? false : Number(valRaw));
      const r = await api('api/mesh/control', {
        method: 'POST',
        body: JSON.stringify({ did: btn.dataset.did, siid: +btn.dataset.siid, piid: +btn.dataset.piid, value }),
      });
      setMsg(
        'devMsg',
        r.sent
          ? `已下发 ${btn.dataset.did} (${btn.dataset.siid}:${btn.dataset.piid}=${value}) · 通道 ${r.bearer || 'ok'} · 协议 ${r.proto || 'auto'} · src=${r.src || ''} seq=${r.seq || ''}`
          : `下发失败: ${r.detail || '当前无可用的 GATT Proxy 或 0x2A TX 代理'}`,
        !r.sent
      );
    }else if(act === 'ctrl-num'){
      const inp = document.querySelector(`input[data-num-for="${CSS.escape(btn.dataset.did + '_' + btn.dataset.siid + '_' + btn.dataset.piid)}"]`);
      if(!inp) return;
      const value = Number(inp.value);
      const r = await api('api/mesh/control', {
        method: 'POST',
        body: JSON.stringify({ did: btn.dataset.did, siid: +btn.dataset.siid, piid: +btn.dataset.piid, value }),
      });
      setMsg('devMsg', r.sent ? `已设置 ${btn.dataset.did} (${btn.dataset.siid}:${btn.dataset.piid}=${value})` : `下发失败: ${r.detail || ''}`, !r.sent);
    }else if(act === 'ctrl-step'){
      const inp = document.querySelector(`input[data-num-for="${CSS.escape(btn.dataset.target || '')}"]`);
      if(!inp) return;
      const delta = Number(btn.dataset.delta || 0);
      const lo = inp.min !== '' ? Number(inp.min) : -Infinity;
      const hi = inp.max !== '' ? Number(inp.max) : Infinity;
      const step = Number(inp.step) > 0 ? Number(inp.step) : 1;
      const cur = Number.isFinite(Number(inp.value)) ? Number(inp.value) : (Number.isFinite(lo) ? lo : 24);
      const next = Math.max(lo, Math.min(hi, Math.round((cur + delta) / step) * step));
      const clean = Number.isInteger(step) ? Math.round(next) : Number(next.toFixed(1));
      inp.value = String(clean);
      const r = await api('api/mesh/control', {
        method: 'POST',
        body: JSON.stringify({ did: btn.dataset.did, siid: +btn.dataset.siid, piid: +btn.dataset.piid, value: clean }),
      });
      setMsg('devMsg', r.sent ? `已设置 ${btn.dataset.did} (${btn.dataset.siid}:${btn.dataset.piid}=${clean})` : `下发失败: ${r.detail || ''}`, !r.sent);
    }else if(act === 'save-disc'){
      const d = state.devicesByDid[btn.dataset.did];
      if(!d) return;
      await api('api/mesh/devices', {
        method: 'POST',
        body: JSON.stringify({ did: d.did, name: d.name, pri_address: d.pri_address, category: d.category, ele_num: d.ele_num, mac: d.mac, proto: d.proto || 'auto' }),
      });
      setMsg('devMsg', `已将自动发现的设备 ${fmtHexAddr(d.pri_address)} 持久化保存`);
      refresh();
    }else if(act === 'fill-mesh-mac'){
      resetDevForm();
      $('dMac').value = btn.dataset.mac || '';
      $('dName').value = 'Mesh ' + (btn.dataset.mac || '').slice(-5);
      $('dName').focus();
      setMsg('devMsg', '已填入 MAC，填写设备名称后直接点「添加设备」即可（无需填单播地址）');
    }else if(act === 'bind-learn'){
      await openLearnDialog(btn.dataset.did || '', btn.dataset.name || '');
    }else if(act === 'edit-dev'){
      const d = state.devicesByDid[btn.dataset.did];
      if(!d) return;
      $('dEditDid').value = d.did;
      $('dName').value = d.name || '';
      $('dAddr').value = d.pri_address ? fmtHexAddr(d.pri_address) : '';
      if(isGroupAddr(d.pri_address)) $('advAddrDetails').open = true;
      $('dCat').value = d.category || 'switch';
      $('dEle').value = String(d.ele_num || 1);
      $('dMac').value = d.mac || '';
      $('dModel').value = d.model || '';
      $('dProto').value = d.proto || 'auto';
      $('btnSaveDev').textContent = '更新设备';
      $('btnCancelEdit').hidden = false;
      $('dName').focus();
    }else if(act === 'query-dev'){
      const r = await api('api/mesh/query', { method: 'POST', body: JSON.stringify({ did: btn.dataset.did }) });
      setMsg('devMsg', r.queried ? `已查询 ${btn.dataset.did} 状态` : '查询失败: 无可用 GATT Proxy', !r.queried);
    }else if(act === 'cfg-dev'){
      setMsg('devMsg', `正在为 ${btn.dataset.did} 下发 AppKey 并绑定模型...`);
      const r = await api('api/mesh/configure', { method: 'POST', body: JSON.stringify({ did: btn.dataset.did }) });
      setMsg('devMsg', r.configured ? `下发成功（已绑定 ${(r.models_bound||[]).length} 个模型）` : `未完成: ${(r.steps||[]).join(' / ')}`, !r.configured);
      refresh();
    }else if(act === 'del-dev'){
      const d = state.devicesByDid[btn.dataset.did];
      if(!window.confirm(`确定删除 Mesh 设备「${(d && d.name) || btn.dataset.did}」吗？`)) return;
      await api('api/mesh/devices', { method: 'DELETE', body: JSON.stringify({ did: btn.dataset.did }) });
      if($('dEditDid').value === btn.dataset.did) resetDevForm();
      refresh();
    }else if(act === 'fill-mb'){
      $('mbMac').value = btn.dataset.mac || '';
      $('mbName').value = btn.dataset.name || '';
      $('mbKey').focus();
    }else if(act === 'del-mb'){
      if(!window.confirm(`确定删除 MiBeacon 传感器 ${btn.dataset.mac} 吗？`)) return;
      await api('api/mibeacon/devices', { method: 'DELETE', body: JSON.stringify({ mac: btn.dataset.mac }) });
      refresh();
    }else if(act === 'open-prov'){
      $('provMac').value = btn.dataset.mac || '';
      $('provProxy').value = btn.dataset.proxy || '';
      $('provAddr').value = state.nextAddrHex;
      $('provName').value = btn.dataset.name || `SIG Mesh ${state.nextAddrHex}`;
      $('provSteps').hidden = true;
      $('provSteps').textContent = '';
      setMsg('provMsg', '');
      provDialog.showModal();
    }
  }catch(err){
    setMsg('devMsg', '操作失败: ' + err.message, true);
  }
});

document.addEventListener('change', async e => {
  const colInp = e.target.closest('input[data-act="ctrl-color"]');
  if(colInp){
    try{
      const hex = String(colInp.value || '#ffffff').trim();
      const rgbVal = parseInt(hex.slice(1), 16) & 0xffffff;
      const r = await api('api/mesh/control', {
        method: 'POST',
        body: JSON.stringify({ did: colInp.dataset.did, siid: +colInp.dataset.siid, piid: +colInp.dataset.piid, value: rgbVal }),
      });
      setMsg('devMsg', r.sent ? `已设置 ${colInp.dataset.did} RGB ${hex}` : `下发失败: ${r.detail || ''}`, !r.sent);
    }catch(err){
      setMsg('devMsg', '操作失败: ' + err.message, true);
    }
    return;
  }
  const sel = e.target.closest('select[data-act="ctrl-select"]');
  if(!sel) return;
  try{
    const value = Number(sel.value);
    const r = await api('api/mesh/control', {
      method: 'POST',
      body: JSON.stringify({ did: sel.dataset.did, siid: +sel.dataset.siid, piid: +sel.dataset.piid, value }),
    });
    setMsg('devMsg', r.sent ? `已设置 ${sel.dataset.did} (${sel.dataset.siid}:${sel.dataset.piid}=${value})` : `下发失败: ${r.detail || ''}`, !r.sent);
  }catch(err){
    setMsg('devMsg', '操作失败: ' + err.message, true);
  }
});

document.addEventListener('visibilitychange', () => {
  if(document.visibilityState === 'hidden') clearPollTimer();
  else{
    refresh();
    if(cloudQrDialog.open && qrFlowId) pollCloudQrOnce();
  }
});
refresh();
</script>
</body>
</html>
""".replace("__EXM_VERSION__", __version__)

_INDEX_CACHE_LOCK = threading.Lock()
_INDEX_HTML_GZIP: bytes | None = None
_INDEX_HTML_ETAG: str = ""
_STATUS_GZIP_LOCK = threading.Lock()
_STATUS_GZIP_CACHE: tuple[str, bytes] | None = None


def _get_index_gzip_and_etag() -> tuple[bytes, str]:
    global _INDEX_HTML_GZIP, _INDEX_HTML_ETAG
    gz = _INDEX_HTML_GZIP
    if gz is not None:
        return gz, _INDEX_HTML_ETAG
    with _INDEX_CACHE_LOCK:
        if _INDEX_HTML_GZIP is None:
            raw = _INDEX_HTML.encode("utf-8")
            _INDEX_HTML_GZIP = gzip.compress(raw, compresslevel=9)
            _INDEX_HTML_ETAG = f'W/"idx-{__version__}-{hashlib.blake2b(raw, digest_size=6).hexdigest()}"'
        return _INDEX_HTML_GZIP, _INDEX_HTML_ETAG


def _etag_matches(header_val: str, etag: str) -> bool:
    if not header_val or not etag:
        return False
    norm = etag.removeprefix("W/").strip()
    for part in header_val.split(","):
        tok = part.strip()
        if tok == "*" or tok == etag or tok.removeprefix("W/").strip() == norm:
            return True
    return False


def _accepts_gzip(accept_encoding: str) -> bool:
    for part in accept_encoding.lower().split(","):
        tokens = [t.strip() for t in part.split(";")]
        if not tokens or tokens[0] != "gzip":
            continue
        for param in tokens[1:]:
            if param.startswith("q="):
                try:
                    return float(param[2:].strip()) > 0.0
                except ValueError:
                    return False
        return True
    return False


def _run_coro_sync(loop: asyncio.AbstractEventLoop, coro: Any, timeout: float = 10.0) -> Any:
    fut = asyncio.run_coroutine_threadsafe(coro, loop)
    return fut.result(timeout=timeout)


def _call_in_loop(loop: asyncio.AbstractEventLoop, fn: Callable[[], Any], timeout: float = 10.0) -> Any:
    """Execute a synchronous callable on the asyncio event loop thread for lock-free thread safety."""
    if not loop.is_running():
        return fn()
    fut: concurrent.futures.Future[Any] = concurrent.futures.Future()

    def _runner() -> None:
        if fut.cancelled():
            return
        try:
            fut.set_result(fn())
        except BaseException as exc:
            fut.set_exception(exc)

    loop.call_soon_threadsafe(_runner)
    return fut.result(timeout=timeout)


def _normalize_req_path(raw_path: str) -> str:
    path = raw_path.split("?", 1)[0]
    while "//" in path:
        path = path.replace("//", "/")
    if path.startswith("/api/hassio_ingress/"):
        parts = path.split("/", 4)
        path = "/" + parts[4] if len(parts) > 4 else "/"
    elif "/api/" in path:
        # Handle reverse-proxy prefixes that do not strip the mount path
        path = path[path.rfind("/api/") :]
    return path or "/"


def _origin_matches_host(origin: str, host_header: str) -> bool:
    if not origin or not host_header:
        return True
    parsed = urlparse(origin)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    orig_host = parsed.netloc.lower()
    req_host = host_header.split(",", 1)[0].strip().lower()
    if orig_host == req_host:
        return True
    # Also tolerate default port elision (e.g. :80 / :443)
    return (parsed.scheme == "http" and f"{orig_host}:80" == req_host) or (
        parsed.scheme == "https" and f"{orig_host}:443" == req_host
    )


def create_web_server(app: BridgeApp, loop: asyncio.AbstractEventLoop, host: str, port: int) -> ThreadingHTTPServer:
    """Create a `ThreadingHTTPServer` wired to `BridgeApp`."""

    class Handler(BaseHTTPRequestHandler):
        timeout = 15.0

        def log_message(self, fmt: str, *args: object) -> None:
            _LOGGER.debug("web: " + fmt, *args)

        def _send_bytes(
            self,
            code: int,
            content_type: str,
            raw: bytes,
            *,
            gzip_bytes: bytes | None = None,
            compress_threshold: int = 1024,
            etag: str = "",
            cache_control: str = "no-store",
        ) -> None:
            body = raw
            encoded_gzip = False
            if _accepts_gzip(str(self.headers.get("Accept-Encoding") or "")):
                if gzip_bytes is not None:
                    body = gzip_bytes
                    encoded_gzip = True
                elif len(raw) >= compress_threshold:
                    compressed = gzip.compress(raw, compresslevel=5)
                    if len(compressed) < len(raw):
                        body = compressed
                        encoded_gzip = True
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Vary", "Accept-Encoding")
            if encoded_gzip:
                self.send_header("Content-Encoding", "gzip")
            if etag:
                self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache_control)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def _send_not_modified(self, etag: str) -> None:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Vary", "Accept-Encoding")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()

        def _send_json(self, code: int, obj: dict, *, etag: str = "", cache_control: str = "no-store") -> None:
            raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self._send_bytes(
                code,
                "application/json; charset=utf-8",
                raw,
                etag=etag,
                cache_control=cache_control,
            )

        def _send_index_html(self) -> None:
            gz, etag = _get_index_gzip_and_etag()
            if _etag_matches(str(self.headers.get("If-None-Match") or ""), etag):
                self._send_not_modified(etag)
                return
            if _accepts_gzip(str(self.headers.get("Accept-Encoding") or "")):
                self._send_bytes(
                    200,
                    "text/html; charset=utf-8",
                    b"",
                    gzip_bytes=gz,
                    etag=etag,
                    cache_control="no-cache",
                )
            else:
                self._send_bytes(
                    200,
                    "text/html; charset=utf-8",
                    _INDEX_HTML.encode("utf-8"),
                    etag=etag,
                    cache_control="no-cache",
                )

        def _check_mutation_security(self) -> bool:
            """Guard state-changing POST/DELETE endpoints against browser CSRF attacks."""
            ctype = str(self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                self._send_json(415, {"error": "Content-Type must be application/json"})
                return False
            sec_site = str(self.headers.get("Sec-Fetch-Site") or "").strip().lower()
            if sec_site and sec_site not in ("same-origin", "same-site", "none"):
                self._send_json(403, {"error": "cross-site request blocked"})
                return False
            origin = str(self.headers.get("Origin") or "").strip()
            if origin:
                allowed_hosts = [
                    str(self.headers.get("Host") or "").strip(),
                    str(self.headers.get("X-Forwarded-Host") or "").strip(),
                ]
                if not any(h and _origin_matches_host(origin, h) for h in allowed_hosts):
                    self._send_json(403, {"error": "cross-origin request blocked"})
                    return False
            return True

        def _read_chunked_body(self) -> bytes:
            out = bytearray()
            while True:
                line = self.rfile.readline(128)
                if not line:
                    raise ValueError("unexpected EOF in chunked body")
                size_str = line.split(b";", 1)[0].strip()
                try:
                    chunk_len = int(size_str, 16)
                except ValueError as exc:
                    raise ValueError("invalid chunked transfer size") from exc
                if chunk_len < 0 or len(out) + chunk_len > _MAX_BODY_BYTES:
                    raise ValueError("request body too large")
                if chunk_len == 0:
                    # Consume trailing CRLF / trailer headers up to empty line
                    while True:
                        trailer = self.rfile.readline(1024)
                        if not trailer or trailer in (b"\r\n", b"\n"):
                            break
                    break
                chunk = self.rfile.read(chunk_len)
                if len(chunk) != chunk_len:
                    raise ValueError("truncated chunked body")
                out.extend(chunk)
                crlf = self.rfile.readline(4)
                if crlf not in (b"\r\n", b"\n"):
                    raise ValueError("malformed chunked terminator")
            return bytes(out)

        def _read_json(self) -> dict:
            te = str(self.headers.get("Transfer-Encoding") or "").lower()
            if "chunked" in te:
                raw = self._read_chunked_body() or b"{}"
            else:
                clen_raw = self.headers.get("Content-Length")
                if clen_raw is None or not clen_raw.strip():
                    raw = b"{}"
                else:
                    clen = int(clen_raw)
                    if clen < 0 or clen > _MAX_BODY_BYTES:
                        raise ValueError("request body too large")
                    raw = self.rfile.read(clen) if clen else b"{}"
            obj = json.loads(raw.decode("utf-8"))
            if not isinstance(obj, dict):
                raise ValueError("expected JSON object")
            return obj

        def do_GET(self) -> None:
            path = _normalize_req_path(self.path)
            try:
                if path in ("/", "/index.html"):
                    self._send_index_html()
                    return
                if path == "/api/status":
                    inm = str(self.headers.get("If-None-Match") or "")
                    etag, raw = _call_in_loop(loop, lambda: app.status_payload(inm))
                    if raw is None:
                        self._send_not_modified(etag)
                    else:
                        gz_status: bytes | None = None
                        if _accepts_gzip(str(self.headers.get("Accept-Encoding") or "")) and len(raw) >= 1024:
                            global _STATUS_GZIP_CACHE
                            with _STATUS_GZIP_LOCK:
                                cached_st = _STATUS_GZIP_CACHE
                                if cached_st is not None and cached_st[0] == etag:
                                    gz_status = cached_st[1]
                            if gz_status is None:
                                comp = gzip.compress(raw, compresslevel=5)
                                if len(comp) < len(raw):
                                    gz_status = comp
                                    with _STATUS_GZIP_LOCK:
                                        _STATUS_GZIP_CACHE = (etag, comp)
                        self._send_bytes(
                            200,
                            "application/json; charset=utf-8",
                            raw,
                            gzip_bytes=gz_status,
                            etag=etag,
                            cache_control="no-cache",
                        )
                    return
                if path == "/api/discover/esphome":
                    devices = app.discover_esphome(timeout=1.8)
                    self._send_json(200, {"devices": devices})
                    return
                self._send_json(404, {"error": "not found"})
            except Exception as exc:
                _LOGGER.debug("GET %s error: %s", path, exc)
                self._send_json(500, {"error": str(exc)})

        def do_POST(self) -> None:
            if not self._check_mutation_security():
                return
            path = _normalize_req_path(self.path)
            try:
                body = self._read_json()
                if path == "/api/proxies":
                    def _upsert_proxy() -> dict:
                        return app.store.upsert_proxy(
                            str(body.get("host") or ""),
                            int(body.get("port") or 6053),
                            noise_psk=str(body.get("noise_psk") or ""),
                            name=str(body.get("name") or ""),
                            enabled=bool(body.get("enabled", True)),
                        )

                    entry = _call_in_loop(loop, _upsert_proxy)
                    _run_coro_sync(loop, app.reload_proxies())
                    self._send_json(200, {"ok": True, "host": entry["host"], "port": entry["port"]})
                    return
                if path == "/api/local_ble":
                    raw_en = body.get("enabled", True)
                    if isinstance(raw_en, str):
                        s_en = raw_en.strip().lower()
                        enabled = s_en in ("1", "true", "yes", "on")
                    else:
                        enabled = bool(raw_en)
                    adapter = str(body.get("adapter") or "").strip()
                    lb_state = _run_coro_sync(
                        loop,
                        app.apply_local_ble_config(enabled=enabled, adapter=adapter, persist=True),
                        timeout=12.0,
                    )
                    self._send_json(200, {"ok": True, "local_ble": lb_state})
                    return
                if path == "/api/cloud/qr/start":
                    region = str(body.get("region") or "cn").strip().lower()
                    res = _run_coro_sync(loop, app.start_cloud_qr(region), timeout=20.0)
                    self._send_json(200, {"ok": True, **res})
                    return
                if path == "/api/cloud/qr/poll":
                    fid = str(body.get("flow_id") or "").strip()
                    res = _run_coro_sync(loop, app.poll_cloud_qr(fid, poll_timeout=2.5), timeout=30.0)
                    self._send_json(200, {"ok": True, **res})
                    return
                if path == "/api/mesh/keys":
                    def _update_keys() -> dict:
                        cur = dict(app.store.config["mesh"])
                        nk = str(body.get("net_key") or "").strip() or str(cur.get("net_key") or "")
                        ak = str(body.get("app_key") or "").strip() or str(cur.get("app_key") or "")
                        if not nk or not ak:
                            raise ValueError("net_key 和 app_key 均不能为空")
                        iv = int(body.get("iv_index", cur.get("iv_index", 0)))
                        uni_raw = body.get("unicast_address", cur.get("unicast_address", 1))
                        uni = parse_address(uni_raw)
                        app.store.import_bundle({"net_key": nk, "app_key": ak, "iv_index": iv, "unicast_address": uni})
                        ok = app.reload_mesh_config(force_mqtt=True)
                        if not ok:
                            raise ValueError(app.mesh.last_error or "invalid mesh keys")
                        return {"ok": True, "network_id": app.mesh.network_id.hex()}

                    self._send_json(200, _call_in_loop(loop, _update_keys))
                    return
                if path == "/api/mesh/rotate-addr":
                    def _rotate() -> dict:
                        new_addr = app.store.rotate_controller_address(
                            body.get("unicast_address"),
                            extra_used=set(app.mesh.addr_to_dev.keys()),
                        )
                        app.reload_mesh_config()
                        return {
                            "ok": True,
                            "unicast_address": new_addr,
                            "unicast_address_hex": f"0x{new_addr:04X}",
                            "seq": app.mesh.seq,
                        }

                    self._send_json(200, _call_in_loop(loop, _rotate))
                    return
                if path == "/api/mesh/generate":
                    def _gen() -> dict:
                        keys = app.store.generate_offline_mesh()
                        app.reload_mesh_config(force_mqtt=True)
                        return {
                            "ok": True,
                            "network_id": app.mesh.network_id.hex(),
                            "net_key": keys["net_key"],
                            "app_key": keys["app_key"],
                            "iv_index": keys["iv_index"],
                            "unicast_address": keys["unicast_address"],
                        }

                    self._send_json(200, _call_in_loop(loop, _gen))
                    return
                if path == "/api/export":
                    inc = bool(body.get("include_secrets", False))
                    bundle = _call_in_loop(loop, lambda: app.store.export_bundle(include_secrets=inc))
                    self._send_json(200, {"ok": True, "bundle": bundle})
                    return
                if path == "/api/import":
                    def _do_import() -> list[str]:
                        parsed = app.store.import_bundle(body)
                        app.reload_mesh_config(force_mqtt=True)
                        return list(parsed.keys())

                    imported = _call_in_loop(loop, _do_import)
                    self._send_json(200, {"ok": True, "imported": imported})
                    return
                if path == "/api/mesh/devices":
                    def _upsert_dev() -> dict:
                        rec = app.store.upsert_mesh_device(body)
                        app.reload_mesh_config(force_mqtt=True)
                        safe_rec = {k: v for k, v in rec.items() if k != "dev_key"}
                        safe_rec["has_dev_key"] = bool(rec.get("dev_key"))
                        safe_rec["is_group"] = is_group_address(int(rec.get("pri_address") or 0))
                        return safe_rec

                    self._send_json(200, {"ok": True, "device": _call_in_loop(loop, _upsert_dev)})
                    return
                if path == "/api/mesh/control":
                    did = str(body.get("did") or "").strip()
                    siid = int(body.get("siid", 2))
                    piid = int(body.get("piid", 1))
                    val = body.get("value")
                    res = _run_coro_sync(loop, app.send_mesh_property_detailed(did, siid, piid, val))
                    self._send_json(200, {"ok": True, **res})
                    return
                if path == "/api/mesh/group":
                    raw_gaddr = body.get("group_address")
                    if raw_gaddr is None:
                        raw_gaddr = body.get("group_addr")
                    if raw_gaddr is None:
                        raw_gaddr = body.get("address")
                    if raw_gaddr is None or (isinstance(raw_gaddr, str) and not raw_gaddr.strip()):
                        raise ValueError("group_address is required (0xC000..0xFEFF)")
                    group_addr = parse_address(raw_gaddr)
                    siid = int(body.get("siid", 2))
                    piid = int(body.get("piid", 1))
                    val = body.get("value", True)
                    raw_props = body.get("props")
                    props: list[tuple[int, int, object]] | None = None
                    if isinstance(raw_props, list):
                        props = [
                            (int(item[0]), int(item[1]), item[2])
                            for item in raw_props
                            if isinstance(item, (list, tuple)) and len(item) >= 3
                        ]
                    onoff_raw = body.get("onoff") if "onoff" in body else body.get("on")
                    onoff: bool | None = None
                    if onoff_raw is not None:
                        if isinstance(onoff_raw, bool):
                            onoff = onoff_raw
                        elif isinstance(onoff_raw, str):
                            s_on = onoff_raw.strip().lower()
                            if s_on in ("true", "1", "on", "yes"):
                                onoff = True
                            elif s_on in ("false", "0", "off", "no"):
                                onoff = False
                            else:
                                raise ValueError(f"invalid boolean value for on/onoff: {onoff_raw!r}")
                        else:
                            onoff = bool(onoff_raw)
                    bri_pct = int(body["brightness_pct"]) if body.get("brightness_pct") is not None else None
                    ct_k = int(body["color_temp_k"]) if body.get("color_temp_k") is not None else None
                    raw_rgb = body.get("rgb_color")
                    rgb_color: tuple[int, int, int] | None = None
                    if raw_rgb is not None:
                        if isinstance(raw_rgb, str):
                            hex_s = raw_rgb.strip().lstrip("#")
                            if len(hex_s) != 6:
                                raise ValueError("rgb_color hex string must be #RRGGBB")
                            rgb_color = (int(hex_s[0:2], 16), int(hex_s[2:4], 16), int(hex_s[4:6], 16))
                        elif isinstance(raw_rgb, (list, tuple)) and len(raw_rgb) == 3:
                            vals = []
                            for ch in raw_rgb:
                                if isinstance(ch, bool):
                                    raise ValueError("rgb_color channels must be integers 0..255")
                                iv = int(ch)
                                if not (0 <= iv <= 255):
                                    raise ValueError("rgb_color channels must be in 0..255")
                                vals.append(iv)
                            rgb_color = (vals[0], vals[1], vals[2])
                        else:
                            raise ValueError("rgb_color must be [r, g, b] or #RRGGBB")
                    res = _run_coro_sync(
                        loop,
                        app.async_send_group_command(
                            group_addr,
                            siid=siid,
                            piid=piid,
                            value=val,
                            props=props,
                            onoff=onoff,
                            brightness_pct=bri_pct,
                            color_temp_k=ct_k,
                            rgb_color=rgb_color,
                        ),
                    )
                    self._send_json(200, {"ok": True, **res})
                    return
                if path == "/api/mesh/learn/start":
                    dur = float(body.get("duration_s", 45.0))
                    tdid = str(body.get("target_did") or "")
                    learn = _call_in_loop(loop, lambda: app.start_learn_mode(duration_s=dur, target_did=tdid))
                    self._send_json(200, {"ok": True, "learn": learn})
                    return
                if path == "/api/mesh/learn/stop":
                    learn = _call_in_loop(loop, app.stop_learn_mode)
                    self._send_json(200, {"ok": True, "learn": learn})
                    return
                if path == "/api/mesh/spec/sync":
                    cnt = _run_coro_sync(loop, app.sync_missing_specs(), timeout=30.0)
                    self._send_json(200, {"ok": True, "resolved": int(cnt)})
                    return
                if path == "/api/mesh/query":
                    did = str(body.get("did") or "").strip()
                    if did:
                        ok = _run_coro_sync(loop, app.query_device_state(did))
                        self._send_json(200, {"ok": True, "queried": 1 if ok else 0})
                    else:
                        cnt = _run_coro_sync(loop, app.query_all_devices(), timeout=20.0)
                        self._send_json(200, {"ok": True, "queried": int(cnt)})
                    return
                if path == "/api/mesh/provision":
                    res = _run_coro_sync(
                        loop,
                        app.provision_sig_device(
                            str(body.get("mac") or ""),
                            name=str(body.get("name") or ""),
                            pri_address=body.get("pri_address"),
                            category=str(body.get("category") or "switch"),
                            proxy_key=str(body.get("proxy_key") or ""),
                            auto_configure=bool(body.get("auto_configure", True)),
                        ),
                        timeout=45.0,
                    )
                    self._send_json(200, res)
                    return
                if path == "/api/mesh/configure":
                    did = str(body.get("did") or "").strip()
                    res = _run_coro_sync(loop, app.configure_device_models(did), timeout=30.0)
                    self._send_json(200, res)
                    return
                if path == "/api/mibeacon/devices":
                    def _upsert_mb() -> dict:
                        res = app.store.upsert_mibeacon_device(
                            str(body.get("mac") or ""),
                            name=str(body.get("name") or ""),
                            beaconkey=str(body.get("beaconkey") or ""),
                            model=str(body.get("model") or ""),
                        )
                        app.bump_rev()
                        return res

                    rec = _call_in_loop(loop, _upsert_mb)
                    self._send_json(200, {"ok": True, "mac": rec["mac"]})
                    return
                if path == "/api/mqtt":
                    def _update_mqtt() -> None:
                        new_mq = dict(app.store.config["mqtt"])
                        new_mq["enabled"] = bool(body.get("enabled", new_mq.get("enabled", False)))
                        if "host" in body:
                            new_mq["host"] = str(body["host"] or "").strip()
                        if "port" in body:
                            port_val = int(body["port"] or 1883)
                            if not (1 <= port_val <= 65535):
                                raise ValueError("MQTT 端口必须在 1..65535 之间")
                            new_mq["port"] = port_val
                        if "tls" in body:
                            new_mq["tls"] = bool(body["tls"])
                        if "username" in body:
                            new_mq["username"] = str(body["username"] or "").strip()
                        if str(body.get("password") or ""):
                            new_mq["password"] = str(body["password"])
                        if "discovery_prefix" in body and str(body["discovery_prefix"]).strip():
                            new_mq["discovery_prefix"] = str(body["discovery_prefix"]).strip()
                        if "topic_prefix" in body and str(body["topic_prefix"]).strip():
                            new_mq["topic_prefix"] = str(body["topic_prefix"]).strip()
                        if new_mq["enabled"] and not new_mq.get("host"):
                            raise ValueError("启用 MQTT 时必须填写 Broker 地址")
                        app.store.config["mqtt"] = new_mq
                        app.store.save()
                        app.mqtt.update_config(new_mq)
                        for dev in list(app.mesh.devices_by_did.values()):
                            if dev.saved:
                                app.mqtt.register_mesh_device(dev, force=True)
                        app.bump_rev()

                    _call_in_loop(loop, _update_mqtt)
                    self._send_json(200, {"ok": True})
                    return
                self._send_json(404, {"error": "not found"})
            except Exception as exc:
                self._send_json(400, {"error": str(exc)})

        def do_DELETE(self) -> None:
            if not self._check_mutation_security():
                return
            path = _normalize_req_path(self.path)
            try:
                body = self._read_json()
                if path == "/api/proxies":
                    _call_in_loop(
                        loop,
                        lambda: app.store.remove_proxy(str(body.get("host") or ""), int(body.get("port") or 6053)),
                    )
                    _run_coro_sync(loop, app.reload_proxies())
                    self._send_json(200, {"ok": True})
                    return
                if path == "/api/mesh/devices":
                    did = str(body.get("did") or "").strip()

                    def _del_mesh() -> None:
                        app.mqtt.unregister_mesh_device(did)
                        app.store.remove_mesh_device(did)
                        app.mesh.remove_device(did)
                        app.reload_mesh_config()

                    _call_in_loop(loop, _del_mesh)
                    self._send_json(200, {"ok": True})
                    return
                if path == "/api/mibeacon/devices":
                    raw_mac = str(body.get("mac") or "")

                    def _del_mb() -> None:
                        norm = normalize_mac(raw_mac)
                        if norm:
                            existing = app.store.mibeacon_keys_by_mac().get(norm)
                            did = str(existing.get("did")) if existing and existing.get("did") else f"ble_{norm.replace(':', '').lower()}"
                            app.mqtt.unregister_mibeacon_device(did)
                            app.discard_mibeacon_state(norm)
                        app.store.remove_mibeacon_device(raw_mac)
                        app.bump_rev()

                    _call_in_loop(loop, _del_mb)
                    self._send_json(200, {"ok": True})
                    return
                self._send_json(404, {"error": "not found"})
            except Exception as exc:
                self._send_json(400, {"error": str(exc)})

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server


def start_web_thread(server: ThreadingHTTPServer) -> threading.Thread:
    t = threading.Thread(target=server.serve_forever, name="web-ui", daemon=True)
    t.start()
    return t
