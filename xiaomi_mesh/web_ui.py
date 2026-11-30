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
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .app import BridgeApp

_LOGGER = logging.getLogger(__name__)
_MAX_BODY_BYTES = 256 * 1024

_INDEX_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ESPHome Xiaomi Mesh Bridge</title>
<style>
:root{
  --bg:#0d1117;--card:#161b22;--card-2:#12171e;--border:#30363d;
  --fg:#e6edf3;--muted:#8b949e;--acc:#38bdf8;--ok:#3fb950;--warn:#d29922;--err:#f85149;
}
*{box-sizing:border-box}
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
input:focus-visible,select:focus-visible,textarea:focus-visible,button:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
input:user-invalid,select:user-invalid,textarea:user-invalid{border-color:var(--err)}
input[type="checkbox"]{width:18px;height:18px;min-height:18px;accent-color:var(--acc)}
input[type="range"]{min-height:24px;padding:0;accent-color:var(--acc)}
button{
  background:#21262d;color:var(--fg);border:1px solid var(--border);border-radius:6px;
  padding:6px 11px;cursor:pointer;font:inherit;min-height:34px;white-space:nowrap;
}
button.sm{padding:4px 8px;font-size:12px;min-height:28px}
button.primary{background:#0284c7;border-color:#0284c7;color:#fff}
button.ok{background:rgba(63,185,80,.15);border-color:rgba(63,185,80,.5);color:#7ee787}
button.danger{color:var(--err);border-color:rgba(248,81,73,.35)}
button:hover{filter:brightness(1.15)}
button:disabled{opacity:.55;cursor:not-allowed}
.btn-group{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.muted{color:var(--muted);font-size:12px}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px}
.log{max-height:240px;overflow:auto;background:#0d1117;border:1px solid var(--border);border-radius:8px;padding:10px;font:12px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace}
.msg{margin-top:8px;font-size:12px;color:var(--acc);min-height:18px}
.msg.err{color:var(--err)}
.ctrl-box{display:flex;flex-direction:column;gap:6px}
.ctrl-row{display:flex;flex-wrap:wrap;gap:5px;align-items:center}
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
.nearby-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:12px}
</style>
</head>
<body>
<header>
  <h1>ESPHome Xiaomi Mesh Bridge <span class="pill" id="ver">v0.2.0</span></h1>
  <div class="btn-group">
    <span class="pill" id="gattBadge">GATT Proxy: --</span>
    <span class="pill" id="mqttBadge">MQTT: --</span>
    <button type="button" id="btnRefresh">刷新</button>
  </div>
</header>

<main>
  <section class="card wide" id="diagCard" hidden>
    <div class="diag-list" id="diagList" role="status" aria-live="polite"></div>
  </section>

  <section class="card wide accordion" aria-labelledby="guideHeading">
    <h2 id="guideHeading">快速上手与单播地址填写说明</h2>
    <details>
      <summary>场景 A：接入家里已有的小米 BLE Mesh 1.0 / 2.0 设备（米家 / 领普 / 易来等）</summary>
      <div class="guide-body">
        <ol>
          <li>在「ESPHome 蓝牙代理」中添加局域网内的 ESP32 <code>bluetooth_proxy</code>。</li>
          <li>在「Mesh 网络密钥」中填入该小米家庭真实的 <code>NetKey</code> + <code>AppKey</code>，或直接粘贴 XiaomiHub / Gateway 3 导出的 JSON（<strong>不要点击「生成本地离线密钥」</strong>，小米原厂设备只认自己入网时写进去的密钥）。</li>
          <li><strong>不需要先手填单播地址</strong>：密钥匹配后，只要实体按一下开关或在米家操作一次，设备就会自动出现在「Mesh 设备控制」里并显示它的真实单播地址（如 <code>0x0010</code>），直接点<strong>「保存」</strong>即可。</li>
        </ol>
      </div>
    </details>
    <details>
      <summary>场景 B：纯本地离线模式（零云端私有 SIG Mesh 网络）</summary>
      <div class="guide-body">
        <ol>
          <li>点击「生成本地离线密钥」创建私有 <code>NetKey</code> / <code>AppKey</code>，弹窗会一次性显示明文密钥（也可随时点击「导出配置包 JSON」给 HACS 或手机 nRF Mesh 使用）。</li>
          <li>对于<strong>支持标准 SIG Mesh PB-GATT (<code>0x1827</code>) 的通用 / 开源固件设备</strong>：复位设备后会自动出现在下方「附近蓝牙 / Mesh 扫描发现」→「待配网标准 SIG Mesh 设备」，直接点击<strong>「一键离线配网」</strong>即可自动分配空闲单播地址、写入密钥并绑定模型。</li>
          <li><strong>硬件限制说明</strong>：市面上的小米原厂 Mesh 设备（广播 <code>0xFE95</code>）在固件层强制校小米云证书，无法通过标准 <code>0x1827</code> 离线配网；必须先在米家 / XiaomiHub 完成一次入网后按场景 A 导入密钥，之后日常控制 100% 本地离线断网可用。</li>
        </ol>
      </div>
    </details>
    <details>
      <summary>「设备单播地址 (pri_address)」是什么？应该怎么填？</summary>
      <div class="guide-body">
        <ul>
          <li><strong>含义</strong>：SIG Mesh 网络中每台设备的唯一寻址 ID，相当于局域网里的 IP 地址。</li>
          <li><strong>范围与格式</strong>：有效范围 <code>0x0001</code>～<code>0x7FFF</code>（十进制 <code>1</code>～<code>32767</code>），其中 <code>0x0001</code>（<code>1</code>）默认留给网关自己；支持十六进制（如 <code>0x0010</code>）或十进制（如 <code>16</code>）。</li>
          <li><strong>多路设备</strong>：双键/三键开关（路数填 <code>2</code> 或 <code>3</code>）只填<strong>第 1 路主地址</strong>，其余路自动按 <code>+1</code>、<code>+2</code> 顺延，下一台设备需避开已占用的连续地址段。</li>
          <li><strong>填什么值</strong>：
            <ul>
              <li>已有小米设备：填该设备在米家网络中被分配的真实地址（导入 JSON 会自动带入，或按键触发后自动发现）。</li>
              <li>离线私有设备：使用「一键离线配网」会自动分配空闲地址；若用 nRF Mesh 配网，则填你在 nRF Mesh 中分配的同一个地址。</li>
            </ul>
          </li>
        </ul>
      </div>
    </details>
  </section>

  <section class="card">
    <h2 id="proxyHeading">ESPHome 蓝牙代理 <button type="button" id="btnScanMdns">mDNS 扫描</button></h2>
    <div tabindex="0" role="region" aria-labelledby="proxyHeading" class="table-wrapper">
      <table>
        <thead><tr><th>节点</th><th>地址</th><th>状态</th><th>操作</th></tr></thead>
        <tbody id="proxyList"></tbody>
      </table>
    </div>
    <div id="mdnsOut" class="muted" style="margin:8px 0" role="status" aria-live="polite"></div>
    <form id="proxyForm" aria-labelledby="proxyHeading" novalidate>
      <div class="row">
        <div class="field">
          <label for="pHost">ESP32 IP 或主机名 *</label>
          <input id="pHost" name="host" required autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="如 192.168.1.50">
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
          <label for="uniAddr">网关单播地址（默认 1）</label>
          <input id="uniAddr" name="unicast_address" inputmode="numeric" value="1">
        </div>
      </div>
      <button type="submit" class="primary">保存密钥</button>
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

  <section class="card wide">
    <h2 id="nearbyHeading">附近蓝牙 / Mesh 扫描发现 &amp; 离线配网 <span class="muted" id="nearbyStats"></span></h2>
    <div class="nearby-grid">
      <div>
        <h3>待配网标准 SIG Mesh (<code>0x1827</code> PB-GATT)</h3>
        <div tabindex="0" role="region" aria-label="待配网标准 SIG Mesh 设备" class="table-wrapper">
          <table>
            <thead><tr><th>MAC / 名称</th><th>RSSI</th><th>代理</th><th>操作</th></tr></thead>
            <tbody id="unprovSigList"></tbody>
          </table>
        </div>
      </div>
      <div>
        <h3>已入网 Mesh 节点 (<code>0x1828</code> GATT Proxy)</h3>
        <div tabindex="0" role="region" aria-label="附近已入网 Mesh 代理节点" class="table-wrapper">
          <table>
            <thead><tr><th>MAC</th><th>NetworkID</th><th>RSSI</th><th>匹配状态</th></tr></thead>
            <tbody id="nearbyProxyList"></tbody>
          </table>
        </div>
      </div>
      <div>
        <h3>小米待入网设备 (<code>0xFE95</code>)</h3>
        <div tabindex="0" role="region" aria-label="附近小米待入网设备" class="table-wrapper">
          <table>
            <thead><tr><th>MAC</th><th>PDID</th><th>RSSI</th><th>说明</th></tr></thead>
            <tbody id="unprovMiList"></tbody>
          </table>
        </div>
      </div>
      <div>
        <h3>附近 MiBeacon (<code>0xFE95</code>) 传感器</h3>
        <div tabindex="0" role="region" aria-label="附近 MiBeacon 传感器" class="table-wrapper">
          <table>
            <thead><tr><th>MAC / PDID</th><th>RSSI</th><th>状态</th><th>操作</th></tr></thead>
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
        <span class="pill info" id="nextAddrPill">建议空闲地址: 0x0010</span>
        <button type="button" id="btnQueryAll">查询全部状态</button>
      </span>
    </h2>
    <div tabindex="0" role="region" aria-labelledby="meshDevHeading" class="table-wrapper">
      <table>
        <thead><tr><th>名称</th><th>单播地址</th><th>类型</th><th>当前状态</th><th>快捷控制</th><th>管理</th></tr></thead>
        <tbody id="meshDevs"></tbody>
      </table>
    </div>

    <form id="meshDevForm" aria-labelledby="meshDevHeading" style="margin-top:14px" novalidate>
      <input type="hidden" id="dEditDid" name="did" value="">
      <div class="row3">
        <div class="field">
          <label for="dName">设备名称 *</label>
          <input id="dName" name="name" required placeholder="如 客厅吸顶灯 / 卧室双键开关">
        </div>
        <div class="field">
          <label for="dAddr">
            设备单播地址 *
            <button type="button" class="sm" id="btnFillNextAddr" style="margin-inline-start:6px">填入建议地址</button>
          </label>
          <input id="dAddr" name="pri_address" required aria-describedby="dAddrHelp" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="如 0x0010 或 16">
          <span id="dAddrHelp" class="hint">范围 0x0001～0x7FFF（支持 0x 十六进制或十进制，不可与网关 0x0001 冲突）。多路开关填第 1 路地址；已有小米设备按一次开关即可自动发现。</span>
        </div>
        <div class="field">
          <label for="dCat">设备类型</label>
          <select id="dCat" name="category">
            <option value="switch">开关 (switch)</option>
            <option value="light">调光灯 (light)</option>
            <option value="cct_light">色温吸顶灯 (cct_light)</option>
            <option value="plug">插座 (plug)</option>
            <option value="dimmer">调光器 (dimmer)</option>
            <option value="sensor">传感器 (sensor)</option>
          </select>
        </div>
      </div>
      <div class="row">
        <div class="field">
          <label for="dEle">路数 / Element 数量</label>
          <input id="dEle" name="ele_num" inputmode="numeric" value="1" aria-describedby="dEleHelp">
          <span id="dEleHelp" class="hint">单控填 1；双键开关填 2、三键填 3（自动占用连续单播地址）。</span>
        </div>
        <div class="field">
          <label for="dMac">BLE MAC（可选）</label>
          <input id="dMac" name="mac" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="AA:BB:CC:DD:EE:FF">
        </div>
      </div>
      <div class="btn-group">
        <button type="submit" class="primary" id="btnSaveDev">添加设备</button>
        <button type="button" id="btnCancelEdit" hidden>取消编辑</button>
      </div>
      <div class="msg" id="devMsg" role="status" aria-live="polite"></div>
    </form>
  </section>

  <section class="card">
    <h2 id="mbHeading">MiBeacon (0xFE95) 传感器 Bindkey</h2>
    <div tabindex="0" role="region" aria-labelledby="mbHeading" class="table-wrapper">
      <table>
        <thead><tr><th>名称</th><th>MAC</th><th>密钥</th><th>最新读数</th><th>操作</th></tr></thead>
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

  <section class="card">
    <h2 id="mqttHeading">Home Assistant MQTT 自动发现</h2>
    <form id="mqttForm" aria-labelledby="mqttHeading" novalidate>
      <div class="row">
        <div class="field">
          <label for="mHost">MQTT Broker IP / 主机名</label>
          <input id="mHost" name="host" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="如 192.168.1.10">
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
      <button type="submit" class="primary">保存并重连</button>
      <div class="msg" id="mqttMsg" role="status" aria-live="polite"></div>
    </form>
  </section>

  <section class="card wide">
    <h2>实时解密事件流 (GATT 0x1828 + 被动 0x2B + PB-GATT + MiBeacon 0xFE95)</h2>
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
        <select id="provCat" name="category">
          <option value="switch">开关 (switch)</option>
          <option value="light">调光灯 (light)</option>
          <option value="cct_light">色温吸顶灯 (cct_light)</option>
          <option value="plug">插座 (plug)</option>
        </select>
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

<script>
const state = { status: null, nextAddrHex: '0x0010', devicesByDid: {} };

async function api(url, opts={}){
  const r = await fetch(url, {headers:{'Content-Type':'application/json'}, ...opts});
  const j = await r.json();
  if(!r.ok) throw new Error(j.error || ('HTTP '+r.status));
  return j;
}

function esc(s){
  return String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
}

function parseAddrClient(raw){
  const s = String(raw || '').trim().toLowerCase();
  if(!s) return null;
  const n = s.startsWith('0x') ? (/^0x[0-9a-f]+$/.test(s) ? parseInt(s, 16) : NaN) : (/^\d+$/.test(s) ? parseInt(s, 10) : NaN);
  if(!Number.isInteger(n) || n < 1 || n > 0x7fff) return null;
  return n;
}

function fmtAddrSpan(pri, ele){
  const p = Number(pri) || 0;
  const n = Math.max(1, Number(ele) || 1);
  const start = '0x' + p.toString(16).toUpperCase().padStart(4, '0');
  if(n === 1) return `${start} (${p})`;
  const end = '0x' + (p + n - 1).toString(16).toUpperCase().padStart(4, '0');
  return `${start}–${end} (${p})`;
}

function fmtValues(d){
  const vals = d.values || {};
  const keys = Object.keys(vals);
  if(!keys.length) return '<span class="muted">暂无上报</span>';
  const parts = [];
  if(d.category.includes('light') || d.category === 'dimmer'){
    if('2:1' in vals) parts.push(vals['2:1'] ? '开' : '关');
    if('2:2' in vals) parts.push(`亮度 ${vals['2:2']}%`);
    if('2:3' in vals) parts.push(`色温 ${vals['2:3']}K`);
  }else{
    for(let i=0;i<Math.max(1, d.ele_num||1);i++){
      const k = `${2+i}:1`;
      if(k in vals) parts.push((d.ele_num > 1 ? `第${i+1}路:` : '') + (vals[k] ? '开' : '关'));
    }
  }
  return parts.length ? esc(parts.join(' · ')) : `<span class="mono">${esc(JSON.stringify(vals))}</span>`;
}

function renderControls(d){
  const did = esc(d.did);
  const rows = [];
  if(d.category.includes('light') || d.category === 'dimmer'){
    const bri = Number((d.values && d.values['2:2']) ?? 50);
    rows.push(`<div class="ctrl-row">
      <button type="button" class="sm ok" data-act="ctrl" data-did="${did}" data-siid="2" data-piid="1" data-val="true">开</button>
      <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="2" data-piid="1" data-val="false">关</button>
      <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="2" data-piid="2" data-val="20">20%</button>
      <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="2" data-piid="2" data-val="60">60%</button>
      <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="2" data-piid="2" data-val="100">100%</button>
      <span class="muted">${bri}%</span>
    </div>`);
    if(d.category === 'cct_light'){
      rows.push(`<div class="ctrl-row">
        <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="2" data-piid="3" data-val="2700">暖光 2700K</button>
        <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="2" data-piid="3" data-val="4000">自然 4000K</button>
        <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="2" data-piid="3" data-val="6500">白光 6500K</button>
      </div>`);
    }
  }else{
    const n = Math.max(1, Math.min(8, Number(d.ele_num) || 1));
    const btns = [];
    for(let i=0;i<n;i++){
      const siid = 2 + i;
      const prefix = n > 1 ? `路${i+1}` : '';
      btns.push(`<button type="button" class="sm ok" data-act="ctrl" data-did="${did}" data-siid="${siid}" data-piid="1" data-val="true">${prefix}开</button>`);
      btns.push(`<button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${siid}" data-piid="1" data-val="false">${prefix}关</button>`);
    }
    rows.push(`<div class="ctrl-row">${btns.join('')}</div>`);
  }
  return `<div class="ctrl-box">${rows.join('')}</div>`;
}

function setMsg(id, text, isErr=false){
  const el = document.getElementById(id);
  if(!el) return;
  el.textContent = text;
  el.classList.toggle('err', !!isErr);
}

async function refresh(){
  try{
    const s = await api('/api/status');
    state.status = s;
    state.nextAddrHex = s.mesh.next_free_address_hex || '0x0010';
    state.devicesByDid = {};
    for(const d of (s.mesh.devices || [])) state.devicesByDid[d.did] = d;

    document.getElementById('ver').textContent = 'v' + (s.version || '0.2.0');
    document.getElementById('nextAddrPill').textContent = `建议空闲地址: ${state.nextAddrHex} (${s.mesh.next_free_address || 16})`;

    const gb = document.getElementById('gattBadge');
    if(s.pool.gatt_session){
      gb.className = 'pill ok';
      gb.textContent = `GATT Proxy: ${s.pool.gatt_session.ble_mac} (${s.pool.gatt_session.proxy})`;
    }else{
      gb.className = 'pill warn';
      gb.textContent = `GATT Proxy: 未连接 (匹配候选 ${s.pool.candidates})`;
    }

    const mb = document.getElementById('mqttBadge');
    mb.className = s.mqtt.connected ? 'pill ok' : (s.mqtt.last_error ? 'pill err' : 'pill');
    mb.textContent = s.mqtt.connected
      ? `MQTT: 已连接 (${s.mqtt.published})`
      : (s.config.mqtt.enabled ? (`MQTT: ${s.mqtt.last_error || '重连中'}`) : 'MQTT: 未启用');

    // Diagnostics banners
    const diagCard = document.getElementById('diagCard');
    const diags = s.diagnostics || [];
    diagCard.hidden = diags.length === 0;
    document.getElementById('diagList').innerHTML = diags.map(d =>
      `<div class="banner ${esc(d.level)}">${esc(d.message)}</div>`
    ).join('');

    // Proxies table
    document.getElementById('proxyList').innerHTML = (s.pool.proxies || []).map(p => `
      <tr>
        <td>${esc(p.name)}${p.supports_adv_tx ? ' <span class="pill ok">0x2B TX</span>' : ''}</td>
        <td class="mono">${esc(p.host)}:${p.port}</td>
        <td><span class="pill ${p.connected ? 'ok' : 'warn'}">${p.connected ? `在线 · 广播 ${p.adv_count} · 槽 ${p.connections_free}/${p.connections_limit}` : esc(p.last_error || '连接中')}</span></td>
        <td><button type="button" class="sm danger" data-act="del-proxy" data-host="${esc(p.host)}" data-port="${p.port}">删</button></td>
      </tr>`).join('') || '<tr><td colspan="4" class="muted">尚未添加 ESPHome 代理</td></tr>';

    // Mesh key summary
    const m = s.mesh;
    const st = s.pool.stats || {};
    document.getElementById('meshSummary').innerHTML = m.keys_ready
      ? `状态: <b style="color:var(--ok)">已就绪</b> · NetworkID: <span class="mono">${esc(m.network_id)}</span> · NID: <span class="mono">0x${m.nid.toString(16)}</span> · IV: ${m.iv_index} · SEQ: ${m.seq} · 收包 GATT:${st.mesh_gatt_rx || 0} / 0x2B:${st.mesh_adv_rx || 0}${st.mesh_adv_rx_unmatched ? ` (<span style="color:var(--warn)">未解密:${st.mesh_adv_rx_unmatched}</span>)` : ''}`
      : '状态: <b style="color:var(--warn)">未配置 NetKey / AppKey</b>';
    if(document.activeElement !== document.getElementById('ivIndex')) document.getElementById('ivIndex').value = m.iv_index;
    if(document.activeElement !== document.getElementById('uniAddr')) document.getElementById('uniAddr').value = m.unicast_address;

    // Nearby discovery tables
    const nb = s.pool.nearby || {};
    document.getElementById('nearbyStats').textContent =
      `累计广播 ${st.adv_total || 0} · 0x1828:${(nb.mesh_proxies||[]).length} · 0x1827:${(nb.unprov_sig||[]).length} · MiBeacon:${(nb.mibeacon||[]).length}`;

    document.getElementById('unprovSigList').innerHTML = (nb.unprov_sig || []).map(u => `
      <tr>
        <td><div class="mono">${esc(u.mac)}</div><div class="muted">${esc(u.local_name || (u.uuid ? 'UUID:' + u.uuid.slice(0,12) + '…' : 'SIG PB-GATT'))}</div></td>
        <td class="mono">${u.rssi} dBm</td>
        <td class="muted">${esc(u.proxy)}</td>
        <td><button type="button" class="sm primary" data-act="open-prov" data-mac="${esc(u.mac)}" data-proxy="${esc(u.proxy)}" data-name="${esc(u.local_name || '')}">一键离线配网</button></td>
      </tr>`).join('') || '<tr><td colspan="4" class="muted">暂未扫到待配网 0x1827 标准 SIG Mesh 设备</td></tr>';

    document.getElementById('nearbyProxyList').innerHTML = (nb.mesh_proxies || []).map(p => `
      <tr>
        <td class="mono">${esc(p.mac)}</td>
        <td class="mono">${esc(p.network_id || (p.id_type === 1 ? 'NodeIdentity' : '--'))}</td>
        <td class="mono">${p.rssi} dBm</td>
        <td>${p.matches_network
          ? '<span class="pill ok">已匹配当前网络</span>'
          : (m.keys_ready ? '<span class="pill err">密钥不匹配</span>' : '<span class="pill warn">未配密钥</span>')}</td>
      </tr>`).join('') || '<tr><td colspan="4" class="muted">暂未扫到 0x1828 Mesh Proxy 节点</td></tr>';

    document.getElementById('unprovMiList').innerHTML = (nb.unprov_xiaomi || []).map(u => `
      <tr>
        <td class="mono">${esc(u.mac)}</td>
        <td class="mono">${u.pdid}</td>
        <td class="mono">${u.rssi} dBm</td>
        <td class="muted">小米原厂待入网（需先在米家/XiaomiHub 入网）</td>
      </tr>`).join('') || '<tr><td colspan="4" class="muted">暂未扫到小米待入网设备</td></tr>';

    document.getElementById('nearbyMbList').innerHTML = (nb.mibeacon || []).map(b => `
      <tr>
        <td><div class="mono">${esc(b.mac)}</div><div class="muted">PDID ${b.pdid} · v${b.version}</div></td>
        <td class="mono">${b.rssi} dBm</td>
        <td>${b.saved ? '<span class="pill ok">已添加</span>' : (b.encrypted ? '<span class="pill warn">加密·缺Key</span>' : '<span class="pill info">明文</span>')}</td>
        <td><button type="button" class="sm" data-act="fill-mb" data-mac="${esc(b.mac)}" data-name="${esc(b.saved_name || b.local_name || ('MiBeacon ' + b.mac.slice(-5)))}">填入表单</button></td>
      </tr>`).join('') || '<tr><td colspan="4" class="muted">暂未扫到 MiBeacon 传感器</td></tr>';

    // Mesh devices table
    document.getElementById('meshDevs').innerHTML = (s.mesh.devices || []).map(d => {
      const did = esc(d.did);
      const badges = [];
      if(!d.saved) badges.push('<span class="pill warn">自动发现·未保存</span>');
      if(d.has_dev_key) badges.push('<span class="pill info">DevKey</span>');
      return `<tr>
        <td><div>${esc(d.name)}</div><div class="btn-group" style="margin-top:3px">${badges.join('')}</div></td>
        <td class="mono">${esc(fmtAddrSpan(d.pri_address, d.ele_num))}</td>
        <td>${esc(d.category)} (${d.ele_num}路)</td>
        <td>${fmtValues(d)}</td>
        <td>${renderControls(d)}</td>
        <td><div class="btn-group">
          ${!d.saved ? `<button type="button" class="sm primary" data-act="save-disc" data-did="${did}">保存</button>` : ''}
          <button type="button" class="sm" data-act="query-dev" data-did="${did}">查状态</button>
          <button type="button" class="sm" data-act="edit-dev" data-did="${did}">编辑</button>
          ${d.has_dev_key ? `<button type="button" class="sm" data-act="cfg-dev" data-did="${did}">下发AppKey</button>` : ''}
          <button type="button" class="sm danger" data-act="del-dev" data-did="${did}">删</button>
        </div></td>
      </tr>`;
    }).join('') || '<tr><td colspan="6" class="muted">尚未添加 Mesh 设备（导入真实密钥后，按键操作设备即可自动发现；或使用上方 PB-GATT 离线配网）</td></tr>';

    // Saved MiBeacon table
    document.getElementById('mbDevs').innerHTML = (s.mibeacon || []).map(b => `
      <tr>
        <td>${esc(b.name)}</td>
        <td class="mono">${esc(b.mac)}</td>
        <td>${b.has_beaconkey ? '<span class="pill ok">已配Key</span>' : '<span class="pill">明文</span>'}</td>
        <td class="mono">${esc(JSON.stringify(b.readings || {}))}</td>
        <td><button type="button" class="sm danger" data-act="del-mb" data-mac="${esc(b.mac)}">删</button></td>
      </tr>`).join('') || '<tr><td colspan="5" class="muted">暂无已保存的 MiBeacon 传感器</td></tr>';

    // Sync MQTT fields when not being edited
    const mq = s.config.mqtt;
    if(document.activeElement !== document.getElementById('mHost') && !document.getElementById('mHost').value) document.getElementById('mHost').value = mq.host || '';
    if(document.activeElement !== document.getElementById('mPort')) document.getElementById('mPort').value = mq.port || 1883;
    if(document.activeElement !== document.getElementById('mUser') && !document.getElementById('mUser').value) document.getElementById('mUser').value = mq.username || '';
    if(document.activeElement !== document.getElementById('mEn')) document.getElementById('mEn').checked = !!mq.enabled;

    document.getElementById('evtLog').innerHTML = (s.recent_events || []).slice().reverse().map(e =>
      `<div><span class="muted">${esc(e.ts)}</span> [${esc(e.kind)}] ${esc(e.summary)}</div>`
    ).join('') || '等待 BLE 广播或 Mesh 事件...';
  }catch(e){
    console.error(e);
  }
}

// Dialog light-dismiss fallback for browsers without native HTMLDialogElement.closedBy
if(!('closedBy' in HTMLDialogElement.prototype)){
  const outside = (e, dlg) => {
    const r = dlg.getBoundingClientRect();
    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
  };
  for(const dlg of document.querySelectorAll('dialog[closedby="any"]')){
    let pressedOutside = false;
    dlg.addEventListener('pointerdown', e => { pressedOutside = outside(e, dlg); });
    dlg.addEventListener('pointerup', e => { if(pressedOutside && outside(e, dlg)) dlg.close(); });
  }
}
for(const dlg of document.querySelectorAll('dialog')){
  dlg.addEventListener('close', () => { dlg.returnValue = ''; });
}

// Validation helpers for unicast address (validate on blur/submit, clear on input)
const dAddrEl = document.getElementById('dAddr');
function validateAddrField(el){
  const v = el.value.trim();
  if(!v){ el.setCustomValidity(''); el.removeAttribute('aria-invalid'); return false; }
  if(parseAddrClient(v) === null){
    el.setCustomValidity('请输入 0x0001～0x7FFF 之间的十六进制（如 0x0010）或十进制（如 16）');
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
document.getElementById('btnRefresh').addEventListener('click', refresh);

document.getElementById('btnScanMdns').addEventListener('click', async () => {
  const out = document.getElementById('mdnsOut');
  out.textContent = '正在扫描局域网 _esphomelib._tcp.local. ...';
  try{
    const r = await api('/api/discover/esphome');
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

document.getElementById('mdnsOut').addEventListener('click', e => {
  const btn = e.target.closest('button[data-act="fill-proxy"]');
  if(!btn) return;
  document.getElementById('pHost').value = btn.dataset.host || '';
  document.getElementById('pPort').value = btn.dataset.port || '6053';
  document.getElementById('pName').value = btn.dataset.name || '';
  document.getElementById('pPsk').focus();
});

document.getElementById('proxyForm').addEventListener('submit', async e => {
  e.preventDefault();
  const host = document.getElementById('pHost').value.trim();
  if(!host){ setMsg('proxyMsg', '请填写 ESP32 IP 或主机名', true); document.getElementById('pHost').focus(); return; }
  try{
    await api('/api/proxies', {
      method: 'POST',
      body: JSON.stringify({
        host,
        port: +document.getElementById('pPort').value || 6053,
        name: document.getElementById('pName').value,
        noise_psk: document.getElementById('pPsk').value,
      }),
    });
    document.getElementById('pPsk').value = '';
    setMsg('proxyMsg', '已保存代理配置');
    refresh();
  }catch(err){ setMsg('proxyMsg', '错误: ' + err.message, true); }
});

document.getElementById('meshKeyForm').addEventListener('submit', async e => {
  e.preventDefault();
  try{
    const r = await api('/api/mesh/keys', {
      method: 'POST',
      body: JSON.stringify({
        net_key: document.getElementById('netKey').value,
        app_key: document.getElementById('appKey').value,
        iv_index: +document.getElementById('ivIndex').value || 0,
        unicast_address: +document.getElementById('uniAddr').value || 1,
      }),
    });
    document.getElementById('netKey').value = '';
    document.getElementById('appKey').value = '';
    setMsg('meshMsg', `Mesh 密钥已更新 (NetworkID: ${r.network_id})`);
    refresh();
  }catch(err){ setMsg('meshMsg', '错误: ' + err.message, true); }
});

document.getElementById('importForm').addEventListener('submit', async e => {
  e.preventDefault();
  try{
    const obj = JSON.parse(document.getElementById('importJson').value);
    const r = await api('/api/import', { method: 'POST', body: JSON.stringify(obj) });
    document.getElementById('importJson').value = '';
    setMsg('meshMsg', '导入成功: ' + (r.imported || []).join(', '));
    refresh();
  }catch(err){ setMsg('meshMsg', '导入失败: ' + err.message, true); }
});

const keyDialog = document.getElementById('keyDialog');
const exportIncludeSecrets = document.getElementById('exportIncludeSecrets');

async function loadExportIntoDialog(includeSecrets){
  const r = await api('/api/export', { method: 'POST', body: JSON.stringify({ include_secrets: !!includeSecrets }) });
  document.getElementById('keyDialogText').value = JSON.stringify(r.bundle, null, 2);
}

document.getElementById('btnGenKeys').addEventListener('click', async () => {
  try{
    const r = await api('/api/mesh/generate', { method: 'POST', body: '{}' });
    setMsg('meshMsg', '已生成本地离线密钥 (NetworkID: ' + r.network_id + ')');
    document.getElementById('keyDialogTitle').textContent = '已生成本地离线 SIG Mesh 密钥（一次性展示）';
    document.getElementById('keyDialogDesc').textContent =
      '这组密钥仅适用于支持标准 0x1827 PB-GATT 离线配网或开源固件的设备。请妥善保存下方 JSON（可直接导入 HACS 集成或抄录 NetKey/AppKey 到 nRF Mesh）：';
    document.getElementById('exportSecretRow').hidden = true;
    document.getElementById('keyDialogText').value = JSON.stringify({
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

document.getElementById('btnExportJson').addEventListener('click', async () => {
  try{
    document.getElementById('keyDialogTitle').textContent = '导出配置包 JSON（备份 / 迁移到 HACS）';
    document.getElementById('keyDialogDesc').textContent =
      '默认仅导出设备单播地址与拓扑结构（不含明文密钥）；如需完整迁移到 HACS 集成或 nRF Mesh，请勾选下方包含密钥选项。';
    document.getElementById('exportSecretRow').hidden = false;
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

document.getElementById('btnCopyKeyJson').addEventListener('click', async () => {
  const txt = document.getElementById('keyDialogText').value;
  try{
    await navigator.clipboard.writeText(txt);
    setMsg('keyDialogMsg', '已复制到剪贴板');
  }catch(_e){
    const el = document.getElementById('keyDialogText');
    el.select();
    document.execCommand('copy');
    setMsg('keyDialogMsg', '已复制');
  }
});

// Device form: add / edit / fill next free address
function resetDevForm(){
  document.getElementById('dEditDid').value = '';
  document.getElementById('dName').value = '';
  document.getElementById('dAddr').value = '';
  document.getElementById('dCat').value = 'switch';
  document.getElementById('dEle').value = '1';
  document.getElementById('dMac').value = '';
  document.getElementById('btnSaveDev').textContent = '添加设备';
  document.getElementById('btnCancelEdit').hidden = true;
}

document.getElementById('btnFillNextAddr').addEventListener('click', () => {
  dAddrEl.value = state.nextAddrHex;
  validateAddrField(dAddrEl);
  dAddrEl.focus();
});

document.getElementById('btnCancelEdit').addEventListener('click', resetDevForm);

document.getElementById('btnQueryAll').addEventListener('click', async () => {
  try{
    const r = await api('/api/mesh/query', { method: 'POST', body: '{}' });
    setMsg('devMsg', r.queried ? `已向 ${r.queried} 台设备发送状态查询` : '当前无可用 GATT Proxy 或无设备可查询', !r.queried);
  }catch(err){ setMsg('devMsg', '查询失败: ' + err.message, true); }
});

document.getElementById('meshDevForm').addEventListener('submit', async e => {
  e.preventDefault();
  const name = document.getElementById('dName').value.trim();
  if(!name){ setMsg('devMsg', '请填写设备名称', true); document.getElementById('dName').focus(); return; }
  if(!validateAddrField(dAddrEl)){
    setMsg('devMsg', dAddrEl.validationMessage || '请填写有效的单播地址（如 0x0010 或 16）', true);
    dAddrEl.focus();
    return;
  }
  const payload = {
    name,
    pri_address: dAddrEl.value.trim(),
    category: document.getElementById('dCat').value,
    ele_num: +document.getElementById('dEle').value || 1,
    mac: document.getElementById('dMac').value.trim(),
  };
  const editDid = document.getElementById('dEditDid').value.trim();
  if(editDid) payload.did = editDid;
  try{
    await api('/api/mesh/devices', { method: 'POST', body: JSON.stringify(payload) });
    resetDevForm();
    setMsg('devMsg', editDid ? '设备已更新' : '已保存设备');
    refresh();
  }catch(err){ setMsg('devMsg', '错误: ' + err.message, true); }
});

document.getElementById('mbForm').addEventListener('submit', async e => {
  e.preventDefault();
  try{
    await api('/api/mibeacon/devices', {
      method: 'POST',
      body: JSON.stringify({
        mac: document.getElementById('mbMac').value,
        name: document.getElementById('mbName').value,
        beaconkey: document.getElementById('mbKey').value,
      }),
    });
    document.getElementById('mbKey').value = '';
    setMsg('mbMsg', '已保存传感器');
    refresh();
  }catch(err){ setMsg('mbMsg', '错误: ' + err.message, true); }
});

document.getElementById('mqttForm').addEventListener('submit', async e => {
  e.preventDefault();
  try{
    await api('/api/mqtt', {
      method: 'POST',
      body: JSON.stringify({
        enabled: document.getElementById('mEn').checked,
        host: document.getElementById('mHost').value,
        port: +document.getElementById('mPort').value || 1883,
        username: document.getElementById('mUser').value,
        password: document.getElementById('mPass').value,
      }),
    });
    document.getElementById('mPass').value = '';
    setMsg('mqttMsg', 'MQTT 配置已更新');
    refresh();
  }catch(err){ setMsg('mqttMsg', '错误: ' + err.message, true); }
});

// PB-GATT Provisioning Dialog
const provDialog = document.getElementById('provDialog');
document.getElementById('btnCloseProv').addEventListener('click', () => provDialog.close());

document.getElementById('provForm').addEventListener('submit', async e => {
  e.preventDefault();
  const btn = document.getElementById('btnRunProv');
  const stepsEl = document.getElementById('provSteps');
  btn.disabled = true;
  stepsEl.hidden = false;
  stepsEl.textContent = '正在通过 ESPHome 蓝牙代理连接 0x1827 并执行 ECDH 离线配网（最多约 25 秒）...';
  setMsg('provMsg', '配网中，请保持设备处于可配网状态...');
  try{
    const r = await api('/api/mesh/provision', {
      method: 'POST',
      body: JSON.stringify({
        mac: document.getElementById('provMac').value,
        name: document.getElementById('provName').value,
        pri_address: document.getElementById('provAddr').value,
        category: document.getElementById('provCat').value,
        proxy_key: document.getElementById('provProxy').value,
        auto_configure: true,
      }),
    });
    stepsEl.textContent = (r.steps || []).join('\n');
    setMsg('provMsg', r.configured
      ? `离线配网并自动绑定成功！单播地址 0x${Number(r.device.pri_address).toString(16).toUpperCase().padStart(4,'0')}`
      : '设备已入网保存；自动下发 AppKey 暂未确认，稍后可在设备表点「下发AppKey」重试');
    refresh();
  }catch(err){
    setMsg('provMsg', '配网失败: ' + err.message, true);
    stepsEl.textContent = '失败原因: ' + err.message;
  }finally{
    btn.disabled = false;
  }
});

// Delegated table actions (no inline onclick)
document.addEventListener('click', async e => {
  const btn = e.target.closest('button[data-act]');
  if(!btn) return;
  const act = btn.dataset.act;
  try{
    if(act === 'del-proxy'){
      await api('/api/proxies', { method: 'DELETE', body: JSON.stringify({ host: btn.dataset.host, port: +btn.dataset.port }) });
      refresh();
    }else if(act === 'ctrl'){
      const valRaw = btn.dataset.val;
      const value = valRaw === 'true' ? true : (valRaw === 'false' ? false : Number(valRaw));
      const r = await api('/api/mesh/control', {
        method: 'POST',
        body: JSON.stringify({ did: btn.dataset.did, siid: +btn.dataset.siid, piid: +btn.dataset.piid, value }),
      });
      setMsg('devMsg', r.sent ? `已下发 ${btn.dataset.did} (${btn.dataset.siid}:${btn.dataset.piid}=${value})` : '下发失败: 当前无可用的 GATT Proxy 或 0x2B TX 代理', !r.sent);
    }else if(act === 'save-disc'){
      const d = state.devicesByDid[btn.dataset.did];
      if(!d) return;
      await api('/api/mesh/devices', {
        method: 'POST',
        body: JSON.stringify({ did: d.did, name: d.name, pri_address: d.pri_address, category: d.category, ele_num: d.ele_num, mac: d.mac }),
      });
      setMsg('devMsg', `已将自动发现的设备 0x${Number(d.pri_address).toString(16).toUpperCase().padStart(4,'0')} 持久化保存`);
      refresh();
    }else if(act === 'edit-dev'){
      const d = state.devicesByDid[btn.dataset.did];
      if(!d) return;
      document.getElementById('dEditDid').value = d.did;
      document.getElementById('dName').value = d.name || '';
      document.getElementById('dAddr').value = '0x' + Number(d.pri_address).toString(16).toUpperCase().padStart(4, '0');
      document.getElementById('dCat').value = d.category || 'switch';
      document.getElementById('dEle').value = String(d.ele_num || 1);
      document.getElementById('dMac').value = d.mac || '';
      document.getElementById('btnSaveDev').textContent = '更新设备';
      document.getElementById('btnCancelEdit').hidden = false;
      document.getElementById('dName').focus();
    }else if(act === 'query-dev'){
      const r = await api('/api/mesh/query', { method: 'POST', body: JSON.stringify({ did: btn.dataset.did }) });
      setMsg('devMsg', r.queried ? `已查询 ${btn.dataset.did} 状态` : '查询失败: 无可用 GATT Proxy', !r.queried);
    }else if(act === 'cfg-dev'){
      setMsg('devMsg', `正在为 ${btn.dataset.did} 下发 AppKey 并绑定模型...`);
      const r = await api('/api/mesh/configure', { method: 'POST', body: JSON.stringify({ did: btn.dataset.did }) });
      setMsg('devMsg', r.configured ? `下发成功（已绑定 ${(r.models_bound||[]).length} 个模型）` : `未完成: ${(r.steps||[]).join(' / ')}`, !r.configured);
      refresh();
    }else if(act === 'del-dev'){
      await api('/api/mesh/devices', { method: 'DELETE', body: JSON.stringify({ did: btn.dataset.did }) });
      if(document.getElementById('dEditDid').value === btn.dataset.did) resetDevForm();
      refresh();
    }else if(act === 'fill-mb'){
      document.getElementById('mbMac').value = btn.dataset.mac || '';
      document.getElementById('mbName').value = btn.dataset.name || '';
      document.getElementById('mbKey').focus();
    }else if(act === 'del-mb'){
      await api('/api/mibeacon/devices', { method: 'DELETE', body: JSON.stringify({ mac: btn.dataset.mac }) });
      refresh();
    }else if(act === 'open-prov'){
      document.getElementById('provMac').value = btn.dataset.mac || '';
      document.getElementById('provProxy').value = btn.dataset.proxy || '';
      document.getElementById('provAddr').value = state.nextAddrHex;
      document.getElementById('provName').value = btn.dataset.name || `SIG Mesh ${state.nextAddrHex}`;
      document.getElementById('provSteps').hidden = true;
      document.getElementById('provSteps').textContent = '';
      setMsg('provMsg', '');
      provDialog.showModal();
    }
  }catch(err){
    setMsg('devMsg', '操作失败: ' + err.message, true);
  }
});

refresh();
setInterval(refresh, 4000);
</script>
</body>
</html>
"""


def _run_coro_sync(loop: asyncio.AbstractEventLoop, coro: Any, timeout: float = 10.0) -> Any:
    fut = asyncio.run_coroutine_threadsafe(coro, loop)
    return fut.result(timeout=timeout)


def create_web_server(app: BridgeApp, loop: asyncio.AbstractEventLoop, host: str, port: int) -> ThreadingHTTPServer:
    """Create a `ThreadingHTTPServer` wired to `BridgeApp`."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:  # noqa: A002
            _LOGGER.debug("web: " + fmt, *args)

        def _send_json(self, code: int, obj: dict) -> None:
            raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, html: str) -> None:
            raw = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict:
            clen = int(self.headers.get("Content-Length") or "0")
            if clen < 0 or clen > _MAX_BODY_BYTES:
                raise ValueError("request body too large")
            raw = self.rfile.read(clen) if clen else b"{}"
            obj = json.loads(raw.decode("utf-8"))
            if not isinstance(obj, dict):
                raise ValueError("expected JSON object")
            return obj

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                self._send_html(_INDEX_HTML)
                return
            if path == "/api/status":
                self._send_json(200, app.status_snapshot())
                return
            if path == "/api/discover/esphome":
                devices = app.discover_esphome(timeout=1.8)
                self._send_json(200, {"devices": devices})
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            try:
                body = self._read_json()
                if path == "/api/proxies":
                    entry = app.store.upsert_proxy(
                        str(body.get("host") or ""),
                        int(body.get("port") or 6053),
                        noise_psk=str(body.get("noise_psk") or ""),
                        name=str(body.get("name") or ""),
                        enabled=bool(body.get("enabled", True)),
                    )
                    _run_coro_sync(loop, app.reload_proxies())
                    self._send_json(200, {"ok": True, "host": entry["host"], "port": entry["port"]})
                    return
                if path == "/api/mesh/keys":
                    cur = app.store.config["mesh"]
                    nk = str(body.get("net_key") or "").strip() or str(cur.get("net_key") or "")
                    ak = str(body.get("app_key") or "").strip() or str(cur.get("app_key") or "")
                    iv = int(body.get("iv_index", cur.get("iv_index", 0)))
                    uni = int(body.get("unicast_address", cur.get("unicast_address", 1)))
                    app.store.import_bundle({"net_key": nk, "app_key": ak, "iv_index": iv, "unicast_address": uni})
                    ok = app.reload_mesh_config()
                    if not ok:
                        raise ValueError(app.mesh.last_error or "invalid mesh keys")
                    self._send_json(200, {"ok": True, "network_id": app.mesh.network_id.hex()})
                    return
                if path == "/api/mesh/generate":
                    keys = app.store.generate_offline_mesh()
                    app.reload_mesh_config()
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "network_id": app.mesh.network_id.hex(),
                            "net_key": keys["net_key"],
                            "app_key": keys["app_key"],
                            "iv_index": keys["iv_index"],
                            "unicast_address": keys["unicast_address"],
                        },
                    )
                    return
                if path == "/api/export":
                    inc = bool(body.get("include_secrets", False))
                    self._send_json(200, {"ok": True, "bundle": app.store.export_bundle(include_secrets=inc)})
                    return
                if path == "/api/import":
                    parsed = app.store.import_bundle(body)
                    app.reload_mesh_config()
                    self._send_json(200, {"ok": True, "imported": list(parsed.keys())})
                    return
                if path == "/api/mesh/devices":
                    rec = app.store.upsert_mesh_device(body)
                    app.reload_mesh_config()
                    safe_rec = {k: v for k, v in rec.items() if k != "dev_key"}
                    safe_rec["has_dev_key"] = bool(rec.get("dev_key"))
                    self._send_json(200, {"ok": True, "device": safe_rec})
                    return
                if path == "/api/mesh/control":
                    did = str(body.get("did") or "").strip()
                    siid = int(body.get("siid", 2))
                    piid = int(body.get("piid", 1))
                    val = body.get("value")
                    sent = _run_coro_sync(loop, app.send_mesh_property(did, siid, piid, val))
                    self._send_json(200, {"ok": True, "sent": bool(sent)})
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
                    rec = app.store.upsert_mibeacon_device(
                        str(body.get("mac") or ""),
                        name=str(body.get("name") or ""),
                        beaconkey=str(body.get("beaconkey") or ""),
                        model=str(body.get("model") or ""),
                    )
                    self._send_json(200, {"ok": True, "mac": rec["mac"]})
                    return
                if path == "/api/mqtt":
                    mq = app.store.config["mqtt"]
                    mq["enabled"] = bool(body.get("enabled", mq.get("enabled", False)))
                    if "host" in body:
                        mq["host"] = str(body["host"] or "").strip()
                    if "port" in body:
                        mq["port"] = int(body["port"] or 1883)
                    if "tls" in body:
                        mq["tls"] = bool(body["tls"])
                    if "username" in body:
                        mq["username"] = str(body["username"] or "").strip()
                    if str(body.get("password") or ""):
                        mq["password"] = str(body["password"])
                    if "discovery_prefix" in body and str(body["discovery_prefix"]).strip():
                        mq["discovery_prefix"] = str(body["discovery_prefix"]).strip()
                    if "topic_prefix" in body and str(body["topic_prefix"]).strip():
                        mq["topic_prefix"] = str(body["topic_prefix"]).strip()
                    app.store.save()
                    app.mqtt.update_config(mq)
                    for dev in app.mesh.devices_by_did.values():
                        app.mqtt.register_mesh_device(dev)
                    self._send_json(200, {"ok": True})
                    return
                self._send_json(404, {"error": "not found"})
            except Exception as exc:  # noqa: BLE001
                self._send_json(400, {"error": str(exc)})

        def do_DELETE(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            try:
                body = self._read_json()
                if path == "/api/proxies":
                    app.store.remove_proxy(str(body.get("host") or ""), int(body.get("port") or 6053))
                    _run_coro_sync(loop, app.reload_proxies())
                    self._send_json(200, {"ok": True})
                    return
                if path == "/api/mesh/devices":
                    did = str(body.get("did") or "")
                    app.store.remove_mesh_device(did)
                    app.mesh.remove_device(did)
                    app.reload_mesh_config()
                    self._send_json(200, {"ok": True})
                    return
                if path == "/api/mibeacon/devices":
                    app.store.remove_mibeacon_device(str(body.get("mac") or ""))
                    self._send_json(200, {"ok": True})
                    return
                self._send_json(404, {"error": "not found"})
            except Exception as exc:  # noqa: BLE001
                self._send_json(400, {"error": str(exc)})

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server


def start_web_thread(server: ThreadingHTTPServer) -> threading.Thread:
    t = threading.Thread(target=server.serve_forever, name="web-ui", daemon=True)
    t.start()
    return t
