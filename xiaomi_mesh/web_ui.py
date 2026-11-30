"""Lightweight zero-dependency Web UI & REST API (:18090) for esphome-xiaomi-mesh.

Pure Python `http.server` + `ThreadingHTTPServer` serving a single self-contained
dark-mode dashboard (zero external CDN resources) and JSON APIs to:
  - Auto-discover ESPHome Bluetooth Proxies via mDNS and add Noise PSKs
  - Configure/import Mesh 1.0/2.0 keys or generate standalone local keys
  - Add/manage Mesh devices & MiBeacon bindkeys
  - Send instant local Mesh control commands (on/off/brightness/color temp)
  - Configure Home Assistant MQTT Auto-Discovery
  - Monitor live decrypted Mesh (`0x1828` / `0x2B`) and MiBeacon (`0xFE95`) events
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
:root{--bg:#0d1117;--card:#161b22;--border:#30363d;--fg:#e6edf3;--muted:#8b949e;--acc:#38bdf8;--ok:#3fb950;--warn:#d29922;--err:#f85149}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
header{padding:14px 20px;border-bottom:1px solid var(--border);display:flex;align-items:center;justify-content:space-between;background:var(--card)}
header h1{margin:0;font-size:17px;display:flex;align-items:center;gap:8px}
.pill{display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;border:1px solid var(--border);color:var(--muted)}
.pill.ok{color:var(--ok);border-color:rgba(63,185,80,.4);background:rgba(63,185,80,.1)}
.pill.warn{color:var(--warn);border-color:rgba(210,153,34,.4);background:rgba(210,153,34,.1)}
main{max-width:1180px;margin:0 auto;padding:16px;display:grid;grid-template-columns:repeat(auto-fit,minmax(350px,1fr));gap:14px}
.card{background:var(--card);border:1px solid var(--border);border-radius:10px;padding:14px}
.card.wide{grid-column:1/-1}
h2{margin:0 0 10px;font-size:15px;display:flex;justify-content:space-between;align-items:center}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:6px 8px;border-bottom:1px solid var(--border);text-align:left;vertical-align:middle}
th{color:var(--muted);font-weight:500}
input,select,textarea{background:#0d1117;color:var(--fg);border:1px solid var(--border);border-radius:6px;padding:6px 8px;font:inherit;width:100%}
.row{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:8px}
.row3{display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px;margin-bottom:8px}
button{background:#21262d;color:var(--fg);border:1px solid var(--border);border-radius:6px;padding:6px 11px;cursor:pointer;font:inherit}
button.primary{background:#0284c7;border-color:#0284c7;color:#fff}
button.danger{color:var(--err)}
button:hover{filter:brightness(1.15)}
.muted{color:var(--muted);font-size:12px}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px}
.log{max-height:220px;overflow:auto;background:#0d1117;border:1px solid var(--border);border-radius:6px;padding:8px;font:12px/1.45 ui-monospace,monospace}
.msg{margin-top:6px;font-size:12px;color:var(--acc);min-height:16px}
</style>
</head>
<body>
<header>
  <h1>ESPHome Xiaomi Mesh Bridge <span class="pill" id="ver">v0.1.0</span></h1>
  <div style="display:flex;gap:8px;align-items:center">
    <span class="pill" id="gattBadge">GATT Proxy: --</span>
    <span class="pill" id="mqttBadge">MQTT: --</span>
    <button onclick="refresh()">刷新</button>
  </div>
</header>
<main>
  <section class="card">
    <h2>ESPHome 蓝牙代理 <button onclick="scanMdns()">mDNS 扫描</button></h2>
    <table><thead><tr><th>节点</th><th>地址</th><th>状态</th><th></th></tr></thead><tbody id="proxyList"></tbody></table>
    <div id="mdnsOut" class="muted" style="margin:6px 0"></div>
    <div class="row" style="margin-top:8px">
      <input id="pHost" placeholder="IP / 主机名 (例 192.168.1.50)">
      <input id="pPort" value="6053" placeholder="端口">
    </div>
    <div class="row">
      <input id="pName" placeholder="备注名称 (可选)">
      <input id="pPsk" type="password" placeholder="Noise 加密密钥 (无加密可留空)">
    </div>
    <button class="primary" onclick="addProxy()">添加 / 更新代理</button>
    <div class="msg" id="proxyMsg"></div>
  </section>

  <section class="card">
    <h2>Mesh 网络密钥 (1.0 / 2.0) <button onclick="genKeys()">生成本地离线密钥</button></h2>
    <div id="meshSummary" class="muted" style="margin-bottom:8px"></div>
    <div class="row">
      <input id="netKey" type="password" placeholder="NetKey (32位 Hex，留空保持不变)">
      <input id="appKey" type="password" placeholder="AppKey (32位 Hex，留空保持不变)">
    </div>
    <div class="row">
      <input id="ivIndex" value="0" placeholder="IV Index (默认 0)">
      <input id="uniAddr" value="1" placeholder="网关单播地址 (默认 1)">
    </div>
    <button class="primary" onclick="saveMeshKeys()">保存密钥</button>
    <div style="margin-top:10px">
      <textarea id="importJson" rows="3" placeholder='或直接粘贴 XiaomiHub / Gateway3 / JSON 导出包一键导入'></textarea>
      <button style="margin-top:6px" onclick="importBundle()">一键导入 JSON</button>
    </div>
    <div class="msg" id="meshMsg"></div>
  </section>

  <section class="card wide">
    <h2>Xiaomi Mesh 设备控制</h2>
    <table><thead><tr><th>名称</th><th>单播地址</th><th>类型</th><th>状态</th><th>快捷控制</th><th></th></tr></thead><tbody id="meshDevs"></tbody></table>
    <div class="row3" style="margin-top:10px">
      <input id="dName" placeholder="设备名称 (例 客厅吸顶灯)">
      <input id="dAddr" placeholder="单播地址 (如 0x0010 或 16)">
      <select id="dCat">
        <option value="switch">开关 (switch)</option>
        <option value="light">调光灯 (light)</option>
        <option value="cct_light">色温吸顶灯 (cct_light)</option>
        <option value="plug">插座 (plug)</option>
        <option value="sensor">传感器 (sensor)</option>
      </select>
    </div>
    <div class="row">
      <input id="dEle" value="1" placeholder="路数 / Element 数量 (多键开关填 2 或 3)">
      <input id="dMac" placeholder="BLE MAC (可选)">
    </div>
    <button class="primary" onclick="addMeshDev()">添加设备</button>
    <div class="msg" id="devMsg"></div>
  </section>

  <section class="card">
    <h2>MiBeacon (0xFE95) 传感器 Bindkey</h2>
    <table><thead><tr><th>名称</th><th>MAC</th><th>密钥</th><th>最新读数</th></tr></thead><tbody id="mbDevs"></tbody></table>
    <div class="row" style="margin-top:8px">
      <input id="mbMac" placeholder="MAC (AA:BB:CC:DD:EE:FF)">
      <input id="mbName" placeholder="设备名称">
    </div>
    <div class="row">
      <input id="mbKey" type="password" placeholder="BeaconKey / Bindkey (32位 Hex)">
      <button class="primary" onclick="addMb()">保存传感器</button>
    </div>
    <div class="msg" id="mbMsg"></div>
  </section>

  <section class="card">
    <h2>Home Assistant MQTT 自动发现</h2>
    <div class="row">
      <input id="mHost" placeholder="MQTT Broker IP">
      <input id="mPort" value="1883" placeholder="端口">
    </div>
    <div class="row">
      <input id="mUser" placeholder="用户名 (可选)">
      <input id="mPass" type="password" placeholder="密码 (留空保持不变)">
    </div>
    <div class="row">
      <label style="display:flex;align-items:center;gap:6px"><input id="mEn" type="checkbox" style="width:auto"> 启用 HA MQTT 自动发现</label>
      <button class="primary" onclick="saveMqtt()">保存并重连</button>
    </div>
    <div class="msg" id="mqttMsg"></div>
  </section>

  <section class="card wide">
    <h2>实时解密事件流 (GATT 0x1828 + 被动 0x2B + MiBeacon 0xFE95)</h2>
    <div class="log" id="evtLog">等待 BLE 广播或 Mesh 事件...</div>
  </section>
</main>
<script>
async function api(url, opts={}){
  const r = await fetch(url, {headers:{'Content-Type':'application/json'}, ...opts});
  const j = await r.json();
  if(!r.ok) throw new Error(j.error || ('HTTP '+r.status));
  return j;
}
function esc(s){return String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
async function refresh(){
  try{
    const s = await api('/api/status');
    document.getElementById('ver').textContent = 'v' + (s.version||'0.1.0');
    const gb = document.getElementById('gattBadge');
    if(s.pool.gatt_session){
      gb.className='pill ok';
      gb.textContent=`GATT Proxy: ${s.pool.gatt_session.ble_mac} (${s.pool.gatt_session.proxy})`;
    }else{
      gb.className='pill warn';
      gb.textContent=`GATT Proxy: 未连接 (候选 ${s.pool.candidates})`;
    }
    const mb = document.getElementById('mqttBadge');
    mb.className = s.mqtt.connected ? 'pill ok' : 'pill';
    mb.textContent = s.mqtt.connected ? `MQTT: 已连接 (${s.mqtt.published})` : (s.config.mqtt.enabled ? 'MQTT: 重连中' : 'MQTT: 未启用');

    document.getElementById('proxyList').innerHTML = (s.pool.proxies||[]).map(p=>`
      <tr>
        <td>${esc(p.name)}${p.supports_adv_tx?' <span class="pill ok">0x2B TX</span>':''}</td>
        <td class="mono">${esc(p.host)}:${p.port}</td>
        <td><span class="pill ${p.connected?'ok':'warn'}">${p.connected?`在线 · 广播 ${p.adv_count}`:(p.last_error||'连接中')}</span></td>
        <td><button class="danger" onclick="delProxy('${esc(p.host)}',${p.port})">删</button></td>
      </tr>`).join('') || '<tr><td colspan="4" class="muted">尚未添加 ESPHome 代理</td></tr>';

    const m = s.mesh;
    document.getElementById('meshSummary').innerHTML = m.keys_ready
      ? `状态: <b style="color:var(--ok)">已就绪</b> · NetworkID: <span class="mono">${esc(m.network_id)}</span> · NID: <span class="mono">0x${m.nid.toString(16)}</span> · IV: ${m.iv_index} · 收包 GATT:${s.pool.stats.mesh_gatt_rx} / 0x2B:${s.pool.stats.mesh_adv_rx}`
      : '状态: <b style="color:var(--warn)">未配置 NetKey / AppKey</b>';

    document.getElementById('meshDevs').innerHTML = (s.mesh.devices||[]).map(d=>{
      const on = d.values && d.values['2:1'];
      return `<tr>
        <td>${esc(d.name)}</td>
        <td class="mono">0x${Number(d.pri_address).toString(16).padStart(4,'0')}</td>
        <td>${esc(d.category)} (${d.ele_num}路)</td>
        <td class="mono">${esc(JSON.stringify(d.values||{}))}</td>
        <td style="display:flex;gap:6px">
          <button onclick="ctrl('${esc(d.did)}',2,1,true)">开</button>
          <button onclick="ctrl('${esc(d.did)}',2,1,false)">关</button>
          ${d.category.includes('light')||d.category==='dimmer'?`<button onclick="ctrl('${esc(d.did)}',2,2,50)">50%</button>`:''}
        </td>
        <td><button class="danger" onclick="delMeshDev('${esc(d.did)}')">删</button></td>
      </tr>`;
    }).join('') || '<tr><td colspan="6" class="muted">尚未添加 Mesh 设备（收到同网络广播也会自动发现）</td></tr>';

    document.getElementById('mbDevs').innerHTML = (s.mibeacon||[]).map(b=>`
      <tr><td>${esc(b.name)}</td><td class="mono">${esc(b.mac)}</td><td>${b.has_beaconkey?'已配置':'明文'}</td><td class="mono">${esc(JSON.stringify(b.readings||{}))}</td></tr>
    `).join('') || '<tr><td colspan="4" class="muted">暂无 MiBeacon 传感器</td></tr>';

    const mq = s.config.mqtt;
    if(!document.getElementById('mHost').value) document.getElementById('mHost').value = mq.host||'';
    document.getElementById('mPort').value = mq.port||1883;
    if(!document.getElementById('mUser').value) document.getElementById('mUser').value = mq.username||'';
    document.getElementById('mEn').checked = !!mq.enabled;

    document.getElementById('evtLog').innerHTML = (s.recent_events||[]).slice().reverse().map(e=>
      `<div><span class="muted">${esc(e.ts)}</span> [${esc(e.kind)}] ${esc(e.summary)}</div>`
    ).join('') || '等待 BLE 广播或 Mesh 事件...';
  }catch(e){console.error(e);}
}
async function scanMdns(){
  document.getElementById('mdnsOut').textContent='正在扫描局域网 _esphomelib._tcp.local. ...';
  try{
    const r = await api('/api/discover/esphome');
    if(!r.devices.length){document.getElementById('mdnsOut').textContent='未扫描到 ESPHome 设备（Docker 环境需使用 host 网络）';return;}
    document.getElementById('mdnsOut').innerHTML = '发现: ' + r.devices.map(d=>
      `<a href="#" style="color:var(--acc);margin-right:10px" onclick="fillProxy('${esc(d.host)}',${d.port},'${esc(d.name)}');return false">${esc(d.name)} (${esc(d.host)})</a>`
    ).join('');
  }catch(e){document.getElementById('mdnsOut').textContent='扫描失败: '+e.message;}
}
function fillProxy(h,p,n){document.getElementById('pHost').value=h;document.getElementById('pPort').value=p;document.getElementById('pName').value=n;}
async function addProxy(){
  try{
    await api('/api/proxies',{method:'POST',body:JSON.stringify({host:pHost.value,port:+pPort.value||6053,name:pName.value,noise_psk:pPsk.value})});
    pPsk.value=''; proxyMsg.textContent='已保存代理配置'; refresh();
  }catch(e){proxyMsg.textContent='错误: '+e.message;}
}
async function delProxy(host,port){await api('/api/proxies',{method:'DELETE',body:JSON.stringify({host,port})}); refresh();}
async function saveMeshKeys(){
  try{
    await api('/api/mesh/keys',{method:'POST',body:JSON.stringify({net_key:netKey.value,app_key:appKey.value,iv_index:+ivIndex.value||0,unicast_address:+uniAddr.value||1})});
    netKey.value=''; appKey.value=''; meshMsg.textContent='Mesh 密钥已更新'; refresh();
  }catch(e){meshMsg.textContent='错误: '+e.message;}
}
async function genKeys(){
  const r = await api('/api/mesh/generate',{method:'POST',body:'{}'});
  meshMsg.textContent='已生成本地离线密钥 (NetworkID: '+r.network_id+')'; refresh();
}
async function importBundle(){
  try{
    const obj = JSON.parse(importJson.value);
    await api('/api/import',{method:'POST',body:JSON.stringify(obj)});
    importJson.value=''; meshMsg.textContent='导入成功'; refresh();
  }catch(e){meshMsg.textContent='导入失败: '+e.message;}
}
async function addMeshDev(){
  try{
    await api('/api/mesh/devices',{method:'POST',body:JSON.stringify({name:dName.value,pri_address:dAddr.value,category:dCat.value,ele_num:+dEle.value||1,mac:dMac.value})});
    devMsg.textContent='已保存设备'; refresh();
  }catch(e){devMsg.textContent='错误: '+e.message;}
}
async function delMeshDev(did){await api('/api/mesh/devices',{method:'DELETE',body:JSON.stringify({did})}); refresh();}
async function ctrl(did,siid,piid,value){
  try{
    const r = await api('/api/mesh/control',{method:'POST',body:JSON.stringify({did,siid,piid,value})});
    devMsg.textContent = r.sent ? `已下发 ${did} (${siid}:${piid}=${value})` : '下发失败: 当前无可用的 GATT Proxy 或 0x2B TX 代理';
  }catch(e){devMsg.textContent='错误: '+e.message;}
}
async function addMb(){
  try{
    await api('/api/mibeacon/devices',{method:'POST',body:JSON.stringify({mac:mbMac.value,name:mbName.value,beaconkey:mbKey.value})});
    mbKey.value=''; mbMsg.textContent='已保存传感器'; refresh();
  }catch(e){mbMsg.textContent='错误: '+e.message;}
}
async function saveMqtt(){
  try{
    await api('/api/mqtt',{method:'POST',body:JSON.stringify({enabled:mEn.checked,host:mHost.value,port:+mPort.value||1883,username:mUser.value,password:mPass.value})});
    mPass.value=''; mqttMsg.textContent='MQTT 配置已更新'; refresh();
  }catch(e){mqttMsg.textContent='错误: '+e.message;}
}
refresh(); setInterval(refresh, 4000);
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
                    app.store.generate_offline_mesh()
                    app.reload_mesh_config()
                    self._send_json(200, {"ok": True, "network_id": app.mesh.network_id.hex()})
                    return
                if path == "/api/import":
                    parsed = app.store.import_bundle(body)
                    app.reload_mesh_config()
                    self._send_json(200, {"ok": True, "imported": list(parsed.keys())})
                    return
                if path == "/api/mesh/devices":
                    rec = app.store.upsert_mesh_device(body)
                    app.reload_mesh_config()
                    self._send_json(200, {"ok": True, "device": rec})
                    return
                if path == "/api/mesh/control":
                    did = str(body.get("did") or "").strip()
                    siid = int(body.get("siid", 2))
                    piid = int(body.get("piid", 1))
                    val = body.get("value")
                    sent = _run_coro_sync(loop, app.send_mesh_property(did, siid, piid, val))
                    self._send_json(200, {"ok": True, "sent": bool(sent)})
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
                    app.store.remove_mesh_device(str(body.get("did") or ""))
                    app.reload_mesh_config()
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
