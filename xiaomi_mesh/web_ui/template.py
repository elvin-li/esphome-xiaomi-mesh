"""Self-contained HTML/CSS/JS template for the ESPHome Xiaomi Mesh Bridge Web UI."""
from __future__ import annotations



import gzip
import hashlib
import html as html_lib
import threading

from .. import __version__, deploy_gen


def _build_board_options_html() -> str:
    opts: list[str] = []
    for prof in deploy_gen.BOARD_PROFILES.values():
        opts.append(
            f'<option value="{html_lib.escape(prof.key)}" data-network="{html_lib.escape(prof.network)}">'
            f"{html_lib.escape(prof.label)}</option>"
        )
    return "".join(opts)


_STR__RAW_INDEX_HTML_1 = (
    '<!DOCTYPE html>\n'
    '<html lang="zh-CN">\n'
    '<head>\n'
    '<meta charset="utf-8">\n'
    '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
    '<meta name="color-scheme" content="dark">\n'
    '<title>ESPHome Xiaomi Mesh Bridge</title>\n'
    '<style>\n'
    '@property --fade-start{syntax:"<length>";inherits:false;initial-value:0px}\n'
    '@property --fade-end{syntax:"<length>";inherits:false;initial-value:0px}\n'
    ':root{\n'
    '  color-scheme:dark;\n'
    '  --bg:#0b0f17;--card:#141a24;--card-2:#0f151f;--border:#263040;\n'
    '  --fg:#e6edf3;--muted:#8b95a5;--acc:#38bdf8;--ok:#3fb950;--warn:#d29922;--err:#f85149;\n'
    '  scrollbar-color:#3b4659 var(--bg);\n'
    '}\n'
    '*{box-sizing:border-box}\n'
    '[hidden]{display:none !important}\n'
    'body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.55 -apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Segoe UI",Roboto,sans-serif;-webkit-font-smoothing:antialiased}\n'
    'header{position:sticky;top:0;z-index:20;padding:12px 20px;border-bottom:1px solid var(--border);display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between;background:rgba(20,26,36,.88);backdrop-filter:blur(12px)}\n'
    'header h1{margin:0;font-size:16px;font-weight:600;letter-spacing:-.01em;display:flex;flex-wrap:wrap;align-items:center;gap:8px}\n'
    '.pill{display:inline-flex;align-items:center;gap:4px;padding:2px 9px;border-radius:999px;font-size:12px;font-weight:500;font-variant-numeric:tabular-nums;border:1px solid var(--border);color:var(--muted);background:rgba(255,255,255,.02);white-space:nowrap}\n'
    '.pill.ok{color:#56d364;border-color:rgba(63,185,80,.38);background:rgba(63,185,80,.11)}\n'
    '.pill.warn{color:#e3b341;border-color:rgba(210,153,34,.38);background:rgba(210,153,34,.11)}\n'
    '.pill.err{color:#ff7b72;border-color:rgba(248,81,73,.42);background:rgba(248,81,73,.12)}\n'
    '.pill.info{color:#58c7f9;border-color:rgba(56,189,248,.38);background:rgba(56,189,248,.11)}\n'
    'main{max-width:1320px;margin:0 auto;padding:16px 18px 32px;display:flex;flex-direction:column;gap:14px}\n'
    '.card{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:16px 18px;box-shadow:0 4px 18px rgba(0,0,0,.18)}\n'
    '.card.wide{grid-column:1/-1}\n'
    '.panel-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(370px,1fr));gap:14px}\n'
    'h2{margin:0 0 12px;font-size:15px;font-weight:600;display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px}\n'
    'h3{margin:12px 0 8px;font-size:13px;color:var(--muted);font-weight:600}\n'
    '.diag-list{display:flex;flex-direction:column;gap:8px}\n'
    '.banner{padding:10px 13px;border-radius:9px;border:1px solid var(--border);font-size:13px;line-height:1.5}\n'
    '.banner.ok{border-color:rgba(63,185,80,.42);background:rgba(63,185,80,.09);color:#c7f5cf}\n'
    '.banner.warn{border-color:rgba(210,153,34,.42);background:rgba(210,153,34,.09);color:#f6d992}\n'
    '.banner.err{border-color:rgba(248,81,73,.5);background:rgba(248,81,73,.12);color:#ffc4c1}\n'
    '.banner.info{border-color:rgba(56,189,248,.42);background:rgba(56,189,248,.09);color:#bae6fd}\n'
    '\n'
    '/* Accessible single-row horizontally scrollable tablist */\n'
    '.tabs-shell{display:flex;flex-direction:column;gap:12px}\n'
    '.tablist{\n'
    '  display:flex;flex-wrap:nowrap;align-items:stretch;gap:4px;overflow-x:auto;\n'
    '  border:1px solid var(--border);background:var(--card);border-radius:12px;padding:4px 8px;\n'
    '  scroll-snap-type:inline proximity;scrollbar-width:none;scroll-padding-inline:2rem;\n'
    '  --fade-size:2rem;--fade-dir:right;--fade-start-pos:0;--fade-end-pos:100%;\n'
    '  mask:\n'
    '    linear-gradient(black,black) no-clip subtract,\n'
    '    linear-gradient(to var(--fade-dir),black,transparent) var(--fade-start-pos) 0 / var(--fade-start) 100% no-repeat no-clip,\n'
    '    linear-gradient(to var(--fade-dir),transparent,black) var(--fade-end-pos) 0 / var(--fade-end) 100% no-repeat no-clip;\n'
    '  animation:reveal-fade-start linear both,hide-fade-end linear both;\n'
    '  animation-timeline:scroll(self inline);\n'
    '  animation-range:0 var(--fade-size),calc(100% - var(--fade-size)) 100%;\n'
    '}\n'
    '.tablist::-webkit-scrollbar{display:none}\n'
    '@keyframes reveal-fade-start{to{--fade-start:var(--fade-size)}}\n'
    '@keyframes hide-fade-end{from{--fade-end:var(--fade-size)}}\n'
    '[role="tab"]{\n'
    '  position:relative;flex:none;scroll-snap-align:start;\n'
    '  background:transparent;border:none;border-radius:8px;color:var(--muted);\n'
    '  padding:8px 14px;min-height:36px;font-size:13.5px;font-weight:500;cursor:pointer;white-space:nowrap;transition:background .15s,color .15s;\n'
    '}\n'
    '[role="tab"]:hover{color:var(--fg);filter:none;background:rgba(255,255,255,.04)}\n'
    '[role="tab"][aria-selected="true"]{color:#fff;background:rgba(56,189,248,.16);font-weight:600}\n'
    '[role="tab"][aria-selected="true"]::after{\n'
    '  content:"";position:absolute;inset:auto 10px 2px;border-block-end:2px solid var(--acc);border-radius:2px;\n'
    '}\n'
    '.tabpanels{display:grid}\n'
    '[role="tabpanel"]{grid-area:1/1}\n'
    '[role="tabpanel"]:focus-visible{outline:2px solid var(--acc);outline-offset:2px}\n'
    '.panel-inner{display:flex;flex-direction:column;gap:14px}\n'
    '\n'
    '/* Accordions & drawers */\n'
    '.accordion details,.drawer-box{border:1px solid var(--border);border-radius:8px;background:var(--card-2);padding:0 12px}\n'
    '.accordion details{margin-bottom:8px}\n'
    '.accordion details:last-child{margin-bottom:0}\n'
    '.accordion summary,.drawer-box summary{list-style:none;display:flex;align-items:center;gap:8px;padding:10px 0;cursor:pointer;font-weight:500;font-size:13px}\n'
    '.accordion summary::-webkit-details-marker,.drawer-box summary::-webkit-details-marker{display:none}\n'
    '.accordion summary::before,.drawer-box summary::before{content:"▸";display:inline-block;transition:rotate .2s;color:var(--acc)}\n'
    '.accordion details[open]>summary::before,.drawer-box[open]>summary::before{rotate:90deg}\n'
    '.accordion details::details-content,.drawer-box::details-content{interpolate-size:allow-keywords;overflow:clip;contain:layout}\n'
    '.accordion details:not([open])::details-content,.drawer-box:not([open])::details-content{block-size:0}\n'
    '@media (prefers-reduced-motion:no-preference){\n'
    '  .accordion details::details-content,.drawer-box::details-content{transition:block-size .25s ease,content-visibility .25s allow-discrete}\n'
    '}\n'
    '.drawer-body{padding:4px 0 12px}\n'
    '.danger-zone{border-color:rgba(248,81,73,.45);background:rgba(248,81,73,.05)}\n'
    '.danger-zone summary{color:#ffa198}\n'
    '.guide-body{padding:0 0 12px;font-size:13px;color:#c9d1d9}\n'
    '.guide-body ol,.guide-body ul{margin:6px 0 0;padding-inline-start:20px}\n'
    '.guide-body li{margin-block-end:4px}\n'
    '.guide-body code{background:#0d1117;border:1px solid var(--border);border-radius:4px;padding:1px 5px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px}\n'
    '\n'
    '/* Sticky responsive tables */\n'
    '.table-wrapper{overflow:auto;max-inline-size:100%;max-block-size:460px;container-type:inline-size;border:1px solid var(--border);border-radius:10px;background:var(--card-2)}\n'
    '.table-wrapper:focus-visible{outline:2px solid var(--acc);outline-offset:2px}\n'
    'table{width:100%;border-collapse:separate;border-spacing:0;font-size:13px;font-variant-numeric:tabular-nums}\n'
    'thead{position:sticky;inset-block-start:0;z-index:1;background:#192231}\n'
    'th,td{padding:9px 11px;border-bottom:1px solid var(--border);text-align:left;vertical-align:middle}\n'
    'tbody tr{transition:background .12s}\n'
    'tbody tr:hover{background:rgba(56,189,248,.045)}\n'
    'tbody tr:last-child td{border-bottom:none}\n'
    'th{color:var(--muted);font-weight:600;font-size:12px;letter-spacing:.02em;white-space:nowrap}\n'
    '@container (width < 580px){\n'
    '  table.resp-table,table.resp-table tbody,table.resp-table tr,table.resp-table td{display:block;width:100%}\n'
    '  table.resp-table thead{display:none}\n'
    '  table.resp-table tbody tr{margin-block-end:10px;border:1px solid var(--border);border-radius:8px;padding:6px 8px;background:var(--card-2)}\n'
    '  table.resp-table tbody tr[data-empty="1"]{border:none;background:transparent}\n'
    '  table.resp-table tbody td{border-bottom:1px solid rgba(48,54,61,.45);padding:6px 4px;display:flex;flex-direction:column;gap:3px}\n'
    '  table.resp-table tbody td:last-child{border-bottom:none}\n'
    '  table.resp-table tbody td[data-label]::before{content:attr(data-label);font-size:11px;color:var(--muted);font-weight:500}\n'
    '}\n'
    '\n'
    '.field{display:flex;flex-direction:column;gap:4px;margin-block-end:10px}\n'
    '.field label{font-size:12px;color:#c9d1d9;font-weight:500}\n'
    '.hint{font-size:12px;color:var(--muted);line-height:1.4}\n'
    '.row{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px}\n'
    '.row3{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:10px}\n'
    '.toolbar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:10px}\n'
    '.toolbar input,.toolbar select{width:auto;min-width:150px}\n'
    '.toolbar .grow{flex:1 1 220px}\n'
    'input,select,textarea{\n'
    '  background:#0d1117;color:var(--fg);border:1px solid var(--border);border-radius:6px;\n'
    '  padding:8px 10px;font:inherit;width:100%;min-height:38px;\n'
    '}\n'
    'input:focus-visible,select:focus-visible,textarea:focus-visible,button:focus-visible,a:focus-visible,summary:focus-visible{outline:2px solid var(--acc);outline-offset:2px}\n'
    'input:not([type="range"]):not([type="color"]):user-invalid,select:user-invalid,textarea:user-invalid{border-color:var(--err)}\n'
    'input[type="checkbox"]{width:18px;height:18px;min-height:18px;accent-color:var(--acc)}\n'
    'button,.btn{\n'
    '  background:#21262d;color:var(--fg);border:1px solid var(--border);border-radius:6px;\n'
    '  padding:6px 11px;cursor:pointer;font:inherit;min-height:34px;white-space:nowrap;\n'
    '}\n'
    '.btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;text-decoration:none}\n'
    '.btn.secondary{background:#21262d;border-color:var(--border);color:var(--fg)}\n'
    'button.sm,.btn.sm{padding:4px 8px;font-size:12px;min-height:28px}\n'
    'button.primary,.btn.primary{background:#0284c7;border-color:#0284c7;color:#fff}\n'
    'button.ok{background:rgba(63,185,80,.15);border-color:rgba(63,185,80,.5);color:#7ee787}\n'
    'button.danger{color:var(--err);border-color:rgba(248,81,73,.35)}\n'
    'button:hover,.btn:hover{filter:brightness(1.15)}\n'
    'button:disabled{opacity:.55;cursor:not-allowed}\n'
    '.btn-group{display:flex;flex-wrap:wrap;gap:6px;align-items:center}\n'
    '.muted{color:var(--muted);font-size:12px}\n'
    '.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px}\n'
    '.log{max-height:280px;overflow:auto;background:#0d1117;border:1px solid var(--border);border-radius:8px;padding:10px;font:12px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace;contain:layout style paint}\n'
    '.code-box{max-height:320px;overflow:auto;background:#0d1117;border:1px solid var(--border);border-radius:8px;padding:12px;margin:8px 0 0;font:12px/1.45 ui-monospace,SFMono-Regular,Menlo,monospace;white-space:pre;tab-size:2}\n'
    '.msg{margin-top:8px;font-size:12px;color:var(--acc);min-height:18px}\n'
    '.msg.err{color:var(--err)}\n'
    '.ctrl-box,.ctrl-primary{display:flex;flex-direction:column;gap:6px}\n'
    '.ctrl-row{display:flex;flex-wrap:wrap;gap:5px;align-items:center}\n'
    '.curtain-pos-inp{width:68px;min-height:28px;padding:2px 6px;font-size:12px}\n'
    '.climate-temp-inp{width:64px;min-height:28px;padding:2px 6px;font-size:12px}\n'
    '.rgb-picker{width:42px;min-height:28px;height:28px;padding:2px;cursor:pointer;forced-color-adjust:none}\n'
    '.compact-sel{width:auto;min-height:28px;padding:2px 6px;font-size:12px}\n'
    '.tip-btn{min-width:24px;min-height:24px;padding:0 6px;border-radius:999px;font-size:11px;line-height:1}\n'
    '.tip-pop{\n'
    '  background:var(--card);color:var(--fg);border:1px solid var(--warn);border-radius:8px;\n'
    '  padding:8px 10px;max-width:280px;font-size:12px;line-height:1.45;white-space:normal;\n'
    '  box-shadow:0 10px 28px rgba(0,0,0,.55);\n'
    '}\n'
    '@supports (position-area:block-start){\n'
    '  .tip-pop[popover]{inset:auto;margin:0;margin-block-end:6px;position-area:block-start;position-try-fallbacks:flip-block}\n'
    '}\n'
    '@supports not selector(:popover-open){\n'
    '  [popover]:not(.\\:popover-open){display:none}\n'
    '}\n'
    '.spec-details{margin-top:4px;border:1px solid var(--border);border-radius:6px;padding:4px 8px;background:var(--card-2)}\n'
    '.spec-details summary{cursor:pointer;font-size:12px;color:var(--acc)}\n'
    '.spec-grid{display:flex;flex-direction:column;gap:6px;margin-top:6px}\n'
    '.spec-item{display:flex;flex-wrap:wrap;align-items:center;gap:6px;font-size:12px}\n'
    '.spec-item select,.spec-item input{width:auto;min-height:28px;padding:2px 6px;font-size:12px}\n'
    '\n'
    '/* Accessible Copy button + live-region bubble */\n'
    '.copy-wrap{position:relative;display:inline-flex;align-items:center;gap:6px}\n'
    '.copy-btn{min-inline-size:24px;min-block-size:24px;display:inline-flex;align-items:center;gap:5px}\n'
    '.copy-btn[data-copied]{border-color:rgba(63,185,80,.65);color:#7ee787}\n'
    '.copy-btn[data-failed]{border-color:rgba(248,81,73,.65);color:var(--err)}\n'
    '.copy-tip{font-size:12px;color:var(--ok);opacity:0;transition:opacity .15s;white-space:nowrap}\n'
    '.copy-btn[data-copied] + .copy-tip,.copy-btn[data-failed] + .copy-tip{opacity:1}\n'
    '.copy-btn[data-failed] + .copy-tip{color:var(--err)}\n'
    '\n'
    '/* Dialogs */\n'
    'dialog{\n'
    '  background:var(--card);color:var(--fg);border:1px solid var(--border);border-radius:12px;\n'
    '  padding:18px;max-width:560px;width:calc(100vw - 32px);box-shadow:0 20px 50px rgba(0,0,0,.6);\n'
    '}\n'
    'dialog[open]{display:flex;flex-direction:column;gap:12px}\n'
    'dialog:modal{overscroll-behavior:contain}\n'
    'dialog::backdrop{background:rgba(0,0,0,.65);backdrop-filter:blur(2px);overflow:hidden;overscroll-behavior:contain}\n'
    'dialog h1{margin:0;font-size:16px}\n'
    '.dialog-actions{display:flex;justify-content:flex-end;gap:8px;margin-top:4px}\n'
    '.check-line{display:flex;align-items:center;gap:8px;margin-block:8px;font-size:13px}\n'
    '.local-ble-bar{\n'
    '  display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin:0 0 10px;\n'
    '  padding:8px 10px;border:1px solid var(--border);border-radius:8px;background:var(--card-2);\n'
    '}\n'
    '.local-ble-toggle{display:inline-flex;align-items:center;gap:6px;font-size:12px;font-weight:500;cursor:pointer}\n'
    '.local-ble-bar input[type="checkbox"][switch]{accent-color:var(--acc);cursor:pointer}\n'
    '.local-ble-inp{max-width:190px;min-height:32px;padding:4px 8px;font-size:12px}\n'
    '.nearby-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:12px}\n'
    '.seg-group{display:inline-flex;border:1px solid var(--border);border-radius:6px;overflow:hidden}\n'
    '.seg-group button{border:none;border-radius:0;min-height:32px;padding:4px 10px;font-size:12px;background:#0d1117;color:var(--muted)}\n'
    '.seg-group button[aria-pressed="true"]{background:#0284c7;color:#fff}\n'
    '.defer-card{content-visibility:auto;contain-intrinsic-size:auto 300px}\n'
    '@supports not (content-visibility:auto){.defer-card{contain:layout style paint}}\n'
    '</style>\n'
    '</head>\n'
    '<body>\n'
    '<header>\n'
    '  <h1>ESPHome Xiaomi Mesh Bridge <span class="pill" id="ver">v__EXM_VERSION__</span></h1>\n'
    '  <div class="btn-group">\n'
    '    <span class="pill" id="sseBadge">连接: 初始化</span>\n'
    '    <span class="pill" id="gattBadge">GATT Proxy: --</span>\n'
    '    <span class="pill" id="mqttBadge">MQTT: --</span>\n'
    '    <button type="button" id="btnRefresh">刷新</button>\n'
    '  </div>\n'
    '</header>\n'
    '\n'
    '<main>\n'
    '  <section class="card wide" id="connCard" hidden>\n'
    '    <div class="banner err" id="connBanner" role="alert">与后端服务通信失败，正在重试...</div>\n'
    '  </section>\n'
    '\n'
    '  <section class="card wide" id="diagCard" hidden>\n'
    '    <div class="diag-list" id="diagList" role="status" aria-live="polite"></div>\n'
    '  </section>\n'
    '\n'
    '  <div class="tabs-shell">\n'
    '    <div class="tablist" role="tablist" aria-label="功能导航">\n'
    '      <button type="button" role="tab" id="tabBtn-devices" aria-selected="true" tabindex="0" data-tab="devices">设备控制与状态</button>\n'
    '      <button type="button" role="tab" id="tabBtn-onboard" aria-selected="false" tabindex="-1" data-tab="onboard">接入向导</button>\n'
    '      <button type="button" role="tab" id="tabBtn-deploy" aria-selected="false" tabindex="-1" data-tab="deploy">ESP 发射组件与代理部署</button>\n'
    '      <button type="button" role="tab" id="tabBtn-system" aria-selected="false" tabindex="-1" data-tab="system">MQTT 与实时日志</button>\n'
    '    </div>\n'
    '\n'
    '    <div class="tabpanels">\n'
    '      <!-- TAB 1: Devices & Control -->\n'
    '      <section id="tab-devices" role="tabpanel" aria-labelledby="tabBtn-devices" tabindex="0">\n'
    '        <div class="panel-inner">\n'
    '          <section class="card">\n'
    '            <h2 id="meshDevHeading">\n'
    '              Xiaomi / SIG Mesh 设备控制\n'
    '              <span class="btn-group">\n'
    '                <button type="button" class="primary" id="btnStartLearn">按键识别添加开关 / 灯（推荐）</button>\n'
    '                <button type="button" id="btnQueryAll">查询全部状态</button>\n'
    '              </span>\n'
    '            </h2>\n'
    '\n'
    '            <div class="toolbar">\n'
    '              <input id="devSearchInp" class="grow" type="search" placeholder="搜索设备名称、MAC、型号或地址 (如 0x0015 / 客厅)..." aria-label="筛选设备">\n'
    '              <select id="devCatFilter" aria-label="按类型筛选">\n'
    '                <option value="">全部类型</option>\n'
    '              </select>\n'
    '              <label class="local-ble-toggle">\n'
    '                <input type="checkbox" id="devUnsavedOnly">\n'
    '                <span>仅显示未保存发现</span>\n'
    '              </label>\n'
    '            </div>\n'
    '\n'
    '            <div id="batchSaveBanner" class="banner info" style="margin-bottom:10px;display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px" hidden>\n'
    '              <span id="batchSaveDesc">发现未保存设备，可一键持久保存并注册到 Home Assistant。</span>\n'
    '              <button type="button" class="sm primary" id="btnBatchSaveAll">一键全部保存</button>\n'
    '            </div>\n'
    '\n'
    '            <div tabindex="0" role="region" aria-labelledby="meshDevHeading" class="table-wrapper">\n'
    '              <table class="resp-table">\n'
    '                <thead><tr><th scope="col">名称 / MAC</th><th scope="col">连接标识</th><th scope="col">信号 / 通道</th><th scope="col">类型与状态</th><th scope="col">快捷控制</th><th scope="col">管理</th></tr></thead>\n'
    '                <tbody id="meshDevs"></tbody>\n'
    '              </table>\n'
    '            </div>\n'
    '\n'
    '            <details id="meshDevDrawer" class="drawer-box" style="margin-top:12px">\n'
    '              <summary>手动添加 / 编辑 Mesh 设备与组控地址</summary>\n'
    '              <div class="drawer-body">\n'
    '                <form id="meshDevForm" aria-labelledby="meshDevHeading" novalidate>\n'
    '                  <input type="hidden" id="dEditDid" name="did" value="">\n'
    '                  <div class="row3">\n'
    '                    <div class="field">\n'
    '                      <label for="dName">设备名称 *</label>\n'
    '                      <input id="dName" name="name" required placeholder="如 客厅领普双键开关 / 卧室吸顶灯">\n'
    '                    </div>\n'
    '                    <div class="field">\n'
    '                      <label for="dMac">设备 BLE MAC 地址（单播设备推荐；组控可留空）</label>\n'
    '                      <input id="dMac" name="mac" aria-describedby="dMacHelp" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="AA:BB:CC:DD:EE:FF（可从接入向导扫描点选）">\n'
    '                      <span id="dMacHelp" class="hint">单播设备只填名称和 MAC 即可保存，按一下开关后自动绑定底层地址；若添加 Mesh 组控（0xC000–0xFEFF），可留空 MAC 并在高级选项填入组播地址。</span>\n'
    '                    </div>\n'
    '                    <div class="field">\n'
    '                      <label for="dCat">设备类型</label>\n'
    '                      <select id="dCat" name="category"></select>\n'
    '                    </div>\n'
    '                  </div>\n'
    '                  <div class="row">\n'
    '                    <div class="field">\n'
    '                      <label for="dEle">开关路数（按键数量）</label>\n'
    '                      <input id="dEle" name="ele_num" inputmode="numeric" value="1" aria-describedby="dEleHelp">\n'
    '                      <span id="dEleHelp" class="hint">单键开关/灯填 1；领普双键开关填 2、三键填 3。</span>\n'
    '                    </div>\n'
    '                    <div class="field">\n'
    '                      <label for="dModel">米家型号 Model（可选，解锁扩展参数与按键事件）</label>\n'
    '                      <input id="dModel" name="model" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="如 linp.switch.q33 / zimi.switch.dhkg02">\n'
    '                      <span class="hint">米家扫码提取会自动填入；手填后自动匹配内置 MIoT-Spec 规格库（指示灯/模式/按键事件等）。</span>\n'
    '                    </div>\n'
    '                    <div class="field">\n'
    '                      <label for="dRoom">房间（可选）</label>\n'
    '                      <input id="dRoom" name="room" placeholder="如 客厅 / 主卧（留空可由代理信号自动匹配）">\n'
    '                    </div>\n'
    '                    <div class="field">\n'
    '                      <details id="advAddrDetails" style="border:1px solid var(--border);border-radius:8px;padding:8px 10px;background:var(--card)">\n'
    '                        <summary style="cursor:pointer;font-size:12px;color:var(--muted)">高级选项：底层单播 / 组控地址 &amp; 控制协议（单播可留空自动识别）</summary>\n'
    '                        <div class="field" style="margin-top:8px">\n'
    '                          <label for="dAddr">\n'
    '                            单播 / 组控地址 (pri_address)\n'
    '                            <button type="button" class="sm" id="btnFillNextAddr" style="margin-inline-start:6px">填入建议单播</button>\n'
    '                            <span class="pill info" id="nextAddrPill" style="margin-inline-start:4px">建议: 0x0010</span>\n'
    '                          </label>\n'
    '                          <input id="dAddr" name="pri_address" aria-describedby="dAddrHelp" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="留空自动识别，或填单播 0x0010 / 组控 0xC001">\n'
    '                          <span id="dAddrHelp" class="hint">单播范围 0x0001～0x7FFF（不可与控制端冲突）；组控多播范围 0xC000～0xFEFF（如 0xC001，同时控多设备且无需 MAC）。只填 MAC 时请留空，按键后自动绑定。</span>\n'
    '                        </div>\n'
    '                        <div class="field" style="margin-bottom:0">\n'
    '                          <label for="dProto">控制协议</label>\n'
    '                          <select id="dProto" name="proto">\n'
    '                            <option value="auto">自动识别 / SIG+MIoT 双协议（推荐）</option>\n'
    '                            <option value="miot">小米 MIoT 0x038F (0xC3 / 0xC5)</option>\n'
    '                            <option value="sig">标准 SIG Mesh (0x8202 / 0x8204)</option>\n'
    '                          </select>\n'
    '                        </div>\n'
    '                      </details>\n'
    '                    </div>\n'
    '                  </div>\n'
    '                  <div class="btn-group">\n'
    '                    <button type="submit" class="primary" id="btnSaveDev">添加设备</button>\n'
    '                    <button type="button" id="btnCancelEdit" hidden>取消编辑</button>\n'
    '                  </div>\n'
    '                </form>\n'
    '              </div>\n'
    '            </details>\n'
    '            <div class="msg" id="devMsg" role="status" aria-live="polite"></div>\n'
    '          </section>\n'
    '\n'
    '          <section class="card defer-card">\n'
    '            <h2 id="mbHeading">已接入的被动 BLE / MiBeacon 传感器与体重秤</h2>\n'
    '            <div tabindex="0" role="region" aria-labelledby="mbHeading" class="table-wrapper">\n'
    '              <table class="resp-table">\n'
    '                <thead><tr><th scope="col">名称</th><th scope="col">MAC / 密钥</th><th scope="col">信号 / 代理</th><th scope="col">最新读数</th><th scope="col">操作</th></tr></thead>\n'
    '                <tbody id="mbDevs"></tbody>\n'
    '              </table>\n'
    '            </div>\n'
    '            <details id="mbFormDrawer" class="drawer-box" style="margin-top:12px">\n'
    '              <summary>手动添加 / 修改 MiBeacon Bindkey</summary>\n'
    '              <div class="drawer-body">\n'
    '                <form id="mbForm" aria-labelledby="mbHeading" novalidate>\n'
    '                  <div class="row">\n'
    '                    <div class="field">\n'
    '                      <label for="mbMac">传感器 MAC *</label>\n'
    '                      <input id="mbMac" name="mac" required autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="AA:BB:CC:DD:EE:FF">\n'
    '                    </div>\n'
    '                    <div class="field">\n'
    '                      <label for="mbName">设备名称</label>\n'
    '                      <input id="mbName" name="name" placeholder="如 客厅温湿度计">\n'
    '                    </div>\n'
    '                    <div class="field">\n'
    '                      <label for="mbRoom">房间（可选）</label>\n'
    '                      <input id="mbRoom" name="room" placeholder="如 客厅 / 卧室">\n'
    '                    </div>\n'
    '                    <div class="field">\n'
    '                      <label for="mbKey">BeaconKey / Bindkey（32 位或 24 位 Hex，明文传感器可留空）</label>\n'
    '                      <input id="mbKey" name="beaconkey" type="password" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="留空表示明文或保持当前密钥不变">\n'
    '                    </div>\n'
    '                  </div>\n'
    '                  <button type="submit" class="primary">保存传感器</button>\n'
    '                </form>\n'
    '              </div>\n'
    '            </details>\n'
    '            <div class="msg" id="mbMsg" role="status" aria-live="polite"></div>\n'
    '          </section>\n'
    '        </div>\n'
    '      </section>\n'
    '\n'
    '      <!-- TAB 2: Onboarding Wizard -->\n'
    '      <section id="tab-onboard" role="tabpanel" aria-labelledby="tabBtn-onboard" hidden="until-found">\n'
    '        <div class="panel-inner">\n'
    '          <section class="card">\n'
    '            <h2>\n'
    '              Section A · 米家扫码免网关接入 Mesh + 蓝牙\n'
    '              <span class="btn-group">\n'
    '                <button type="button" class="primary" id="btnCloudQr">米家扫码提取 (免网关)</button>\n'
    '                <button type="button" id="btnOnboardLearn">全屋物理按键对码向导</button>\n'
    '              </span>\n'
    '            </h2>\n'
    '            <p class="hint" style="margin:0 0 10px">\n'
    '              先用手机米家 App 蓝牙添加开关/传感器，再点击「米家扫码提取」一次性拉取家庭 <code>NetKey</code>/<code>AppKey</code>、Mesh 设备与 MiBeacon Bindkey（内存一次性处理，不存储账号密码）；随后可在全屋按一遍实体开关完成底层单播地址自动对码。\n'
    '            </p>\n'
    '            <div id="cloudQrLastSummary" class="banner info" style="margin-bottom:12px" hidden></div>\n'
    '\n'
    '            <div class="nearby-grid">\n'
    '              <div>\n'
    '                <h3>待配网标准 SIG Mesh (<code>0x1827</code> PB-GATT)</h3>\n'
    '                <div tabindex="0" role="region" aria-label="待配网标准 SIG Mesh 设备" class="table-wrapper">\n'
    '                  <table class="resp-table">\n'
    '                    <thead><tr><th scope="col">MAC / 名称</th><th scope="col">RSSI</th><th scope="col">代理</th><th scope="col">操作</th></tr></thead>\n'
    '                    <tbody id="unprovSigList"></tbody>\n'
    '                  </table>\n'
    '                </div>\n'
    '              </div>\n'
    '              <div>\n'
    '                <h3>已入网 Mesh 节点 (<code>0x1828</code> GATT Proxy)</h3>\n'
    '                <div tabindex="0" role="region" aria-label="附近已入网 Mesh 代理节点" class="table-wrapper">\n'
    '                  <table class="resp-table">\n'
    '                    <thead><tr><th scope="col">MAC</th><th scope="col">NetworkID</th><th scope="col">RSSI</th><th scope="col">匹配 / 操作</th></tr></thead>\n'
    '                    <tbody id="nearbyProxyList"></tbody>\n'
    '                  </table>\n'
    '                </div>\n'
    '              </div>\n'
    '              <div>\n'
    '                <h3>小米待入网设备 (<code>0xFE95</code>)</h3>\n'
    '                <div tabindex="0" role="region" aria-label="附近小米待入网设备" class="table-wrapper">\n'
    '                  <table class="resp-table">\n'
    '                    <thead><tr><th scope="col">MAC</th><th scope="col">PDID</th><th scope="col">RSSI</th><th scope="col">说明</th></tr></thead>\n'
    '                    <tbody id="unprovMiList"></tbody>\n'
    '                  </table>\n'
    '                </div>\n'
)
_STR__RAW_INDEX_HTML_2 = (
    '              </div>\n'
    '            </div>\n'
    '          </section>\n'
    '\n'
    '          <section class="card defer-card">\n'
    '            <h2 id="nearbyHeading">\n'
    '              Section B · 普通小米 / 多品牌蓝牙传感器与体重秤免密接入\n'
    '              <span class="btn-group">\n'
    '                <span class="muted" id="nearbyStats"></span>\n'
    '                <button type="button" class="primary sm" id="btnBatchSaveBle">一键批量接入已发现蓝牙设备</button>\n'
    '              </span>\n'
    '            </h2>\n'
    '            <p class="hint" style="margin:0 0 10px">\n'
    '              自动识别 <code>MiBeacon</code>、<code>Xiaomi Scale</code>、<code>BTHome</code>、<code>Qingping</code>、<code>ATC/PVVX</code>、<code>SwitchBot</code> 等被动广播；明文与已解密传感器可点击行内「立即接入」或右上角一键批量接入。\n'
    '            </p>\n'
    '            <div class="local-ble-bar" aria-label="房间与免密自动发现设置" style="margin-bottom:10px">\n'
    '              <label class="local-ble-toggle">\n'
    '                <input type="checkbox" id="chkAutoAssignRoom" switch checked>\n'
    '                <span>自动就近匹配房间</span>\n'
    '              </label>\n'
    '              <label class="local-ble-toggle">\n'
    '                <input type="checkbox" id="chkAutoDiscoverBle" switch>\n'
    '                <span>免密蓝牙传感器自动发现加入</span>\n'
    '              </label>\n'
    '              <button type="button" class="sm" id="btnRunRoomAssign">立即就近分配房间</button>\n'
    '            </div>\n'
    '            <div class="local-ble-bar" aria-label="开关误重置自愈设置" style="margin-bottom:10px">\n'
    '              <label class="local-ble-toggle">\n'
    '                <input type="checkbox" id="chkAutoSelfHeal" switch checked>\n'
    '                <span>开关误重置自动自愈（重绑并恢复凌动 / 上电状态）</span>\n'
    '              </label>\n'
    '              <button type="button" class="sm" id="btnRunSelfHeal">立即扫描自愈</button>\n'
    '            </div>\n'
    '            <div tabindex="0" role="region" aria-label="附近被动 BLE 与 MiBeacon 传感器" class="table-wrapper">\n'
    '              <table class="resp-table">\n'
    '                <thead><tr><th scope="col">MAC / 品牌协议</th><th scope="col">实时解码预览</th><th scope="col">信号质量</th><th scope="col">状态</th><th scope="col">操作</th></tr></thead>\n'
    '                <tbody id="nearbyMbList"></tbody>\n'
    '              </table>\n'
    '            </div>\n'
    '            <div class="msg" id="onboardBleMsg" role="status" aria-live="polite"></div>\n'
    '          </section>\n'
    '\n'
    '          <section class="card">\n'
    '            <h2 id="meshKeyHeading">\n'
    '              Section C · Mesh 网络密钥与高级离线建网 (1.0 / 2.0)\n'
    '              <span class="btn-group">\n'
    '                <button type="button" id="btnExportJson">导出配置包</button>\n'
    '              </span>\n'
    '            </h2>\n'
    '            <div id="meshSummary" class="muted" style="margin-bottom:10px"></div>\n'
    '            <form id="meshKeyForm" aria-labelledby="meshKeyHeading" novalidate>\n'
    '              <div class="row">\n'
    '                <div class="field">\n'
    '                  <label for="netKey">NetKey（32 位十六进制）</label>\n'
    '                  <input id="netKey" name="net_key" type="password" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="留空则保持当前不变">\n'
    '                </div>\n'
    '                <div class="field">\n'
    '                  <label for="appKey">AppKey（32 位十六进制）</label>\n'
    '                  <input id="appKey" name="app_key" type="password" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="留空则保持当前不变">\n'
    '                </div>\n'
    '              </div>\n'
    '              <div class="row">\n'
    '                <div class="field">\n'
    '                  <label for="ivIndex">IV Index</label>\n'
    '                  <input id="ivIndex" name="iv_index" inputmode="numeric" value="0">\n'
    '                </div>\n'
    '                <div class="field">\n'
    '                  <label for="uniAddr">控制端单播地址（支持 1 或 0x7E88）</label>\n'
    '                  <input id="uniAddr" name="unicast_address" aria-describedby="uniAddrHelp" autocorrect="off" autocapitalize="none" spellcheck="false" value="1">\n'
    '                  <span id="uniAddrHelp" class="hint">导入在用小米网关密钥时，点下方「切换独立控制地址」改用高位地址，可避免与原网关 0x0001 的防重放冲突。</span>\n'
    '                </div>\n'
    '              </div>\n'
    '              <div class="btn-group">\n'
    '                <button type="submit" class="primary">保存密钥</button>\n'
    '                <button type="button" id="btnRotateAddr">切换独立控制地址 (防重放)</button>\n'
    '              </div>\n'
    '            </form>\n'
    '\n'
    '            <form id="importForm" aria-label="导入 JSON 配置包" style="margin-top:12px" novalidate>\n'
    '              <div class="field">\n'
    '                <label for="importJson">一键导入 JSON（XiaomiHub / Gateway 3 / 本工具导出包）</label>\n'
    '                <textarea id="importJson" name="import_json" rows="3" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder=\'粘贴含 primary_netkey/ctl_appkey 或 net_key/app_key 的 JSON\'></textarea>\n'
    '              </div>\n'
    '              <button type="submit">一键导入 JSON</button>\n'
    '            </form>\n'
    '\n'
    '            <details id="selfHealGatewayDetails" class="drawer-box" style="margin-top:12px">\n'
    '              <summary>局域网小米网关自愈（0xFE95 私有开关误重置自动重绑 · 仅存本地 IP/Token）</summary>\n'
    '              <div class="drawer-body">\n'
    '                <p class="hint" style="margin:0 0 8px">\n'
    '                  标准 <code>0x1827</code> 设备通过 ESPHome 代理直接无网关自动自愈；小米/乐式 <code>0xFE95</code> 私有开关可通过同家庭局域网小米路由器/多模网关 UDP 54321 自动重绑。小米扫码提取会自动写入网关，也可在此手动管理。\n'
    '                </p>\n'
    '                <div id="gwList" class="btn-group" style="margin-bottom:8px;flex-wrap:wrap"></div>\n'
    '                <form id="gwForm" class="row" novalidate style="align-items:end">\n'
    '                  <div class="field">\n'
    '                    <label for="gwIp">网关局域网 IP</label>\n'
    '                    <input id="gwIp" name="ip" placeholder="192.168.x.x" autocorrect="off" autocapitalize="none" spellcheck="false">\n'
    '                  </div>\n'
    '                  <div class="field">\n'
    '                    <label for="gwToken">网关 Token（32 位十六进制）</label>\n'
    '                    <input id="gwToken" name="token" type="password" placeholder="32 hex chars" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false">\n'
    '                  </div>\n'
    '                  <div class="field">\n'
    '                    <label for="gwName">备注名称（可选）</label>\n'
    '                    <input id="gwName" name="name" placeholder="客厅网关">\n'
    '                  </div>\n'
    '                  <div>\n'
    '                    <button type="submit" class="sm primary">添加 / 更新网关</button>\n'
    '                  </div>\n'
    '                </form>\n'
    '                <div id="selfHealHistory" class="muted" style="margin-top:8px"></div>\n'
    '                <div class="msg" id="selfHealMsg" role="status" aria-live="polite"></div>\n'
    '              </div>\n'
    '            </details>\n'
    '\n'
    '            <details id="dangerGenDetails" class="drawer-box danger-zone" style="margin-top:14px">\n'
    '              <summary>危险操作区：纯离线新建私有 SIG Mesh 网络密钥 (会备份并覆盖当前密钥)</summary>\n'
    '              <div class="drawer-body">\n'
    '                <p class="hint" style="margin:0 0 8px">\n'
    '                  仅适用于标准 <code>0x1827</code> PB-GATT 离线配网或开源固件。若当前已有米家设备或设备 <code>DevKey</code>，生成新密钥会导致已导入的小米设备失联（系统自动将当前配置备份至 <code>.bak</code> 文件，需二次确认 <code>force: true</code>）。\n'
    '                </p>\n'
    '                <button type="button" class="danger" id="btnGenKeys">生成本地离线密钥</button>\n'
    '              </div>\n'
    '            </details>\n'
    '            <div class="msg" id="meshMsg" role="status" aria-live="polite"></div>\n'
    '          </section>\n'
    '        </div>\n'
    '      </section>\n'
    '\n'
    '      <!-- TAB 3: ESP32 ADV TX Component & Proxy Deployment -->\n'
    '      <section id="tab-deploy" role="tabpanel" aria-labelledby="tabBtn-deploy" hidden="until-found">\n'
    '        <div class="panel-inner">\n'
    '          <div class="panel-grid">\n'
    '            <section class="card">\n'
    '              <h2>\n'
    '                ESPHome <code>xiaomi_mesh_adv</code> 固件生成器\n'
    '                <a id="btnDownloadAdvZip" class="btn sm secondary" href="#" download="xiaomi_mesh_adv.zip">下载离线组件 ZIP</a>\n'
    '              </h2>\n'
    '              <form id="espDeployForm" novalidate>\n'
    '                <div class="row">\n'
    '                  <div class="field">\n'
    '                    <label for="espBoardProfile">预设开发板型号</label>\n'
    '                    <select id="espBoardProfile" name="board_profile">__EXM_BOARD_OPTIONS__</select>\n'
    '                  </div>\n'
    '                  <div class="field">\n'
    '                    <label for="espNodeName">节点名称 (node_name)</label>\n'
    '                    <input id="espNodeName" name="node_name" value="xiaomi-mesh-adv-proxy" autocorrect="off" autocapitalize="none" spellcheck="false">\n'
    '                  </div>\n'
    '                  <div class="field">\n'
    '                    <label for="espFriendlyName">显示名称 (friendly_name)</label>\n'
    '                    <input id="espFriendlyName" name="friendly_name" value="Xiaomi Mesh ADV Proxy">\n'
    '                  </div>\n'
    '                </div>\n'
    '\n'
    '                <div class="row">\n'
    '                  <div class="field">\n'
    '                    <label>生成模式</label>\n'
    '                    <div class="seg-group" role="group" aria-label="生成模式">\n'
    '                      <button type="button" data-seg="espMode" data-val="full" aria-pressed="true">完整固件 YAML</button>\n'
    '                      <button type="button" data-seg="espMode" data-val="snippet" aria-pressed="false">增量片段</button>\n'
    '                    </div>\n'
    '                  </div>\n'
    '                  <div class="field">\n'
    '                    <label>组件来源</label>\n'
    '                    <div class="seg-group" role="group" aria-label="组件来源">\n'
    '                      <button type="button" data-seg="espSource" data-val="github" aria-pressed="true">GitHub 在线源</button>\n'
    '                      <button type="button" data-seg="espSource" data-val="offline_local" aria-pressed="false">离线本地 ZIP</button>\n'
    '                    </div>\n'
    '                  </div>\n'
    '                  <div class="field">\n'
    '                    <label>API 服务语法</label>\n'
    '                    <div class="seg-group" role="group" aria-label="API 服务语法">\n'
    '                      <button type="button" data-seg="espSyntax" data-val="actions" aria-pressed="true">actions (2025/2026)</button>\n'
    '                      <button type="button" data-seg="espSyntax" data-val="services" aria-pressed="false">services (经典)</button>\n'
    '                    </div>\n'
    '                  </div>\n'
    '                </div>\n'
    '\n'
    '                <div class="row" id="espWifiRow">\n'
    '                  <div class="field">\n'
    '                    <label for="espWifiSsid">Wi-Fi SSID（留空使用 !secret）</label>\n'
    '                    <input id="espWifiSsid" placeholder="!secret wifi_ssid">\n'
    '                  </div>\n'
    '                  <div class="field">\n'
    '                    <label for="espWifiPass">Wi-Fi 密码（留空使用 !secret）</label>\n'
    '                    <input id="espWifiPass" type="password" autocomplete="off" placeholder="!secret wifi_password">\n'
    '                  </div>\n'
    '                  <div class="field">\n'
    '                    <label for="espOtaPass">OTA 密码（留空使用 !secret）</label>\n'
    '                    <input id="espOtaPass" type="password" autocomplete="off" placeholder="!secret ota_password">\n'
    '                  </div>\n'
    '                </div>\n'
    '\n'
    '                <div class="row">\n'
    '                  <div class="field">\n'
    '                    <label for="espApiKey">Noise API Key（32 字节 Base64）</label>\n'
    '                    <div class="btn-group">\n'
    '                      <input id="espApiKey" class="mono" style="flex:1 1 200px" placeholder="点击右侧按钮自动生成或留空生成" autocorrect="off" autocapitalize="none" spellcheck="false">\n'
    '                      <button type="button" class="sm" id="btnGenEspKey">生成密钥</button>\n'
    '                      <span class="copy-wrap">\n'
    '                        <button type="button" class="sm copy-btn" id="btnCopyEspKey" aria-label="复制 Noise API Key">复制 Key</button>\n'
    '                        <span class="copy-tip" role="status"></span>\n'
    '                      </span>\n'
    '                    </div>\n'
    '                  </div>\n'
    '                </div>\n'
    '\n'
    '                <div class="row">\n'
    '                  <div class="field">\n'
    '                    <label for="espTxDur">单包广播时长 (ms, 20–500)</label>\n'
    '                    <input id="espTxDur" type="number" min="20" max="500" value="120">\n'
    '                  </div>\n'
    '                  <div class="field">\n'
    '                    <label for="espRepeat">重发次数 (1–5)</label>\n'
    '                    <input id="espRepeat" type="number" min="1" max="5" value="1">\n'
    '                  </div>\n'
    '                  <div class="field" style="justify-content:flex-end">\n'
    '                    <label class="local-ble-toggle">\n'
    '                      <input type="checkbox" id="espActiveScan" checked>\n'
    '                      <span>启用主动扫描 (active: true)</span>\n'
    '                    </label>\n'
    '                  </div>\n'
    '                </div>\n'
    '\n'
    '                <div class="btn-group">\n'
    '                  <button type="submit" class="primary">刷新预览</button>\n'
    '                  <button type="button" class="ok" id="btnFillProxyFromEsp">自动填入下方代理配置</button>\n'
    '                  <span class="copy-wrap">\n'
    '                    <button type="button" class="copy-btn" id="btnCopyEspYaml" aria-label="复制 ESPHome YAML 配置">复制 YAML</button>\n'
    '                    <span class="copy-tip" role="status"></span>\n'
    '                  </span>\n'
    '                  <button type="button" id="btnDownloadEspYaml">下载 .yaml</button>\n'
    '                </div>\n'
    '              </form>\n'
    '              <pre class="code-box"><code id="espYamlOut">正在生成配置预览...</code></pre>\n'
    '              <div class="msg" id="espDeployMsg" role="status" aria-live="polite"></div>\n'
    '            </section>\n'
    '\n'
    '            <section class="card">\n'
    '              <h2>Linux / N1 盒子 <code>docker-compose.proxy.yml</code> 生成器</h2>\n'
    '              <form id="dockerDeployForm" novalidate>\n'
    '                <div class="row">\n'
    '                  <div class="field">\n'
    '                    <label for="dkProxyName">代理名称</label>\n'
    '                    <input id="dkProxyName" value="N1-BLE-Proxy">\n'
    '                  </div>\n'
    '                  <div class="field">\n'
    '                    <label for="dkAdapter">蓝牙适配器</label>\n'
    '                    <input id="dkAdapter" value="hci0" autocorrect="off" autocapitalize="none" spellcheck="false">\n'
    '                  </div>\n'
    '                  <div class="field">\n'
    '                    <label for="dkPort">监听端口</label>\n'
    '                    <input id="dkPort" type="number" min="1" max="65535" value="6053">\n'
    '                  </div>\n'
    '                </div>\n'
    '                <div class="row">\n'
    '                  <div class="field">\n'
    '                    <label for="dkPsk">Noise PSK（留空自动生成）</label>\n'
    '                    <div class="btn-group">\n'
    '                      <input id="dkPsk" class="mono" style="flex:1 1 180px" placeholder="32 字节 Base64" autocorrect="off" autocapitalize="none" spellcheck="false">\n'
    '                      <button type="button" class="sm" id="btnGenDkKey">生成</button>\n'
    '                    </div>\n'
    '                  </div>\n'
    '                  <div class="field">\n'
    '                    <label for="dkTxDur">TX 持续时间 (ms)</label>\n'
    '                    <input id="dkTxDur" type="number" min="20" max="500" value="120">\n'
    '                  </div>\n'
    '                </div>\n'
    '                <div class="field">\n'
    '                  <label for="dkImage">Docker 镜像</label>\n'
    '                  <input id="dkImage" value="ghcr.io/elvin-li/esphome-xiaomi-mesh:ble" autocorrect="off" autocapitalize="none" spellcheck="false">\n'
    '                </div>\n'
    '                <div class="btn-group">\n'
    '                  <button type="submit" class="primary">生成 Compose</button>\n'
    '                  <button type="button" class="ok" id="btnFillProxyFromDocker">自动填入下方代理配置</button>\n'
    '                  <span class="copy-wrap">\n'
    '                    <button type="button" class="copy-btn" id="btnCopyDockerYaml" aria-label="复制 docker-compose.proxy.yml">复制 Compose</button>\n'
    '                    <span class="copy-tip" role="status"></span>\n'
    '                  </span>\n'
    '                  <button type="button" id="btnDownloadDockerYaml">下载 docker-compose.proxy.yml</button>\n'
    '                </div>\n'
    '              </form>\n'
    '              <pre class="code-box"><code id="dockerYamlOut">正在生成 Compose 预览...</code></pre>\n'
    '              <div class="msg" id="dockerDeployMsg" role="status" aria-live="polite"></div>\n'
    '            </section>\n'
    '          </div>\n'
    '\n'
    '          <section class="card">\n'
    '            <h2 id="proxyHeading">\n'
    '              ESPHome 蓝牙代理池 &amp; 本机蓝牙\n'
    '              <span class="btn-group">\n'
    '                <button type="button" id="btnTestAllTx">⚡ 发射自检</button>\n'
    '                <button type="button" id="btnScanMdns">mDNS 扫描</button>\n'
    '              </span>\n'
    '            </h2>\n'
    '            <div class="local-ble-bar" aria-label="本机 / 盒子自带蓝牙设置">\n'
    '              <label class="local-ble-toggle">\n'
    '                <input type="checkbox" id="localBleChk" switch checked>\n'
    '                <span>启用本机 / 盒子自带蓝牙 (Local BLE)</span>\n'
    '              </label>\n'
    '              <input id="localBleAdapter" class="local-ble-inp" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="适配器 (默认自动，如 hci0)">\n'
    '              <button type="button" id="saveLocalBleBtn" class="sm secondary">应用本机蓝牙</button>\n'
    '              <span id="localBlePill" class="pill">本机蓝牙: 检测中</span>\n'
    '            </div>\n'
    '\n'
    '            <div id="txTestResult" class="banner info" style="margin-bottom:10px" hidden></div>\n'
    '\n'
    '            <div tabindex="0" role="region" aria-labelledby="proxyHeading" class="table-wrapper">\n'
    '              <table class="resp-table">\n'
    '                <thead><tr><th scope="col">节点 / 能力</th><th scope="col">地址与链路指标</th><th scope="col">状态</th><th scope="col">操作</th></tr></thead>\n'
    '                <tbody id="proxyList"></tbody>\n'
    '              </table>\n'
    '            </div>\n'
    '            <div id="mdnsOut" class="muted" style="margin:8px 0" role="status" aria-live="polite"></div>\n'
    '            <form id="proxyForm" aria-labelledby="proxyHeading" novalidate>\n'
    '              <div class="row">\n'
    '                <div class="field">\n'
    '                  <label for="pHost">ESP32 IP 或主机名 *</label>\n'
    '                  <input id="pHost" name="host" required autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="如 192.0.2.50">\n'
    '                </div>\n'
    '                <div class="field">\n'
    '                  <label for="pPort">API 端口</label>\n'
    '                  <input id="pPort" name="port" inputmode="numeric" value="6053" placeholder="6053">\n'
    '                </div>\n'
    '              </div>\n'
    '              <div class="row3">\n'
    '                <div class="field">\n'
    '                  <label for="pName">备注名称（可选）</label>\n'
    '                  <input id="pName" name="name" placeholder="如 客厅蓝牙代理">\n'
    '                </div>\n'
    '                <div class="field">\n'
    '                  <label for="pRoom">所在房间（可选，用于设备就近分配）</label>\n'
    '                  <input id="pRoom" name="room" placeholder="如 客厅">\n'
    '                </div>\n'
    '                <div class="field">\n'
    '                  <label for="pPsk">Noise 加密密钥（无加密可留空）</label>\n'
    '                  <input id="pPsk" name="noise_psk" type="password" autocomplete="off" placeholder="ESPHome api.encryption.key">\n'
    '                </div>\n'
    '              </div>\n'
    '              <button type="submit" class="primary">添加 / 更新代理</button>\n'
    '              <div class="msg" id="proxyMsg" role="status" aria-live="polite"></div>\n'
    '            </form>\n'
    '          </section>\n'
    '        </div>\n'
    '      </section>\n'
    '\n'
    '      <!-- TAB 4: MQTT, Realtime Log & FAQ -->\n'
    '      <section id="tab-system" role="tabpanel" aria-labelledby="tabBtn-system" hidden="until-found">\n'
    '        <div class="panel-inner">\n'
    '          <div class="panel-grid">\n'
    '            <section class="card">\n'
    '              <h2 id="mqttHeading">Home Assistant MQTT 自动发现</h2>\n'
    '              <form id="mqttForm" aria-labelledby="mqttHeading" novalidate>\n'
    '                <div class="row">\n'
    '                  <div class="field">\n'
    '                    <label for="mHost">MQTT Broker IP / 主机名</label>\n'
    '                    <input id="mHost" name="host" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="如 192.0.2.10">\n'
    '                  </div>\n'
    '                  <div class="field">\n'
    '                    <label for="mPort">端口</label>\n'
    '                    <input id="mPort" name="port" inputmode="numeric" value="1883">\n'
    '                  </div>\n'
    '                </div>\n'
    '                <div class="row">\n'
    '                  <div class="field">\n'
    '                    <label for="mUser">用户名（可选）</label>\n'
    '                    <input id="mUser" name="username" autocomplete="username">\n'
    '                  </div>\n'
    '                  <div class="field">\n'
    '                    <label for="mPass">密码（留空保持不变）</label>\n'
    '                    <input id="mPass" name="password" type="password" autocomplete="current-password">\n'
    '                  </div>\n'
    '                </div>\n'
    '                <div class="check-line">\n'
    '                  <input id="mEn" name="enabled" type="checkbox">\n'
    '                  <label for="mEn">启用 Home Assistant MQTT 自动发现</label>\n'
    '                </div>\n'
    '                <div class="check-line">\n'
    '                  <input id="mTls" name="tls" type="checkbox">\n'
    '                  <label for="mTls">启用 TLS 加密连接（常见端口 8883）</label>\n'
    '                </div>\n'
    '                <button type="submit" class="primary">保存并重连</button>\n'
    '                <div class="msg" id="mqttMsg" role="status" aria-live="polite"></div>\n'
    '              </form>\n'
    '            </section>\n'
    '\n'
    '            <section class="card">\n'
    '              <h2>配置备份与迁移</h2>\n'
    '              <p class="hint" style="margin:0 0 12px">\n'
    '                可随时导出当前拓扑、设备列表与可选明文密钥 JSON，用于备份或迁移至 Home Assistant HACS 集成。\n'
    '              </p>\n'
    '              <button type="button" class="primary" id="btnExportJsonSys">导出配置包 JSON</button>\n'
    '            </section>\n'
    '          </div>\n'
    '\n'
    '          <section class="card">\n'
    '            <h2>\n'
    '              实时解密事件流 (SSE + GATT 0x1828 + 被动 0x2A + PB-GATT + 多品牌 BLE 广播)\n'
    '              <span class="btn-group">\n'
    '                <button type="button" class="sm" id="btnToggleLogPause">暂停滚动</button>\n'
    '                <button type="button" class="sm" id="btnClearEvtLog">清空显示</button>\n'
    '              </span>\n'
    '            </h2>\n'
    '            <div class="log" id="evtLog">等待 BLE 广播或 Mesh 事件...</div>\n'
    '          </section>\n'
    '\n'
    '          <section class="card accordion" aria-labelledby="guideHeading">\n'
    '            <h2 id="guideHeading">快速上手指南（MAC 识别 &amp; 标准 ESPHome 蓝牙代理）</h2>\n'
    '            <details>\n'
    '              <summary>没刷 xiaomi_mesh_adv，只用标准 ESPHome 蓝牙代理能控领普开关吗？</summary>\n'
    '              <div class="guide-body">\n'
    '                <ul>\n'
    '                  <li><strong>读状态（开关 → HA）</strong>：标准 ESPHome <code>bluetooth_proxy</code> 原生转发 <code>0x2A</code> Mesh Message 广播与 <code>0x2B</code> Beacon，<strong>零火/单火领普开关状态都能直接读</strong>。</li>\n'
    '                  <li><strong>双向控制（HA → 开关）</strong>：需要任一发送通道——① 附近有广播 <code>0x1828</code> GATT Proxy 的常电 Mesh 节点（标准 ESPHome 代理连上即可中继控全屋）；或 ② 在「ESP 发射组件与代理部署」页签生成配置给 1 台 ESP32 刷入 <code>xiaomi_mesh_adv</code> 直接发射 <code>0x2A</code> 广播。</li>\n'
    '                  <li><strong>能看状态却点不动开关？</strong>请看页面顶部诊断横幅：① 导入在用小米网关密钥时点「切换独立控制地址 (防重放)」避开 <code>0x0001</code> 低 SEQ 重放丢包；② 协议支持自动识别/双发 <code>MIoT 0x038F</code> 与 <code>SIG 0x8202</code>。</li>\n'
    '                </ul>\n'
    '              </div>\n'
    '            </details>\n'
    '            <details>\n'
    '              <summary>场景 A：领普 / 米家原厂 Mesh 开关（添加只需按一下开关，不用懂单播地址）</summary>\n'
)
_STR__RAW_INDEX_HTML_3 = (
    '              <div class="guide-body">\n'
    '                <ol>\n'
    '                  <li>添加你的标准 ESPHome <code>bluetooth_proxy</code>（ESP32）。</li>\n'
    '                  <li><strong>无需买小米网关</strong>：新买的领普/小米 Mesh 开关先用<strong>手机蓝牙</strong>在米家 App 添加一次；然后在「接入向导」点击 <strong>「米家扫码提取 (免网关)」</strong>，扫码自动拉取家庭真实 <code>NetKey</code> + <code>AppKey</code>、设备 MAC 与路数（不保存账号密码，拉取后日常控制 100% 纯本地断网运行；已有 XiaomiHub / Gateway 3 也可继续粘贴 JSON 导入）。</li>\n'
    '                  <li>若还有未绑底层地址的设备，点击 <strong>「按键识别添加开关 / 灯」</strong> 把各键按一遍即自动绑定——<strong>全程不用手填单播地址</strong>。</li>\n'
    '                </ol>\n'
    '              </div>\n'
    '            </details>\n'
    '            <details>\n'
    '              <summary>场景 B：纯本地离线私有 SIG Mesh 网络（标准 0x1827 设备 / 开源固件）</summary>\n'
    '              <div class="guide-body">\n'
    '                <ol>\n'
    '                  <li>在「接入向导 → 危险操作区」点击「生成本地离线密钥」创建私有 <code>NetKey</code> / <code>AppKey</code>。</li>\n'
    '                  <li>若设备复位后出现在「待配网标准 SIG Mesh (<code>0x1827</code>)」，点<strong>「一键离线配网」</strong>即可纯离线入网并自动分配内部地址、绑定模型。</li>\n'
    '                  <li>如果领普开关复位后出现在「小米待入网设备 (<code>0xFE95</code>)」，说明该批次固件锁定了小米证书认证，需按场景 A 先完成一次入网导出密钥，之后即可脱离小米网关纯本地断网运行。</li>\n'
    '                </ol>\n'
    '              </div>\n'
    '            </details>\n'
    '            <details>\n'
    '              <summary>人在传感器（领普 ES1/ES3、小米人在/人体传感器）与体重秤怎么接入？</summary>\n'
    '              <div class="guide-body">\n'
    '                <ul>\n'
    '                  <li><strong>蓝牙 Mesh 版人在传感器</strong>（如领普 ES1 插电版、小米 Mesh 人在传感器）：共用本页的 <code>NetKey</code>/<code>AppKey</code>。触发一次或点「按键识别添加」，保存时选 <strong>传感器 / 人在传感器 (<code>sensor</code>)</strong>，系统自动以 <code>binary_sensor</code> 与 <code>sensor</code> 推送到 Home Assistant。</li>\n'
    '                  <li><strong>多品牌被动 BLE / MiBeacon (<code>0xFE95</code>) 传感器</strong>（领普 ES3、小米温湿度/体重秤、Qingping、BTHome、ATC/PVVX 等）：在「接入向导 → Section B」可直接点击「立即接入」或「一键批量接入」，加密设备可点击「填入表单」补充 32 位 <code>Bindkey</code>。</li>\n'
    '                </ul>\n'
    '              </div>\n'
    '            </details>\n'
    '            <details>\n'
    '              <summary>三键开关有一路控不到怎么办？</summary>\n'
    '              <div class="guide-body">\n'
    '                <ol>\n'
    '                  <li>确认该设备的「开关路数」为 <code>3</code>，且高级选项中的「控制协议」保持为 <strong>自动识别 / SIG+MIoT 双协议</strong>。</li>\n'
    '                  <li>走过去把<strong>实体开关的 3 个按键各按一遍</strong>：系统自动对齐最小主地址并补齐对应路数按钮。</li>\n'
    '                  <li>检查米家 App 中第 3 键是否被设置成了「转无线开关」（转无线模式下该键仅上报事件，不驱动物理继电器）。</li>\n'
    '                </ol>\n'
    '              </div>\n'
    '            </details>\n'
    '            <details>\n'
    '              <summary>高级说明：底层单播地址 (<code>0x0001–0x7FFF</code>) 与 Mesh 组控地址 (<code>0xC000–0xFEFF</code>)</summary>\n'
    '              <div class="guide-body">\n'
    '                <ul>\n'
    '                  <li>蓝牙 SIG Mesh 单播设备使用 16 位单播地址（<code>0x0001</code>～<code>0x7FFF</code>），本工具支持<strong>按 MAC 地址区分设备 + 按键自动学习绑定</strong>，日常添加开关/灯可将地址留空。</li>\n'
    '                  <li>如需添加 <strong>Mesh 组控多播地址</strong>（<code>0xC000</code>～<code>0xFEFF</code>，如 <code>0xC001</code>，一次同时控制多盏灯或窗帘且无 ACK 风暴），展开「高级选项」直接填写组控地址即可（无需填 MAC）。</li>\n'
    '                </ul>\n'
    '              </div>\n'
    '            </details>\n'
    '          </section>\n'
    '        </div>\n'
    '      </section>\n'
    '    </div>\n'
    '  </div>\n'
    '</main>\n'
    '\n'
    '<dialog id="keyDialog" closedby="any" aria-labelledby="keyDialogTitle">\n'
    '  <h1 id="keyDialogTitle">本地 Mesh 配置包 / 密钥</h1>\n'
    '  <p id="keyDialogDesc" class="hint" style="margin:0"></p>\n'
    '  <div class="field" style="margin:0">\n'
    '    <label for="keyDialogText">JSON 内容（可直接粘贴到 HACS 集成「一键导入 JSON」或抄录给 nRF Mesh）</label>\n'
    '    <textarea id="keyDialogText" rows="9" readonly class="mono"></textarea>\n'
    '  </div>\n'
    '  <div class="check-line" id="exportSecretRow">\n'
    '    <input id="exportIncludeSecrets" type="checkbox">\n'
    '    <label for="exportIncludeSecrets">包含明文 NetKey / AppKey / Bindkey（仅在可信局域网备份或迁移时勾选）</label>\n'
    '  </div>\n'
    '  <div class="msg" id="keyDialogMsg" role="status" aria-live="polite"></div>\n'
    '  <form method="dialog" class="dialog-actions">\n'
    '    <span class="copy-wrap">\n'
    '      <button type="button" id="btnCopyKeyJson" class="primary copy-btn">复制 JSON</button>\n'
    '      <span class="copy-tip" role="status"></span>\n'
    '    </span>\n'
    '    <button value="close" autofocus>关闭</button>\n'
    '  </form>\n'
    '</dialog>\n'
    '\n'
    '<dialog id="learnDialog" closedby="any" aria-labelledby="learnDialogTitle">\n'
    '  <h1 id="learnDialogTitle">按键识别添加开关 / 灯（免填单播地址）</h1>\n'
    '  <div id="learnStatusBanner" class="banner warn" role="status" aria-live="polite">\n'
    '    等待按一下你要添加的领普开关（双键/三键开关把每个按键都按一遍，系统会自动识别路数）...\n'
    '  </div>\n'
    '  <div class="log" id="learnHitsLog" style="max-height:130px">正在监听 ESPHome 蓝牙代理上报...</div>\n'
    '  <form id="learnSaveForm" aria-labelledby="learnDialogTitle" novalidate>\n'
    '    <input type="hidden" id="learnAddr" value="">\n'
    '    <input type="hidden" id="learnTargetDid" value="">\n'
    '    <div class="row">\n'
    '      <div class="field">\n'
    '        <label for="learnName">给设备起个名字 *</label>\n'
    '        <input id="learnName" name="name" required placeholder="如 客厅领普三键开关">\n'
    '      </div>\n'
    '      <div class="field">\n'
    '        <label for="learnMac">识别到的 MAC 地址</label>\n'
    '        <input id="learnMac" name="mac" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="自动识别或可手动补充">\n'
    '      </div>\n'
    '    </div>\n'
    '    <div class="row">\n'
    '      <div class="field">\n'
    '        <label for="learnCat">设备类型</label>\n'
    '        <select id="learnCat" name="category"></select>\n'
    '      </div>\n'
    '      <div class="field">\n'
    '        <label for="learnEle">识别到的路数</label>\n'
    '        <input id="learnEle" name="ele_num" inputmode="numeric" value="1">\n'
    '      </div>\n'
    '    </div>\n'
    '    <div class="msg" id="learnMsg" role="status" aria-live="polite"></div>\n'
    '    <div class="dialog-actions">\n'
    '      <button type="submit" class="primary" id="btnSaveLearn" disabled>保存此设备</button>\n'
    '      <button type="button" id="btnCloseLearn" autofocus>关闭</button>\n'
    '    </div>\n'
    '  </form>\n'
    '</dialog>\n'
    '\n'
    '<dialog id="provDialog" closedby="any" aria-labelledby="provDialogTitle">\n'
    '  <h1 id="provDialogTitle">PB-GATT (0x1827) 本地离线配网</h1>\n'
    '  <p class="hint" style="margin:0">\n'
    '    通过在线 ESPHome 蓝牙代理执行标准 Bluetooth SIG Mesh v1.0.1 ECDH 离线入网，并在入网后自动使用 DeviceKey 下发 AppKey 与绑定照明/开关模型。\n'
    '  </p>\n'
    '  <form id="provForm" aria-labelledby="provDialogTitle" novalidate>\n'
    '    <input type="hidden" id="provProxy" name="proxy_key" value="">\n'
    '    <div class="row">\n'
    '      <div class="field">\n'
    '        <label for="provMac">设备 BLE MAC *</label>\n'
    '        <input id="provMac" name="mac" required readonly class="mono">\n'
    '      </div>\n'
    '      <div class="field">\n'
    '        <label for="provAddr">分配单播地址 *</label>\n'
    '        <input id="provAddr" name="pri_address" required autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="0x0010">\n'
    '      </div>\n'
    '    </div>\n'
    '    <div class="row">\n'
    '      <div class="field">\n'
    '        <label for="provName">设备名称</label>\n'
    '        <input id="provName" name="name" placeholder="如 书房筒灯">\n'
    '      </div>\n'
    '      <div class="field">\n'
    '        <label for="provCat">默认设备类型（读取 Composition Data 后可自动校正）</label>\n'
    '        <select id="provCat" name="category"></select>\n'
    '      </div>\n'
    '    </div>\n'
    '    <div class="msg" id="provMsg" role="status" aria-live="polite"></div>\n'
    '    <div class="log" id="provSteps" hidden></div>\n'
    '    <div class="dialog-actions">\n'
    '      <button type="submit" class="primary" id="btnRunProv">开始离线配网</button>\n'
    '      <button type="button" id="btnCloseProv" autofocus>关闭</button>\n'
    '    </div>\n'
    '  </form>\n'
    '</dialog>\n'
    '\n'
    '<dialog id="cloudQrDialog" closedby="any" aria-labelledby="cloudQrTitle">\n'
    '  <h1 id="cloudQrTitle">米家扫码提取 NetKey / AppKey 与蓝牙设备（免网关）</h1>\n'
    '  <p class="hint" style="margin:0">\n'
    '    手机米家 App 先用手机蓝牙配网开关后，扫码确认即可一次性拉取家庭 <code>NetKey</code> / <code>AppKey</code>、Mesh 开关 MAC/路数及 MiBeacon 传感器 Bindkey。仅在内存一次性提取，<strong>不保存账号密码或 Token</strong>，拉取后可随时断网纯本地运行。\n'
    '  </p>\n'
    '  <div class="row">\n'
    '    <div class="field">\n'
    '      <label for="qrRegion">米家账号区域</label>\n'
    '      <select id="qrRegion">\n'
    '        <option value="cn" selected>中国大陆 (cn)</option>\n'
    '        <option value="sg">新加坡 (sg)</option>\n'
    '        <option value="de">欧洲 (de)</option>\n'
    '        <option value="us">美国 (us)</option>\n'
    '        <option value="ru">俄罗斯 (ru)</option>\n'
    '        <option value="in">印度 (in)</option>\n'
    '        <option value="tw">中国台湾 (tw)</option>\n'
    '      </select>\n'
    '    </div>\n'
    '    <div class="field" id="qrHomeWrap" hidden>\n'
    '      <label for="qrHomeSelect">指定家庭 (多家庭过滤)</label>\n'
    '      <select id="qrHomeSelect"></select>\n'
    '    </div>\n'
    '    <div class="field" style="justify-content:flex-end">\n'
    '      <button type="button" id="btnRefreshQr">刷新 / 重新获取二维码</button>\n'
    '    </div>\n'
    '  </div>\n'
    '  <div id="qrStatusBanner" class="banner warn" role="status" aria-live="polite">正在向小米账号服务请求登录二维码...</div>\n'
    '  <div style="display:flex;flex-direction:column;align-items:center;gap:8px">\n'
    '    <div style="background:#fff;padding:10px;border-radius:10px;min-height:220px;min-width:220px;display:flex;align-items:center;justify-content:center">\n'
    '      <img id="qrImg" alt="米家扫码登录二维码" width="200" height="200" style="display:none;max-width:200px;max-height:200px">\n'
    '      <span id="qrPlaceholder" class="muted" style="color:#444">加载中...</span>\n'
    '    </div>\n'
    '    <a id="qrLink" href="#" target="_blank" rel="noopener noreferrer" class="btn secondary" hidden>在浏览器直接打开小米登录确认链接（不挑扫码工具）</a>\n'
    '  </div>\n'
    '  <div class="dialog-actions">\n'
    '    <button type="button" id="btnCloseCloudQr" autofocus>关闭</button>\n'
    '  </div>\n'
    '</dialog>\n'
    '\n'
    '<dialog id="authDialog" aria-labelledby="authDialogTitle">\n'
    '  <h1 id="authDialogTitle">需要访问令牌登录</h1>\n'
    '  <p class="hint" style="margin:0">\n'
    '    当前请求未经身份验证。请输入 Web UI 访问令牌（来自 <code>EXM_WEB_TOKEN</code>、Add-on 的 <code>web_auth_token</code> 选项，或启动日志中记录的 <code>0600</code> 令牌文件）。通过 Home Assistant Ingress 访问时会自动验证，无需手动输入。\n'
    '  </p>\n'
    '  <form id="authForm" autocomplete="off">\n'
    '    <div class="field">\n'
    '      <label for="authTokenInput">访问令牌</label>\n'
    '      <input id="authTokenInput" name="token" type="password" autocomplete="current-password" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="粘贴 Web UI 访问令牌..." required>\n'
    '    </div>\n'
    '    <div id="authMsg" class="msg err" role="alert" aria-live="polite" style="margin-top:8px"></div>\n'
    '    <div class="dialog-actions" style="margin-top:12px">\n'
    '      <button type="submit" id="btnAuthLogin" class="primary">登录</button>\n'
    '    </div>\n'
    '  </form>\n'
    '</dialog>\n'
    '\n'
    '<script>\n'
    "const APP_VER = '__EXM_VERSION__';\n"
    'const DEVICE_CATEGORIES = [\n'
    "  ['switch', '开关 (switch)'],\n"
    "  ['light', '调光灯 (light)'],\n"
    "  ['cct_light', '色温吸顶灯 (cct_light)'],\n"
    "  ['rgb_light', '彩光灯 (rgb_light)'],\n"
    "  ['plug', '插座 (plug)'],\n"
    "  ['dimmer', '调光器 (dimmer)'],\n"
    "  ['sensor', '传感器 / 人在传感器 (sensor)'],\n"
    "  ['curtain', '窗帘 (curtain)'],\n"
    "  ['climate', '空调/温控 (climate)'],\n"
    '];\n'
    'const state = {\n'
    '  status: null,\n'
    "  statusEtag: '',\n"
    "  nextAddrHex: '0x0010',\n"
    '  devicesByDid: {},\n'
    '  refreshInFlight: false,\n'
    '  pollTimer: null,\n'
    '  pollErrorCount: 0,\n'
    '  dirty: { meshKeys: false, mqtt: false },\n'
    '  lastHtml: {},\n'
    '  lastText: {},\n'
    '  lastEvtId: 0,\n'
    '  clearedEvtId: 0,\n'
    '  evtInit: false,\n'
    '  evtEmpty: true,\n'
    '  logPaused: false,\n'
    '  provRunning: false,\n'
    '  sse: null,\n'
    '  sseHealthy: false,\n'
    '  sseRefreshTimer: null,\n'
    '  _scrollActive: false,\n'
    '  _scrollTimer: null,\n'
    '  _pendingStatus: null,\n'
    "  activeTab: 'devices',\n"
    '  staleTabs: { devices: false, onboard: false, deploy: false, system: false },\n'
    '  deployPreviewsLoaded: false,\n'
    "  espMode: 'full',\n"
    "  espSource: 'github',\n"
    "  espSyntax: 'actions',\n"
    "  espYaml: '',\n"
    "  espApiKey: '',\n"
    "  dockerYaml: '',\n"
    "  dockerPsk: '',\n"
    '  authRequired: false,\n'
    '  _authPromise: null,\n'
    '  _authResolve: null,\n'
    '};\n'
    'const $ = id => document.getElementById(id);\n'
    'const ESC_MAP = {\'&\':\'&amp;\',\'<\':\'&lt;\',\'>\':\'&gt;\',\'"\':\'&quot;\'};\n'
    '\n'
    '{\n'
    '  const optsHtml = DEVICE_CATEGORIES.map(([v, label]) => `<option value="${v}">${label}</option>`).join(\'\');\n'
    "  for(const id of ['dCat', 'learnCat', 'provCat']){\n"
    '    const sel = $(id);\n'
    '    if(sel) sel.innerHTML = optsHtml;\n'
    '  }\n'
    "  const fCat = $('devCatFilter');\n"
    '  if(fCat) fCat.innerHTML = \'<option value="">全部类型</option>\' + optsHtml;\n'
    '}\n'
    '\n'
    'function apiUrl(p){\n'
    "  const clean = String(p || '').replace(/^\\/+/, '');\n"
    '  const hrefNoQuery = window.location.href.split(/[?#]/)[0];\n'
    "  const base = window.location.pathname.endsWith('.html')\n"
    '    ? hrefNoQuery\n'
    "    : (hrefNoQuery.endsWith('/') ? hrefNoQuery : (hrefNoQuery + '/'));\n"
    '  return new URL(clean, base).toString();\n'
    '}\n'
    '\n'
    "function promptForAuth(errMsg=''){\n"
    "  const dlg = $('authDialog');\n"
    '  if(!dlg) return Promise.resolve(false);\n'
    '  state.authRequired = true;\n'
    '  clearPollTimer();\n'
    '  closeSse();\n'
    "  const msgEl = $('authMsg');\n"
    "  if(msgEl) msgEl.textContent = errMsg || '';\n"
    '  if(state._authPromise) return state._authPromise;\n'
    '  state._authPromise = new Promise(resolve => {\n'
    '    state._authResolve = resolve;\n'
    '  });\n'
    "  if(!dlg.open && typeof dlg.showModal === 'function'){\n"
    "    try{ dlg.showModal(); }catch(_e){ dlg.setAttribute('open', ''); }\n"
    '  }\n'
    "  const inp = $('authTokenInput');\n"
    '  if(inp) setTimeout(() => inp.focus(), 0);\n'
    '  return state._authPromise;\n'
    '}\n'
    '\n'
    'function finishAuthSuccess(){\n'
    '  state.authRequired = false;\n'
    "  const dlg = $('authDialog');\n"
    "  if(dlg && dlg.open && typeof dlg.close === 'function') dlg.close();\n"
    "  const inp = $('authTokenInput');\n"
    "  if(inp) inp.value = '';\n"
    "  const msgEl = $('authMsg');\n"
    "  if(msgEl) msgEl.textContent = '';\n"
    '  const resolve = state._authResolve;\n'
    '  state._authResolve = null;\n'
    '  state._authPromise = null;\n'
    "  if(typeof connectSse === 'function') connectSse();\n"
    "  if(typeof scheduleNextPoll === 'function') scheduleNextPoll();\n"
    '  if(resolve) resolve(true);\n'
    '}\n'
    '\n'
    'async function api(url, opts={}){\n'
    "  const method = (opts.method || 'GET').toUpperCase();\n"
    "  const isStatus = method === 'GET' && url === 'api/status';\n"
    "  const isAuthCall = String(url || '').replace(/^\\/+/, '') === 'api/auth/session';\n"
    '  const headers = { ...(opts.headers || {}) };\n'
    "  if(method !== 'GET' && method !== 'HEAD' && !headers['Content-Type']) headers['Content-Type'] = 'application/json';\n"
    "  if(isStatus && state.statusEtag) headers['If-None-Match'] = state.statusEtag;\n"
    "  const ctrl = (!opts.signal && typeof AbortController !== 'undefined') ? new AbortController() : null;\n"
    '  const tmoId = ctrl ? setTimeout(() => ctrl.abort(), 15000) : null;\n'
    '  let r;\n'
    '  try{\n'
    '    r = await fetch(apiUrl(url), {\n'
    "      credentials: 'same-origin',\n"
    '      ...opts,\n'
    '      headers,\n'
    '      ...(ctrl ? { signal: ctrl.signal } : {}),\n'
    '    });\n'
    '  }finally{\n'
    '    if(tmoId !== null) clearTimeout(tmoId);\n'
    '  }\n'
    '  if(r.status === 401 && !isAuthCall && !opts._authRetried){\n'
    '    const ok = await promptForAuth();\n'
    '    if(ok) return api(url, { ...opts, _authRetried: true });\n'
    '  }\n'
    '  if(isStatus && r.status === 304) return null;\n'
    '  if(isStatus){\n'
    "    const etag = r.headers.get('ETag');\n"
    '    if(etag) state.statusEtag = etag;\n'
    '  }\n'
    '  const text = await r.text();\n'
    '  let j = null;\n'
    '  try{\n'
    '    j = text ? JSON.parse(text) : {};\n'
    '  }catch(_err){\n'
    "    throw new Error(`HTTP ${r.status}: ${text.slice(0, 120) || r.statusText || '非 JSON 响应'}`);\n"
    '  }\n'
    "  if(!r.ok) throw new Error((j && j.error) || ('HTTP ' + r.status));\n"
    '  return j;\n'
    '}\n'
    '\n'
    'function setHtmlIfChanged(id, html){\n'
    '  if(state.lastHtml[id] === html) return;\n'
    '  const el = $(id);\n'
    '  if(!el) return;\n'
    '  el.innerHTML = html;\n'
    '  state.lastHtml[id] = html;\n'
    '  delete state.lastText[id];\n'
    '}\n'
    '\n'
    'function setTextIfChanged(id, text){\n'
    '  if(state.lastText[id] === text) return;\n'
    '  const el = $(id);\n'
    '  if(!el) return;\n'
    '  el.textContent = text;\n'
    '  state.lastText[id] = text;\n'
    '  delete state.lastHtml[id];\n'
    '}\n'
    '\n'
    'function esc(s){\n'
    '  return String(s ?? \'\').replace(/[&<>"]/g, c => ESC_MAP[c]);\n'
    '}\n'
    '\n'
    'function fmtHexAddr(n){\n'
    "  return '0x' + Number(n || 0).toString(16).toUpperCase().padStart(4, '0');\n"
    '}\n'
    '\n'
    'function isGroupAddr(n){\n'
    '  const v = Number(n);\n'
    '  return Number.isInteger(v) && v >= 0xc000 && v <= 0xfeff;\n'
    '}\n'
    '\n'
    'function parseAddrClient(raw, allowGroup=false){\n'
    "  const s = String(raw || '').trim().toLowerCase();\n"
    '  if(!s) return null;\n'
    "  const n = s.startsWith('0x') ? (/^0x[0-9a-f]+$/.test(s) ? parseInt(s, 16) : NaN) : (/^\\d+$/.test(s) ? parseInt(s, 10) : NaN);\n"
    '  if(!Number.isInteger(n)) return null;\n'
    '  if(n >= 1 && n <= 0x7fff) return n;\n'
    '  if(allowGroup && isGroupAddr(n)) return n;\n'
    '  return null;\n'
    '}\n'
    '\n'
    'function setMsg(id, text, isErr=false){\n'
    '  const el = $(id);\n'
    '  if(!el) return;\n'
    '  el.textContent = text;\n'
    "  el.classList.toggle('err', !!isErr);\n"
    '}\n'
    '\n'
    '/* --- Accessible Copy helper (Modern Web Guidance) --- */\n'
    'const _copyTimers = new WeakMap();\n'
    "let _lastCopyMsg = '';\n"
    '\n'
    'function legacyCopy(text){\n'
    '  const prev = document.activeElement;\n'
    "  const field = Object.assign(document.createElement('textarea'), { value: text });\n"
    "  field.setAttribute('readonly', '');\n"
    "  field.style.cssText = 'position:fixed;inset-block-start:0;opacity:0';\n"
    '  document.body.append(field);\n'
    '  field.select();\n'
    '  try{\n'
    "    return typeof document.execCommand === 'function' && document.execCommand('copy');\n"
    '  }finally{\n'
    '    field.remove();\n'
    "    if(prev && typeof prev.focus === 'function') prev.focus({ preventScroll: true });\n"
    '  }\n'
    '}\n'
    '\n'
    'function reportCopyStatus(button, ok, liveEl){\n'
    "  const tip = liveEl || (button && button.nextElementSibling && button.nextElementSibling.getAttribute('role') === 'status' ? button.nextElementSibling : null);\n"
)
_STR__RAW_INDEX_HTML_4 = (
    '  clearTimeout(_copyTimers.get(button));\n'
    "  button.removeAttribute('data-copied');\n"
    "  button.removeAttribute('data-failed');\n"
    "  let msg = ok ? '已复制' : '复制失败';\n"
    "  if(msg === _lastCopyMsg) msg += '\\u00A0';\n"
    '  _lastCopyMsg = msg;\n'
    '  void button.offsetWidth;\n'
    "  button.setAttribute(ok ? 'data-copied' : 'data-failed', '');\n"
    '  if(tip){\n'
    "    tip.textContent = '';\n"
    '    requestAnimationFrame(() => { tip.textContent = msg; });\n'
    '  }\n'
    '  _copyTimers.set(button, setTimeout(() => {\n'
    "    button.removeAttribute('data-copied');\n"
    "    button.removeAttribute('data-failed');\n"
    "    if(tip) tip.textContent = '';\n"
    '  }, 2000));\n'
    '}\n'
    '\n'
    "async function copyTextWithFeedback(button, text, statusMsgId=''){\n"
    "  const val = String(text || '');\n"
    '  if(!val){\n'
    '    reportCopyStatus(button, false);\n'
    "    if(statusMsgId) setMsg(statusMsgId, '无可复制内容', true);\n"
    '    return false;\n'
    '  }\n'
    '  let ok = false;\n'
    '  if(navigator.clipboard && window.isSecureContext){\n'
    '    try{\n'
    '      await navigator.clipboard.writeText(val);\n'
    '      ok = true;\n'
    '    }catch(_e){\n'
    '      ok = legacyCopy(val);\n'
    '    }\n'
    '  }else{\n'
    '    ok = legacyCopy(val);\n'
    '  }\n'
    '  reportCopyStatus(button, ok);\n'
    '  if(statusMsgId){\n'
    "    setMsg(statusMsgId, ok ? '已复制到剪贴板' : '浏览器限制自动复制，请手动全选复制', !ok);\n"
    '  }\n'
    '  return ok;\n'
    '}\n'
    '\n'
    '/* --- Accessible Tablist + hidden="until-found" + beforematch --- */\n'
    'const tabButtons = Array.from(document.querySelectorAll(\'.tablist [role="tab"]\'));\n'
    'const tabPanels = Array.from(document.querySelectorAll(\'.tabpanels > [role="tabpanel"]\'));\n'
    '\n'
    'function selectTab(tabKey, { focusTab = false, scrollTab = true } = {}){\n'
    "  const targetId = 'tab-' + tabKey;\n"
    '  let matchedBtn = null;\n'
    '  for(const btn of tabButtons){\n'
    '    const active = btn.dataset.tab === tabKey;\n'
    "    btn.setAttribute('aria-selected', active ? 'true' : 'false');\n"
    "    btn.setAttribute('tabindex', active ? '0' : '-1');\n"
    '    if(active) matchedBtn = btn;\n'
    '  }\n'
    '  for(const panel of tabPanels){\n'
    '    const active = panel.id === targetId;\n'
    '    if(active){\n'
    "      panel.removeAttribute('hidden');\n"
    "      panel.setAttribute('tabindex', '0');\n"
    '    }else{\n'
    "      panel.hidden = 'until-found';\n"
    "      panel.removeAttribute('tabindex');\n"
    '    }\n'
    '  }\n'
    '  state.activeTab = tabKey;\n'
    "  if(tabKey === 'deploy' && !state.deployPreviewsLoaded){\n"
    '    state.deployPreviewsLoaded = true;\n'
    '    generateEspYamlPreview();\n'
    '    generateDockerPreview();\n'
    '  }\n'
    '  if(state.status && state.staleTabs[tabKey]){\n'
    '    state.staleTabs[tabKey] = false;\n'
    '    renderTabSection(state.status, tabKey);\n'
    '  }\n'
    '  if(matchedBtn){\n'
    "    if(scrollTab && typeof matchedBtn.scrollIntoView === 'function'){\n"
    "      try{ matchedBtn.scrollIntoView({ block: 'nearest', inline: 'nearest', container: 'nearest' }); }\n"
    "      catch(_e){ matchedBtn.scrollIntoView({ block: 'nearest', inline: 'nearest' }); }\n"
    '    }\n'
    '    if(focusTab) matchedBtn.focus();\n'
    '  }\n'
    '}\n'
    '\n'
    'const tablistEl = document.querySelector(\'.tablist[role="tablist"]\');\n'
    'if(tablistEl){\n'
    "  tablistEl.addEventListener('click', e => {\n"
    '    const btn = e.target.closest(\'[role="tab"]\');\n'
    '    if(btn && btn.dataset.tab) selectTab(btn.dataset.tab);\n'
    '  });\n'
    "  tablistEl.addEventListener('keydown', e => {\n"
    '    const idx = tabButtons.indexOf(document.activeElement);\n'
    '    if(idx < 0) return;\n'
    '    let nextIdx = -1;\n'
    "    if(e.key === 'ArrowRight') nextIdx = (idx + 1) % tabButtons.length;\n"
    "    else if(e.key === 'ArrowLeft') nextIdx = (idx - 1 + tabButtons.length) % tabButtons.length;\n"
    "    else if(e.key === 'Home') nextIdx = 0;\n"
    "    else if(e.key === 'End') nextIdx = tabButtons.length - 1;\n"
    '    if(nextIdx >= 0){\n'
    '      e.preventDefault();\n'
    '      selectTab(tabButtons[nextIdx].dataset.tab, { focusTab: true });\n'
    '    }\n'
    '  });\n'
    '}\n'
    "const tabpanelsContainer = document.querySelector('.tabpanels');\n"
    'if(tabpanelsContainer){\n'
    "  tabpanelsContainer.addEventListener('beforematch', e => {\n"
    '    const panel = e.target && e.target.closest ? e.target.closest(\'[role="tabpanel"]\') : null;\n'
    "    if(panel && panel.id && panel.id.startsWith('tab-')){\n"
    '      selectTab(panel.id.slice(4), { focusTab: false });\n'
    '    }\n'
    '  });\n'
    '}\n'
    '\n'
    '/* --- Scroll-deferred re-renders (_scrollActive timer) --- */\n'
    'function markScrollActive(){\n'
    '  state._scrollActive = true;\n'
    '  if(state._scrollTimer) clearTimeout(state._scrollTimer);\n'
    '  state._scrollTimer = setTimeout(() => {\n'
    '    state._scrollActive = false;\n'
    '    state._scrollTimer = null;\n'
    '    if(state._pendingStatus){\n'
    '      const pending = state._pendingStatus;\n'
    '      state._pendingStatus = null;\n'
    '      applyStatus(pending);\n'
    '    }\n'
    '  }, 320);\n'
    '}\n'
    "window.addEventListener('scroll', markScrollActive, { passive: true });\n"
    "document.addEventListener('scroll', e => {\n"
    "  if(e.target && e.target.classList && (e.target.classList.contains('table-wrapper') || e.target.classList.contains('log'))){\n"
    '    markScrollActive();\n'
    '  }\n'
    '}, { capture: true, passive: true });\n'
    '\n'
    '/* --- Signal Quality & RSSI helpers --- */\n'
    'function rssiQualityBadge(rssi){\n'
    '  const n = Number(rssi);\n'
    '  if(!Number.isFinite(n) || n === 0) return \'<span class="pill">--</span>\';\n'
    '  if(n >= -65) return `<span class="pill ok">${Math.round(n)} dBm · 强</span>`;\n'
    '  if(n >= -80) return `<span class="pill info">${Math.round(n)} dBm · 良</span>`;\n'
    '  return `<span class="pill warn">${Math.round(n)} dBm · 弱</span>`;\n'
    '}\n'
    '\n'
    'function fmtAgeShort(ageS){\n'
    '  const a = Number(ageS);\n'
    "  if(!Number.isFinite(a) || a < 0) return '';\n"
    '  if(a < 60) return `${Math.round(a)}s前`;\n'
    '  if(a < 3600) return `${Math.round(a / 60)}m前`;\n'
    '  return `${Math.round(a / 3600)}h前`;\n'
    '}\n'
    '\n'
    'function bestRssiForKeys(s, keys){\n'
    '  const rssiRoot = (s && s.pool && s.pool.device_rssi) || {};\n'
    '  let best = null;\n'
    "  let bestProxy = '';\n"
    '  for(const k of keys){\n'
    '    if(!k) continue;\n'
    '    const pmap = rssiRoot[k];\n'
    "    if(!pmap || typeof pmap !== 'object') continue;\n"
    '    for(const [pkey, sample] of Object.entries(pmap)){\n'
    "      if(!sample || typeof sample !== 'object') continue;\n"
    '      const val = Number(sample.ema_rssi ?? sample.last_rssi);\n'
    '      if(!Number.isFinite(val)) continue;\n'
    '      if(!best || val > Number(best.ema_rssi ?? best.last_rssi)){\n'
    '        best = sample;\n'
    '        bestProxy = pkey;\n'
    '      }\n'
    '    }\n'
    '  }\n'
    '  return best ? { proxy: bestProxy, ...best } : null;\n'
    '}\n'
    '\n'
    "function formatSignalCell(sample, fallbackProxy=''){\n"
    '  if(!sample){\n'
    '    return fallbackProxy ? `<span class="muted mono">${esc(fallbackProxy)}</span>` : \'<span class="muted">暂无链路采样</span>\';\n'
    '  }\n'
    '  const rssi = sample.ema_rssi ?? sample.last_rssi;\n'
    '  const age = fmtAgeShort(sample.age_s);\n'
    "  const src = sample.source ? String(sample.source) : '';\n"
    "  const meta = [sample.proxy || fallbackProxy, src, age].filter(Boolean).join(' · ');\n"
    '  return `<div>${rssiQualityBadge(rssi)}</div>${meta ? `<div class="muted mono" style="margin-top:3px">${esc(meta)}</div>` : \'\'}`;\n'
    '}\n'
    '\n'
    '/* --- Device Spec Helpers --- */\n'
    'function normalizeCurtainObj(c){\n'
    '  const src = c || {};\n'
    "  const intOr = (v, def) => (v === null ? null : (Number.isInteger(Number(v)) && v !== undefined && v !== '' ? Number(v) : def));\n"
    '  return {\n'
    '    siid: Number.isInteger(Number(src.siid)) && src.siid ? Number(src.siid) : 2,\n'
    '    motorPiid: intOr(src.motor_control_piid, 1),\n'
    '    targetPiid: intOr(src.target_position_piid, 2),\n'
    '    currentPiid: intOr(src.current_position_piid, 3),\n'
    '    statusPiid: src.status_piid === null || src.status_piid === undefined ? null : Number(src.status_piid),\n'
    '    openVal: Number.isInteger(Number(src.open_val)) && src.open_val !== undefined ? Number(src.open_val) : 1,\n'
    '    closeVal: Number.isInteger(Number(src.close_val)) && src.close_val !== undefined ? Number(src.close_val) : 2,\n'
    '    stopVal: Number.isInteger(Number(src.stop_val)) && src.stop_val !== undefined ? Number(src.stop_val) : 0,\n'
    '    openingVal: Number.isInteger(Number(src.opening_val)) && src.opening_val !== undefined ? Number(src.opening_val) : 1,\n'
    '    closingVal: Number.isInteger(Number(src.closing_val)) && src.closing_val !== undefined ? Number(src.closing_val) : 2,\n'
    '    stoppedVal: Number.isInteger(Number(src.stopped_val)) && src.stopped_val !== undefined ? Number(src.stopped_val) : 0,\n'
    '  };\n'
    '}\n'
    '\n'
    'function curtainSpec(d){\n'
    '  return normalizeCurtainObj((d && d.spec && d.spec.curtain) || (d && d.curtain) || {});\n'
    '}\n'
    '\n'
    'function curtainSpecsFor(d){\n'
    '  if(d && d.spec && Array.isArray(d.spec.curtains) && d.spec.curtains.length){\n'
    '    return d.spec.curtains.map(normalizeCurtainObj);\n'
    '  }\n'
    "  if(d && d.category === 'curtain'){\n"
    '    return [curtainSpec(d)];\n'
    '  }\n'
    '  return [];\n'
    '}\n'
    '\n'
    'function normalizePairs(raw){\n'
    '  const out = [];\n'
    '  const seen = new Set();\n'
    '  const pushPair = (v, lbl) => {\n'
    '    const n = Number(v);\n'
    "    const s = String(lbl ?? '').trim();\n"
    '    if(Number.isInteger(n) && s && !seen.has(n)){\n'
    '      seen.add(n);\n'
    '      out.push({ value: n, label: s });\n'
    '    }\n'
    '  };\n'
    '  if(Array.isArray(raw)){\n'
    '    for(const item of raw){\n'
    "      if(item && typeof item === 'object' && !Array.isArray(item) && 'value' in item && ('label' in item || 'mode' in item)){\n"
    "        pushPair(item.value, 'label' in item ? item.label : item.mode);\n"
    '      }else if(Array.isArray(item) && item.length >= 2){\n'
    '        if(Number.isInteger(Number(item[0]))) pushPair(item[0], item[1]);\n'
    '        else pushPair(item[1], item[0]);\n'
    '      }\n'
    '    }\n'
    "  }else if(raw && typeof raw === 'object'){\n"
    '    for(const [k, v] of Object.entries(raw)){\n'
    '      if(/^-?\\d+$/.test(k)) pushPair(k, v);\n'
    '      else pushPair(v, k);\n'
    '    }\n'
    '  }\n'
    '  return out;\n'
    '}\n'
    '\n'
    'function u32ToHexColor(val){\n'
    '  const n = Number(val);\n'
    "  if(!Number.isFinite(n)) return '#ffffff';\n"
    "  return '#' + (Math.round(n) & 0xffffff).toString(16).padStart(6, '0');\n"
    '}\n'
    '\n'
    'function fmtAddrSpan(pri, ele){\n'
    '  const p = Number(pri) || 0;\n'
    '  const n = Math.max(1, Number(ele) || 1);\n'
    '  const start = fmtHexAddr(p);\n'
    '  if(n === 1) return `${start} (${p})`;\n'
    '  return `${start}–${fmtHexAddr(p + n - 1)} (${p})`;\n'
    '}\n'
    '\n'
    'function lightRanges(d){\n'
    '  const sp = d && d.spec;\n'
    '  const br = sp && Array.isArray(sp.brightness_range) && sp.brightness_range.length >= 2 ? sp.brightness_range : null;\n'
    '  const cr = sp && Array.isArray(sp.color_temp_range) && sp.color_temp_range.length >= 2 ? sp.color_temp_range : null;\n'
    '  const briMin = br && Number(br[0]) >= 0 ? Number(br[0]) : 1;\n'
    '  const briMax = br && Number(br[1]) >= 1 ? Number(br[1]) : 100;\n'
    '  const ctMin = cr && Number(cr[0]) >= 1000 && Number(cr[1]) > Number(cr[0]) ? Number(cr[0]) : 2700;\n'
    '  const ctMax = cr && Number(cr[0]) >= 1000 && Number(cr[1]) > Number(cr[0]) ? Number(cr[1]) : 6500;\n'
    '  return { briMin, briMax, ctMin, ctMax };\n'
    '}\n'
    '\n'
    'function lightSpecsFor(d){\n'
    '  if(d && d.spec && Array.isArray(d.spec.lights) && d.spec.lights.length){\n'
    '    return d.spec.lights.map(ls => {\n'
    '      const br = Array.isArray(ls.brightness_range) && ls.brightness_range.length >= 2 ? ls.brightness_range : null;\n'
    '      const cr = Array.isArray(ls.color_temp_range) && ls.color_temp_range.length >= 2 ? ls.color_temp_range : null;\n'
    '      return {\n'
    '        siid: Number(ls.siid) || 2,\n'
    '        onPiid: ls.on_piid === null || ls.on_piid === undefined ? null : Number(ls.on_piid),\n'
    '        briPiid: ls.brightness_piid === null || ls.brightness_piid === undefined ? null : Number(ls.brightness_piid),\n'
    '        ctPiid: ls.color_temp_piid === null || ls.color_temp_piid === undefined ? null : Number(ls.color_temp_piid),\n'
    '        colorPiid: ls.color_piid === null || ls.color_piid === undefined ? null : Number(ls.color_piid),\n'
    '        modePiid: ls.mode_piid === null || ls.mode_piid === undefined ? null : Number(ls.mode_piid),\n'
    '        briMin: br && Number(br[0]) >= 0 ? Number(br[0]) : 1,\n'
    '        briMax: br && Number(br[1]) >= 1 ? Number(br[1]) : 100,\n'
    '        ctMin: cr && Number(cr[0]) >= 1000 && Number(cr[1]) > Number(cr[0]) ? Number(cr[0]) : 2700,\n'
    '        ctMax: cr && Number(cr[0]) >= 1000 && Number(cr[1]) > Number(cr[0]) ? Number(cr[1]) : 6500,\n'
    '        effects: normalizePairs(ls.effects),\n'
    '      };\n'
    '    });\n'
    '  }\n'
    "  if(d && (d.category.includes('light') || d.category === 'dimmer')){\n"
    '    const { briMin, briMax, ctMin, ctMax } = lightRanges(d);\n'
    '    return [{\n'
    '      siid: 2,\n'
    '      onPiid: 1,\n'
    '      briPiid: 2,\n'
    "      ctPiid: d.category === 'cct_light' ? 3 : null,\n"
    '      colorPiid: null,\n'
    '      modePiid: null,\n'
    '      briMin,\n'
    '      briMax,\n'
    '      ctMin,\n'
    '      ctMax,\n'
    '      effects: [],\n'
    '    }];\n'
    '  }\n'
    '  return [];\n'
    '}\n'
    '\n'
    'function climateSpecsFor(d){\n'
    '  if(d && d.spec && Array.isArray(d.spec.climates) && d.spec.climates.length){\n'
    '    return d.spec.climates.map(cl => {\n'
    '      const siid = Number(cl.siid) || 2;\n'
    '      const tr = Array.isArray(cl.temp_range) && cl.temp_range.length >= 2 ? cl.temp_range : [16, 30, 1];\n'
    '      const curPiid = cl.current_temp_piid === null || cl.current_temp_piid === undefined ? null : Number(cl.current_temp_piid);\n'
    '      const curSiid = cl.current_temp_siid === null || cl.current_temp_siid === undefined ? (curPiid !== null ? siid : null) : Number(cl.current_temp_siid);\n'
    '      const fanPiid = cl.fan_piid === null || cl.fan_piid === undefined ? null : Number(cl.fan_piid);\n'
    '      const fanSiid = cl.fan_siid === null || cl.fan_siid === undefined ? (fanPiid !== null ? siid : null) : Number(cl.fan_siid);\n'
    '      return {\n'
    '        siid,\n'
    '        onPiid: cl.on_piid === null || cl.on_piid === undefined ? null : Number(cl.on_piid),\n'
    '        modePiid: cl.mode_piid === null || cl.mode_piid === undefined ? null : Number(cl.mode_piid),\n'
    '        targetTempPiid: cl.target_temp_piid === null || cl.target_temp_piid === undefined ? null : Number(cl.target_temp_piid),\n'
    '        currentTempSiid: curSiid,\n'
    '        currentTempPiid: curPiid,\n'
    '        fanSiid,\n'
    '        fanPiid,\n'
    '        tMin: Number(tr[0]) || 16,\n'
    '        tMax: Number(tr[1]) || 32,\n'
    '        tStep: Number(tr[2]) > 0 ? Number(tr[2]) : 1,\n'
    '        hvacModes: normalizePairs(cl.hvac_modes),\n'
    '        fanModes: normalizePairs(cl.fan_modes),\n'
    '      };\n'
    '    });\n'
    '  }\n'
    "  if(d && d.category === 'climate'){\n"
    '    return [{\n'
    '      siid: 2,\n'
    '      onPiid: 1,\n'
    '      modePiid: 2,\n'
    '      targetTempPiid: 4,\n'
    '      currentTempSiid: null,\n'
    '      currentTempPiid: null,\n'
    '      fanSiid: null,\n'
    '      fanPiid: null,\n'
    '      tMin: 16,\n'
    '      tMax: 32,\n'
    '      tStep: 1,\n'
    '      hvacModes: [\n'
    "        { value: 0, label: 'auto' },\n"
    "        { value: 1, label: 'cool' },\n"
    "        { value: 2, label: 'dry' },\n"
    "        { value: 3, label: 'heat' },\n"
    "        { value: 4, label: 'fan_only' },\n"
    '      ],\n'
    '      fanModes: [],\n'
    '    }];\n'
    '  }\n'
    '  return [];\n'
    '}\n'
    '\n'
    'function fmtValues(d){\n'
    '  const vals = d.values || {};\n'
    '  const keys = Object.keys(vals);\n'
    '  if(!keys.length && !d.last_event) return \'<span class="muted">暂无上报</span>\';\n'
    "  if(d.category === 'sensor'){\n"
    '    const pills = [];\n'
    "    if('2:1' in vals){\n"
    "      const occ = !!vals['2:1'];\n"
    '      pills.push(`<span class="pill ${occ ? \'ok\' : \'\'}">${occ ? \'有人 / 触发\' : \'无人 / 正常\'}</span>`);\n'
    '    }\n'
    '    for(const k of keys){\n'
    "      if(k === '2:1') continue;\n"
    '      pills.push(`<span class="pill mono">${esc(k)}=${esc(vals[k])}</span>`);\n'
    '    }\n'
    '    if(d.last_event) pills.push(`<span class="pill info">事件 ${esc(d.last_event)}</span>`);\n'
    '    return `<div class="btn-group">${pills.join(\'\')}</div>`;\n'
    '  }\n'
    '  const parts = [];\n'
    '  const curtains = curtainSpecsFor(d);\n'
    '  const lights = lightSpecsFor(d);\n'
    '  const climates = climateSpecsFor(d);\n'
    '  if(climates.length){\n'
    '    climates.forEach((cl, i) => {\n'
    "      const tag = climates.length > 1 ? `温控${i+1}:` : '';\n"
    '      if(cl.onPiid !== null && `${cl.siid}:${cl.onPiid}` in vals){\n'
    "        parts.push(tag + (vals[`${cl.siid}:${cl.onPiid}`] ? '开' : '关'));\n"
    '      }\n'
    '      if(cl.modePiid !== null && `${cl.siid}:${cl.modePiid}` in vals){\n'
    '        const mv = Number(vals[`${cl.siid}:${cl.modePiid}`]);\n'
    '        const found = cl.hvacModes.find(m => m.value === mv);\n'
    '        parts.push(`模式 ${found ? found.label : mv}`);\n'
    '      }\n'
    '      if(cl.targetTempPiid !== null && `${cl.siid}:${cl.targetTempPiid}` in vals){\n'
    '        parts.push(`目标 ${vals[`${cl.siid}:${cl.targetTempPiid}`]}°C`);\n'
    '      }\n'
    '      if(cl.currentTempPiid !== null && `${cl.currentTempSiid}:${cl.currentTempPiid}` in vals){\n'
    '        parts.push(`室温 ${vals[`${cl.currentTempSiid}:${cl.currentTempPiid}`]}°C`);\n'
    '      }\n'
    '    });\n'
    '  }\n'
    '  if(curtains.length){\n'
    '    curtains.forEach((c, i) => {\n'
    "      const tag = curtains.length > 1 ? `窗帘${i+1}:` : '';\n"
    "      const curKey = c.currentPiid !== null ? `${c.siid}:${c.currentPiid}` : '';\n"
    "      const tgtKey = c.targetPiid !== null ? `${c.siid}:${c.targetPiid}` : '';\n"
    '      const posRaw = (curKey && curKey in vals) ? vals[curKey] : ((tgtKey && tgtKey in vals) ? vals[tgtKey] : null);\n'
    '      if(posRaw !== null && posRaw !== undefined){\n'
    '        parts.push(`${tag}位置 ${posRaw}%`);\n'
    '      }\n'
    '      if(c.statusPiid !== null){\n'
    '        const stKey = `${c.siid}:${c.statusPiid}`;\n'
    '        if(stKey in vals){\n'
    '          const sv = Number(vals[stKey]);\n'
    '          if(sv === c.openingVal) parts.push(`${tag}打开中`);\n'
    '          else if(sv === c.closingVal) parts.push(`${tag}关闭中`);\n'
    '          else if(sv === c.stoppedVal) parts.push(`${tag}已停止`);\n'
)
_STR__RAW_INDEX_HTML_5 = (
    '        }\n'
    '      }\n'
    '    });\n'
    '  }\n'
    '  if(lights.length){\n'
    '    lights.forEach((ls, i) => {\n'
    "      const tag = lights.length > 1 ? `灯${i+1}:` : '';\n"
    "      const onKey = ls.onPiid !== null ? `${ls.siid}:${ls.onPiid}` : '';\n"
    "      const briKey = ls.briPiid !== null ? `${ls.siid}:${ls.briPiid}` : '';\n"
    "      const ctKey = ls.ctPiid !== null ? `${ls.siid}:${ls.ctPiid}` : '';\n"
    "      const colKey = ls.colorPiid !== null ? `${ls.siid}:${ls.colorPiid}` : '';\n"
    "      const modeKey = ls.modePiid !== null ? `${ls.siid}:${ls.modePiid}` : '';\n"
    "      if(onKey && onKey in vals) parts.push(tag + (vals[onKey] ? '开' : '关'));\n"
    '      if(briKey && briKey in vals){\n'
    '        const rawBri = Number(vals[briKey]);\n'
    '        const pct = Number.isFinite(rawBri) ? Math.round(rawBri * 100 / ls.briMax) : vals[briKey];\n'
    '        parts.push(`${tag}亮度 ${pct}%`);\n'
    '      }\n'
    '      if(ctKey && ctKey in vals) parts.push(`色温 ${vals[ctKey]}K`);\n'
    '      if(colKey && colKey in vals) parts.push(`RGB ${u32ToHexColor(vals[colKey])}`);\n'
    '      if(modeKey && modeKey in vals && ls.effects.length){\n'
    '        const mv = Number(vals[modeKey]);\n'
    '        const eff = ls.effects.find(e => e.value === mv);\n'
    '        parts.push(`灯效 ${eff ? eff.label : mv}`);\n'
    '      }\n'
    '    });\n'
    '  }\n'
    '  if(!climates.length && !curtains.length && !lights.length){\n'
    '    const channels = Array.isArray(d.channels) && d.channels.length\n'
    '      ? d.channels\n'
    '      : Array.from({length: Math.max(1, d.ele_num || 1)}, (_, i) => 2 + i);\n'
    '    channels.forEach((siid, i) => {\n'
    '      const k = `${siid}:1`;\n'
    '      if(k in vals){\n'
    "        const tag = channels.length > 1 ? (siid === 2 + i ? `第${i+1}路:` : `路${i+1}(s${siid}):`) : '';\n"
    "        parts.push(tag + (vals[k] ? '开' : '关'));\n"
    '      }\n'
    '    });\n'
    '  }\n'
    '  if(d.last_event) parts.push(`事件:${d.last_event}`);\n'
    '  return parts.length ? esc(parts.join(\' · \')) : `<span class="mono">${esc(JSON.stringify(vals))}</span>`;\n'
    '}\n'
    '\n'
    'function renderPrimaryControls(d){\n'
    "  if(d.category === 'sensor'){\n"
    '    return \'<span class="muted">传感器（自动同步到 HA binary_sensor / sensor）</span>\';\n'
    '  }\n'
    '  const did = esc(d.did);\n'
    '  const dName = esc(d.name || d.did);\n'
    '  const vals = d.values || {};\n'
    '  const rows = [];\n'
    '  const curtains = curtainSpecsFor(d);\n'
    '  const lights = lightSpecsFor(d);\n'
    '  const climates = climateSpecsFor(d);\n'
    '\n'
    '  if(climates.length){\n'
    '    climates.forEach((cl, i) => {\n'
    "      const pfx = climates.length > 1 ? `温控${i+1} ` : '';\n"
    '      const row1 = [];\n'
    '      if(cl.onPiid !== null){\n'
    '        row1.push(`<button type="button" class="sm ok" data-act="ctrl" data-did="${did}" data-siid="${cl.siid}" data-piid="${cl.onPiid}" data-val="true" aria-label="开启 ${dName} ${pfx}">${pfx}开</button>`);\n'
    '        row1.push(`<button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${cl.siid}" data-piid="${cl.onPiid}" data-val="false" aria-label="关闭 ${dName} ${pfx}">${pfx}关</button>`);\n'
    '      }\n'
    '      if(cl.modePiid !== null && cl.hvacModes.length){\n'
    '        const curMode = vals[`${cl.siid}:${cl.modePiid}`];\n'
    '        const opts = cl.hvacModes.map(m => `<option value="${m.value}"${Number(curMode) === m.value ? \' selected\' : \'\'}>${esc(m.label)}</option>`).join(\'\');\n'
    '        row1.push(`<select class="compact-sel" data-act="ctrl-select" data-did="${did}" data-siid="${cl.siid}" data-piid="${cl.modePiid}" aria-label="${dName} ${pfx}模式">${opts}</select>`);\n'
    '      }\n'
    '      if(cl.fanPiid !== null && cl.fanModes.length){\n'
    '        const curFan = vals[`${cl.fanSiid}:${cl.fanPiid}`];\n'
    '        const fOpts = cl.fanModes.map(f => `<option value="${f.value}"${Number(curFan) === f.value ? \' selected\' : \'\'}>${esc(f.label)}</option>`).join(\'\');\n'
    '        row1.push(`<select class="compact-sel" data-act="ctrl-select" data-did="${did}" data-siid="${cl.fanSiid}" data-piid="${cl.fanPiid}" aria-label="${dName} ${pfx}风速">${fOpts}</select>`);\n'
    '      }\n'
    '      if(row1.length) rows.push(`<div class="ctrl-row">${row1.join(\'\')}</div>`);\n'
    '      if(cl.targetTempPiid !== null){\n'
    '        const rawT = vals[`${cl.siid}:${cl.targetTempPiid}`];\n'
    '        const curT = Number.isFinite(Number(rawT)) ? Math.max(cl.tMin, Math.min(cl.tMax, Number(rawT))) : Math.round((cl.tMin + cl.tMax) / 2);\n'
    '        const keyT = `${did}_${cl.siid}_${cl.targetTempPiid}`;\n'
    '        rows.push(`<div class="ctrl-row">\n'
    '          <button type="button" class="sm" data-act="ctrl-step" data-did="${did}" data-siid="${cl.siid}" data-piid="${cl.targetTempPiid}" data-delta="-${cl.tStep}" data-target="${keyT}" aria-label="降低 ${dName} ${pfx}温度">-</button>\n'
    '          <input type="number" class="climate-temp-inp" min="${cl.tMin}" max="${cl.tMax}" step="${cl.tStep}" inputmode="decimal" value="${curT}" aria-label="${dName} ${pfx}目标温度" data-num-for="${keyT}">\n'
    '          <span class="muted">°C</span>\n'
    '          <button type="button" class="sm" data-act="ctrl-step" data-did="${did}" data-siid="${cl.siid}" data-piid="${cl.targetTempPiid}" data-delta="${cl.tStep}" data-target="${keyT}" aria-label="升高 ${dName} ${pfx}温度">+</button>\n'
    '          <button type="button" class="sm" data-act="ctrl-num" data-did="${did}" data-siid="${cl.siid}" data-piid="${cl.targetTempPiid}" aria-label="设置 ${dName} ${pfx}目标温度">设</button>\n'
    '        </div>`);\n'
    '      }\n'
    '    });\n'
    '  }\n'
    '\n'
    '  if(curtains.length){\n'
    '    curtains.forEach((c, i) => {\n'
    "      const pfx = curtains.length > 1 ? `窗帘${i+1} ` : '';\n"
    "      const curKey = c.currentPiid !== null ? `${c.siid}:${c.currentPiid}` : '';\n"
    "      const tgtKey = c.targetPiid !== null ? `${c.siid}:${c.targetPiid}` : '';\n"
    '      const posRaw = (curKey && curKey in vals) ? Number(vals[curKey]) : ((tgtKey && tgtKey in vals) ? Number(vals[tgtKey]) : 50);\n'
    '      const posClamped = Number.isFinite(posRaw) ? Math.max(0, Math.min(100, Math.round(posRaw))) : 50;\n'
    '      if(c.motorPiid !== null){\n'
    '        rows.push(`<div class="ctrl-row">\n'
    '          <button type="button" class="sm ok" data-act="ctrl" data-did="${did}" data-siid="${c.siid}" data-piid="${c.motorPiid}" data-val="${c.openVal}" aria-label="打开 ${dName} ${pfx}">${pfx}打开</button>\n'
    '          <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${c.siid}" data-piid="${c.motorPiid}" data-val="${c.stopVal}" aria-label="暂停 ${dName} ${pfx}">暂停</button>\n'
    '          <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${c.siid}" data-piid="${c.motorPiid}" data-val="${c.closeVal}" aria-label="关闭 ${dName} ${pfx}">关闭</button>\n'
    '        </div>`);\n'
    '      }else if(c.targetPiid !== null){\n'
    '        rows.push(`<div class="ctrl-row">\n'
    '          <button type="button" class="sm ok" data-act="ctrl" data-did="${did}" data-siid="${c.siid}" data-piid="${c.targetPiid}" data-val="100" aria-label="打开 ${dName} ${pfx}">${pfx}打开</button>\n'
    '          <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${c.siid}" data-piid="${c.targetPiid}" data-val="0" aria-label="关闭 ${dName} ${pfx}">关闭</button>\n'
    '        </div>`);\n'
    '      }\n'
    '      if(c.targetPiid !== null){\n'
    '        rows.push(`<div class="ctrl-row">\n'
    '          <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${c.siid}" data-piid="${c.targetPiid}" data-val="0" aria-label="${dName} ${pfx}位置 0%">0%</button>\n'
    '          <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${c.siid}" data-piid="${c.targetPiid}" data-val="50" aria-label="${dName} ${pfx}位置 50%">50%</button>\n'
    '          <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${c.siid}" data-piid="${c.targetPiid}" data-val="100" aria-label="${dName} ${pfx}位置 100%">100%</button>\n'
    '          <input type="number" class="curtain-pos-inp" min="0" max="100" step="1" inputmode="numeric" value="${posClamped}" aria-label="${dName} ${pfx}目标位置百分比" data-num-for="${did}_${c.siid}_${c.targetPiid}">\n'
    '          <span class="muted">%</span>\n'
    '          <button type="button" class="sm" data-act="ctrl-num" data-did="${did}" data-siid="${c.siid}" data-piid="${c.targetPiid}" aria-label="设置 ${dName} ${pfx}目标位置">设</button>\n'
    '        </div>`);\n'
    '      }\n'
    '    });\n'
    '  }\n'
    '\n'
    '  if(lights.length){\n'
    '    lights.forEach((ls, i) => {\n'
    "      const pfx = lights.length > 1 ? `灯${i+1} ` : '';\n"
    '      const row1 = [];\n'
    '      if(ls.onPiid !== null){\n'
    '        row1.push(`<button type="button" class="sm ok" data-act="ctrl" data-did="${did}" data-siid="${ls.siid}" data-piid="${ls.onPiid}" data-val="true">${pfx}开</button>`);\n'
    '        row1.push(`<button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${ls.siid}" data-piid="${ls.onPiid}" data-val="false">${pfx}关</button>`);\n'
    '      }\n'
    '      if(ls.briPiid !== null){\n'
    '        const rawBri = Number((vals[`${ls.siid}:${ls.briPiid}`]) ?? Math.round(ls.briMax * 0.5));\n'
    '        const briPct = Math.max(0, Math.min(100, Math.round(rawBri * 100 / ls.briMax)));\n'
    '        const b20 = Math.max(ls.briMin, Math.round(ls.briMax * 0.2));\n'
    '        const b60 = Math.max(ls.briMin, Math.round(ls.briMax * 0.6));\n'
    '        row1.push(`<button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${ls.siid}" data-piid="${ls.briPiid}" data-val="${b20}">20%</button>`);\n'
    '        row1.push(`<button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${ls.siid}" data-piid="${ls.briPiid}" data-val="${b60}">60%</button>`);\n'
    '        row1.push(`<button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${ls.siid}" data-piid="${ls.briPiid}" data-val="${ls.briMax}">100%</button>`);\n'
    '        row1.push(`<span class="muted">${briPct}%</span>`);\n'
    '      }\n'
    '      if(row1.length) rows.push(`<div class="ctrl-row">${row1.join(\'\')}</div>`);\n'
    '      if(ls.ctPiid !== null){\n'
    '        const ctMid = (ls.ctMin === 2700 && ls.ctMax === 6500) ? 4000 : Math.round((ls.ctMin + ls.ctMax) / 200) * 100;\n'
    '        rows.push(`<div class="ctrl-row">\n'
    '          <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${ls.siid}" data-piid="${ls.ctPiid}" data-val="${ls.ctMin}">暖光 ${ls.ctMin}K</button>\n'
    '          <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${ls.siid}" data-piid="${ls.ctPiid}" data-val="${ctMid}">自然 ${ctMid}K</button>\n'
    '          <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${ls.siid}" data-piid="${ls.ctPiid}" data-val="${ls.ctMax}">白光 ${ls.ctMax}K</button>\n'
    '        </div>`);\n'
    '      }\n'
    '      if(ls.colorPiid !== null || (ls.modePiid !== null && ls.effects.length)){\n'
    '        const rowExtra = [];\n'
    '        if(ls.colorPiid !== null){\n'
    '          const hexCol = u32ToHexColor(vals[`${ls.siid}:${ls.colorPiid}`]);\n'
    '          rowExtra.push(`<input type="color" class="rgb-picker" value="${hexCol}" data-act="ctrl-color" data-did="${did}" data-siid="${ls.siid}" data-piid="${ls.colorPiid}" aria-label="${dName} ${pfx}RGB 颜色">`);\n'
    '          rowExtra.push(`<span class="mono muted">${hexCol}</span>`);\n'
    '        }\n'
    '        if(ls.modePiid !== null && ls.effects.length){\n'
    '          const curEff = vals[`${ls.siid}:${ls.modePiid}`];\n'
    '          const effOpts = ls.effects.map(ef => `<option value="${ef.value}"${Number(curEff) === ef.value ? \' selected\' : \'\'}>${esc(ef.label)}</option>`).join(\'\');\n'
    '          rowExtra.push(`<select class="compact-sel" data-act="ctrl-select" data-did="${did}" data-siid="${ls.siid}" data-piid="${ls.modePiid}" aria-label="${dName} ${pfx}灯效/场景">${effOpts}</select>`);\n'
    '        }\n'
    '        rows.push(`<div class="ctrl-row">${rowExtra.join(\'\')}</div>`);\n'
    '      }\n'
    '    });\n'
    '  }\n'
    '\n'
    '  if(!climates.length && !curtains.length && !lights.length){\n'
    '    const channels = Array.isArray(d.channels) && d.channels.length\n'
    '      ? d.channels.slice(0, 8)\n'
    '      : Array.from({length: Math.max(1, Math.min(8, Number(d.ele_num) || 1))}, (_, i) => 2 + i);\n'
    '    const btns = [];\n'
    '    channels.forEach((siid, i) => {\n'
    "      const prefix = channels.length > 1 ? (siid === 2 + i ? `路${i+1}` : `路${i+1}(s${siid})`) : '';\n"
    '      btns.push(`<button type="button" class="sm ok" data-act="ctrl" data-did="${did}" data-siid="${siid}" data-piid="1" data-val="true">${prefix}开</button>`);\n'
    '      btns.push(`<button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${siid}" data-piid="1" data-val="false">${prefix}关</button>`);\n'
    '    });\n'
    '    rows.push(`<div class="ctrl-row">${btns.join(\'\')}</div>`);\n'
    '  }\n'
    "  return rows.join('');\n"
    '}\n'
    '\n'
    'function buildSpecItemEl(d, p){\n'
    "  const item = document.createElement('div');\n"
    "  item.className = 'spec-item';\n"
    '  item.dataset.sp = `${p.siid}_${p.piid}`;\n'
    '  item._kind = p.kind;\n'
    '  const did = esc(d.did);\n'
    '  const label = `<span class="muted">${esc(p.name)}:</span>`;\n'
    "  if(p.kind === 'switch'){\n"
    '    item.innerHTML = `${label}\n'
    '      <button type="button" class="sm ok" data-act="ctrl" data-did="${did}" data-siid="${p.siid}" data-piid="${p.piid}" data-val="true">开</button>\n'
    '      <button type="button" class="sm" data-act="ctrl" data-did="${did}" data-siid="${p.siid}" data-piid="${p.piid}" data-val="false">关</button>`;\n'
    '    item._onBtn = item.querySelector(\'button[data-val="true"]\');\n'
    "  }else if(p.kind === 'select' && Array.isArray(p.options)){\n"
    '    item.innerHTML = `${label}<select data-act="ctrl-select" data-did="${did}" data-siid="${p.siid}" data-piid="${p.piid}"></select>`;\n'
    "    item._sel = item.querySelector('select');\n"
    "  }else if(p.kind === 'number'){\n"
    '    item.innerHTML = `${label}\n'
    '      <input type="number" style="width:76px" data-num-for="${did}_${p.siid}_${p.piid}">\n'
    '      ${p.unit ? `<span class="muted">${esc(p.unit)}</span>` : \'\'}\n'
    '      <button type="button" class="sm" data-act="ctrl-num" data-did="${did}" data-siid="${p.siid}" data-piid="${p.piid}">设</button>`;\n'
    "    item._inp = item.querySelector('input');\n"
    '  }else{\n'
    '    item.innerHTML = `${label}<span class="pill mono"></span>`;\n'
    "    item._pill = item.querySelector('.pill');\n"
    '  }\n'
    '  patchSpecItemEl(item, p);\n'
    '  return item;\n'
    '}\n'
    '\n'
    'function patchSpecItemEl(item, p){\n'
    "  if(p.kind === 'switch' && item._onBtn){\n"
    "    item._onBtn.classList.toggle('primary', p.value === true);\n"
    "    item._onBtn.classList.toggle('ok', p.value !== true);\n"
    "  }else if(p.kind === 'select' && item._sel && Array.isArray(p.options)){\n"
    '    const sel = item._sel;\n'
    '    if(document.activeElement === sel) return;\n'
    "    const optsSig = p.options.map(o => `${o.value}:${o.label}`).join('|');\n"
    '    if(item._optsSig !== optsSig){\n'
    '      sel.innerHTML = p.options.map(o => `<option value="${o.value}">${esc(o.label)}</option>`).join(\'\');\n'
    '      item._optsSig = optsSig;\n'
    '    }\n'
    '    if(p.value !== undefined && p.value !== null){\n'
    '      const nextVal = String(p.value);\n'
    '      if(sel.value !== nextVal) sel.value = nextVal;\n'
    '    }\n'
    "  }else if(p.kind === 'number' && item._inp){\n"
    '    const inp = item._inp;\n'
    '    if(document.activeElement === inp) return;\n'
    '    const lo = String(p.min ?? 0), hi = String(p.max ?? 100), st = String(p.step ?? 1);\n'
    '    const cur = String(p.value ?? p.min ?? 0);\n'
    '    if(inp.min !== lo) inp.min = lo;\n'
    '    if(inp.max !== hi) inp.max = hi;\n'
    '    if(inp.step !== st) inp.step = st;\n'
    '    if(inp.value !== cur) inp.value = cur;\n'
    '  }else if(item._pill){\n'
    "    const disp = String(p.value_label ?? (p.value === undefined || p.value === null ? '--' : (String(p.value) + (p.unit ? ' ' + p.unit : ''))));\n"
    '    if(item._pill.textContent !== disp) item._pill.textContent = disp;\n'
    '  }\n'
    '}\n'
    '\n'
    'function patchSpecDetails(ctrlBox, d){\n'
    '  const props = (d.spec && Array.isArray(d.spec.props)) ? d.spec.props : [];\n'
    '  if(!props.length){\n'
    '    if(ctrlBox._specDetails){\n'
    '      ctrlBox._specDetails.remove();\n'
    '      ctrlBox._specDetails = null;\n'
    '    }\n'
    '    return;\n'
    '  }\n'
    '  let details = ctrlBox._specDetails;\n'
    '  if(!details){\n'
    "    details = document.createElement('details');\n"
    "    details.className = 'spec-details';\n"
    "    const sum = document.createElement('summary');\n"
    "    const grid = document.createElement('div');\n"
    "    grid.className = 'spec-grid';\n"
    '    details.append(sum, grid);\n'
    '    details._sum = sum;\n'
    '    details._grid = grid;\n'
    '    ctrlBox.appendChild(details);\n'
    '    ctrlBox._specDetails = details;\n'
    '  }\n'
    '  const sumTxt = `MIoT 扩展参数与设置 (${props.length})`;\n'
    '  if(details._sum.textContent !== sumTxt) details._sum.textContent = sumTxt;\n'
    '\n'
    '  const grid = details._grid;\n'
    '  const existing = new Map();\n'
    '  for(const ch of grid.children){\n'
    '    if(ch.dataset && ch.dataset.sp) existing.set(ch.dataset.sp, ch);\n'
    '  }\n'
    '  const nextKeys = new Set(props.map(p => `${p.siid}_${p.piid}`));\n'
    '  for(const [k, node] of existing){\n'
    '    if(!nextKeys.has(k)) node.remove();\n'
    '  }\n'
    '  props.forEach((p, idx) => {\n'
    '    const k = `${p.siid}_${p.piid}`;\n'
    '    let node = existing.get(k);\n'
    '    if(!node || node._kind !== p.kind){\n'
    '      const fresh = buildSpecItemEl(d, p);\n'
    '      if(node) node.replaceWith(fresh);\n'
    '      else grid.insertBefore(fresh, grid.children[idx] || null);\n'
    '      node = fresh;\n'
    '    }else{\n'
    '      if(grid.children[idx] !== node) grid.insertBefore(node, grid.children[idx] || null);\n'
    '      patchSpecItemEl(node, p);\n'
    '    }\n'
    '  });\n'
    '}\n'
    '\n'
    "function patchCellHtml(td, html, label=''){\n"
    "  if(label && td.getAttribute('data-label') !== label) td.setAttribute('data-label', label);\n"
    '  if(td._h === html) return;\n'
    '  td.innerHTML = html;\n'
    '  td._h = html;\n'
    '}\n'
    '\n'
    'function patchKeyedRows(tbodyId, items, getKey, colSpan, emptyText, renderCells, skipCellFn){\n'
    '  const tbody = $(tbodyId);\n'
    '  if(!tbody) return;\n'
    '  let colLabels = tbody._colLabels;\n'
    '  if(!colLabels){\n'
    "    const tbl = tbody.closest('table');\n"
    "    colLabels = tbl ? Array.from(tbl.querySelectorAll('thead th')).map(th => th.textContent.trim()) : [];\n"
    '    tbody._colLabels = colLabels;\n'
    '  }\n'
    '  if(!items || !items.length){\n'
    '    if(!tbody.querySelector(\'tr[data-empty="1"]\')){\n'
    '      tbody.innerHTML = `<tr data-empty="1"><td colspan="${colSpan}" class="muted">${esc(emptyText)}</td></tr>`;\n'
    '    }\n'
    '    return;\n'
    '  }\n'
    '  const emptyRow = tbody.querySelector(\'tr[data-empty="1"]\');\n'
    '  if(emptyRow) emptyRow.remove();\n'
    '\n'
    '  const existing = new Map();\n'
    '  for(const tr of tbody.children){\n'
    '    if(tr.dataset && tr.dataset.rowKey !== undefined) existing.set(tr.dataset.rowKey, tr);\n'
    '  }\n'
    '  const nextKeys = new Set();\n'
    '  items.forEach((item, idx) => {\n'
    '    const key = String(getKey(item, idx));\n'
    '    nextKeys.add(key);\n'
    '  });\n'
    '  for(const [k, tr] of existing){\n'
    '    if(!nextKeys.has(k)) tr.remove();\n'
    '  }\n'
    '  items.forEach((item, idx) => {\n'
    '    const key = String(getKey(item, idx));\n'
    '    let tr = existing.get(key);\n'
    '    if(!tr){\n'
    "      tr = document.createElement('tr');\n"
    '      tr.dataset.rowKey = key;\n'
    "      for(let i = 0; i < colSpan; i++) tr.appendChild(document.createElement('td'));\n"
    '    }\n'
    '    if(tbody.children[idx] !== tr) tbody.insertBefore(tr, tbody.children[idx] || null);\n'
    '    const cellsHtml = renderCells(item, idx);\n'
    '    for(let i = 0; i < colSpan; i++){\n'
    '      const td = tr.cells[i];\n'
    '      if(skipCellFn && skipCellFn(td, i)) continue;\n'
    "      patchCellHtml(td, cellsHtml[i] ?? '', colLabels[i] || '');\n"
    '    }\n'
    '  });\n'
    '}\n'
    '\n'
    'function patchMeshDevices(devices, statusObj){\n'
    "  const tbody = $('meshDevs');\n"
    '  if(!tbody) return;\n'
    "  const q = ($('devSearchInp') ? $('devSearchInp').value : '').trim().toLowerCase();\n"
    "  const catFilter = $('devCatFilter') ? $('devCatFilter').value : '';\n"
    "  const unsavedOnly = !!($('devUnsavedOnly') && $('devUnsavedOnly').checked);\n"
    '\n'
    '  const filtered = devices.filter(d => {\n'
    '    if(catFilter && d.category !== catFilter) return false;\n'
    '    if(unsavedOnly && d.saved) return false;\n'
    '    if(q){\n'
    "      const hay = [d.name, d.mac, d.model, d.did, d.room, d.predicted_room, fmtHexAddr(d.pri_address)].filter(Boolean).join(' ').toLowerCase();\n"
    '      if(!hay.includes(q)) return false;\n'
    '    }\n'
    '    return true;\n'
    '  });\n'
    '\n'
    '  if(!filtered.length){\n'
    "    const msg = devices.length ? '没有匹配筛选条件的设备' : '尚未添加 Mesh 设备：点右上角「按键识别添加开关 / 灯」，按一下领普开关即可自动识别保存！';\n"
    '    const curEmpty = tbody.querySelector(\'tr[data-empty="1"]\');\n'
    '    if(!curEmpty || curEmpty.textContent !== msg){\n'
    '      tbody.innerHTML = `<tr data-empty="1"><td colspan="6" class="muted">${esc(msg)}</td></tr>`;\n'
    '    }\n'
    '    return;\n'
    '  }\n'
    '  const emptyRow = tbody.querySelector(\'tr[data-empty="1"]\');\n'
    '  if(emptyRow) emptyRow.remove();\n'
    '\n'
    '  const existing = new Map();\n'
    '  for(const tr of tbody.children){\n'
    '    if(tr.dataset && tr.dataset.did) existing.set(tr.dataset.did, tr);\n'
    '  }\n'
    '  const nextDids = new Set(filtered.map(d => d.did));\n'
    '  for(const [did, tr] of existing){\n'
    '    if(!nextDids.has(did)) tr.remove();\n'
    '  }\n'
    '\n'
    "  const colLabels = ['名称 / MAC', '连接标识', '信号 / 通道', '类型与状态', '快捷控制', '管理'];\n"
    '  filtered.forEach((d, idx) => {\n'
    '    let tr = existing.get(d.did);\n'
    '    if(!tr){\n'
    "      tr = document.createElement('tr');\n"
    '      tr.dataset.did = d.did;\n'
    "      for(let i = 0; i < 6; i++) tr.appendChild(document.createElement('td'));\n"
    '    }\n'
    '    if(tbody.children[idx] !== tr) tbody.insertBefore(tr, tbody.children[idx] || null);\n'
    '\n'
    '    const did = esc(d.did);\n'
    '    const pending = !d.pri_address;\n'
    '    const isGroup = !!(d.is_group || isGroupAddr(d.pri_address));\n'
    '    const badges = [];\n'
    '    if(isGroup) badges.push(\'<span class="pill info">组控</span>\');\n'
    '    if(!d.saved) badges.push(\'<span class="pill warn">自动发现·未保存</span>\');\n'
    '    if(d.room) badges.push(`<span class="pill ok">${esc(d.room)}</span>`);\n'
    '    else if(d.predicted_room) badges.push(`<span class="pill info">预计: ${esc(d.predicted_room)}</span>`);\n'
    '    if(d.factory_reset_pending) badges.push(\'<span class="pill warn">疑似误重置·自愈中</span>\');\n'
    '    if(pending) badges.push(\'<span class="pill warn">待按键绑定</span>\');\n'
    "    const effProto = (d.proto && d.proto !== 'auto') ? d.proto : (d.learned_proto || '');\n"
    '    if(!isGroup && effProto === \'miot\') badges.push(\'<span class="pill info">MIoT 0x038F</span>\');\n'
    '    else if(!isGroup && effProto === \'sig\') badges.push(\'<span class="pill info">SIG</span>\');\n'
    '    if(d.has_dev_key) badges.push(\'<span class="pill info">DevKey</span>\');\n'
    '    const macLine = d.mac ? `<div class="mono muted">${esc(d.mac)}</div>` : \'\';\n'
    '    const addrCol = pending\n'
    '      ? \'<span class="pill warn">尚未绑定（请按一下开关）</span>\'\n'
    '      : (isGroup\n'
    '        ? `<div class="mono">${esc(fmtHexAddr(d.pri_address))}</div><div class="muted">Mesh 组播</div>`\n'
    '        : `<div class="mono">${esc(d.mac || fmtAddrSpan(d.pri_address, d.ele_num))}</div>${d.mac ? `<div class="muted mono">内部 ${esc(fmtAddrSpan(d.pri_address, d.ele_num))}</div>` : \'\'}`);\n'
    '\n'
    '    const preSample = (d.proxy_rssi && d.best_proxy && d.proxy_rssi[d.best_proxy])\n'
    '      ? { proxy: d.best_proxy, ...d.proxy_rssi[d.best_proxy] }\n'
    '      : null;\n'
    '    const rssiSample = preSample || bestRssiForKeys(statusObj, [d.did, d.mac]);\n'
    '    const sigHtml = isGroup\n'
    '      ? \'<span class="muted">Mesh 组播</span>\'\n'
    "      : formatSignalCell(rssiSample, d.last_proxy || '');\n"
    '\n'
)
_STR__RAW_INDEX_HTML_6 = (
    '    patchCellHtml(tr.cells[0], `<div>${esc(d.name)}</div>${macLine}<div class="btn-group" style="margin-top:3px">${badges.join(\'\')}</div>`, colLabels[0]);\n'
    '    patchCellHtml(tr.cells[1], addrCol, colLabels[1]);\n'
    '    patchCellHtml(tr.cells[2], sigHtml, colLabels[2]);\n'
    '    patchCellHtml(tr.cells[3], `<div class="muted" style="margin-bottom:3px">${isGroup ? `${esc(d.category)} (组控)` : `${esc(d.category)} (${d.ele_num}路)`}</div>${fmtValues(d)}`, colLabels[3]);\n'
    '\n'
    '    const ctrlCell = tr.cells[4];\n'
    "    if(ctrlCell.getAttribute('data-label') !== colLabels[4]){\n"
    "      ctrlCell.setAttribute('data-label', colLabels[4]);\n"
    '    }\n'
    '    if(pending){\n'
    '      ctrlCell._ctrlBox = null;\n'
    '      patchCellHtml(ctrlCell, `<button type="button" class="sm primary" data-act="bind-learn" data-did="${did}" data-name="${esc(d.name)}">按键绑定</button>`, colLabels[4]);\n'
    '    }else{\n'
    '      let box = ctrlCell._ctrlBox;\n'
    '      if(!box){\n'
    "        ctrlCell.textContent = '';\n"
    "        ctrlCell._h = '';\n"
    "        box = document.createElement('div');\n"
    "        box.className = 'ctrl-box';\n"
    "        const prim = document.createElement('div');\n"
    "        prim.className = 'ctrl-primary';\n"
    '        box.appendChild(prim);\n'
    '        box._prim = prim;\n'
    '        box._specDetails = null;\n'
    '        ctrlCell.appendChild(box);\n'
    '        ctrlCell._ctrlBox = box;\n'
    '      }\n'
    '      const actEl = document.activeElement;\n'
    "      const primFocused = !!(actEl && box._prim.contains(actEl) && (actEl.tagName === 'INPUT' || actEl.tagName === 'SELECT'));\n"
    '      if(!primFocused){\n'
    '        const primHtml = renderPrimaryControls(d);\n'
    '        if(box._prim._h !== primHtml){\n'
    '          box._prim.innerHTML = primHtml;\n'
    '          box._prim._h = primHtml;\n'
    '        }\n'
    '      }\n'
    '      patchSpecDetails(box, d);\n'
    '    }\n'
    '\n'
    '    patchCellHtml(tr.cells[5], `<div class="btn-group">\n'
    '      ${!d.saved ? `<button type="button" class="sm primary" data-act="save-disc" data-did="${did}">保存</button>` : \'\'}\n'
    '      ${!pending && !isGroup ? `<button type="button" class="sm" data-act="query-dev" data-did="${did}">查状态</button>` : \'\'}\n'
    '      <button type="button" class="sm" data-act="edit-dev" data-did="${did}">编辑</button>\n'
    '      ${d.has_dev_key && !pending && !isGroup ? `<button type="button" class="sm" data-act="cfg-dev" data-did="${did}">下发AppKey</button>` : \'\'}\n'
    '      <button type="button" class="sm danger" data-act="del-dev" data-did="${did}">删</button>\n'
    '    </div>`, colLabels[5]);\n'
    '  });\n'
    '}\n'
    '\n'
    'function makeEvtRow(e){\n'
    "  const row = document.createElement('div');\n"
    "  const ts = document.createElement('span');\n"
    "  ts.className = 'muted';\n"
    "  ts.textContent = e.ts || '';\n"
    "  row.append(ts, ` [${e.kind || ''}] ${e.summary || ''}`);\n"
    '  return row;\n'
    '}\n'
    '\n'
    'function patchEvtLog(events){\n'
    '  if(state.logPaused) return;\n'
    "  const el = $('evtLog');\n"
    '  if(!el) return;\n'
    '  const visible = state.clearedEvtId > 0 ? events.filter(e => Number(e.id || 0) > state.clearedEvtId) : events;\n'
    '  if(!visible.length){\n'
    '    if(!state.evtInit || !state.evtEmpty){\n'
    "      el.textContent = state.clearedEvtId > 0 ? '已清空显示（等待新事件...）' : '等待 BLE 广播或 Mesh 事件...';\n"
    '      state.evtInit = true;\n'
    '      state.evtEmpty = true;\n'
    '      if(events.length) state.lastEvtId = Number(events[events.length - 1].id || state.lastEvtId);\n'
    '    }\n'
    '    return;\n'
    '  }\n'
    '  const latestId = Number(visible[visible.length - 1].id || 0);\n'
    '  const firstId = Number(visible[0].id || 0);\n'
    '  if(!latestId){\n'
    '    const html = visible.slice().reverse().map(e =>\n'
    '      `<div><span class="muted">${esc(e.ts)}</span> [${esc(e.kind)}] ${esc(e.summary)}</div>`\n'
    "    ).join('');\n"
    "    setHtmlIfChanged('evtLog', html);\n"
    '    state.evtInit = true;\n'
    '    state.evtEmpty = false;\n'
    '    return;\n'
    '  }\n'
    '  if(state.evtInit && !state.evtEmpty && latestId <= state.lastEvtId) return;\n'
    '  if(!state.evtInit || state.evtEmpty || firstId > state.lastEvtId){\n'
    '    const frag = document.createDocumentFragment();\n'
    '    for(let i = visible.length - 1; i >= 0; i--) frag.appendChild(makeEvtRow(visible[i]));\n'
    "    el.textContent = '';\n"
    '    el.appendChild(frag);\n'
    '    state.lastEvtId = latestId;\n'
    '    state.evtInit = true;\n'
    '    state.evtEmpty = false;\n'
    '    return;\n'
    '  }\n'
    '  const added = visible.filter(e => Number(e.id || 0) > state.lastEvtId);\n'
    '  if(!added.length) return;\n'
    '  const prevTop = el.scrollTop;\n'
    '  const prevHeight = el.scrollHeight;\n'
    '  const frag = document.createDocumentFragment();\n'
    '  for(let i = added.length - 1; i >= 0; i--) frag.appendChild(makeEvtRow(added[i]));\n'
    '  el.prepend(frag);\n'
    '  while(el.childElementCount > 80) el.lastElementChild.remove();\n'
    '  if(prevTop > 4) el.scrollTop = prevTop + (el.scrollHeight - prevHeight);\n'
    '  state.lastEvtId = latestId;\n'
    '}\n'
    '\n'
    'function setFieldPreservingCaret(el, nextValue){\n'
    '  if(!el) return;\n'
    "  const val = String(nextValue ?? '');\n"
    '  if(el.value === val) return;\n'
    '  if(document.activeElement === el){\n'
    '    const start = el.selectionStart;\n'
    '    const end = el.selectionEnd;\n'
    '    el.value = val;\n'
    "    if(typeof start === 'number' && typeof end === 'number'){\n"
    '      try{ el.setSelectionRange(start, end); }catch(_e){}\n'
    '    }\n'
    '    return;\n'
    '  }\n'
    '  el.value = val;\n'
    '}\n'
    '\n'
    'function inferPassiveBrandInfo(b){\n'
    "  const brand = String(b.brand || '').trim();\n"
    "  const proto = String(b.protocol || '').trim();\n"
    '  if(brand || proto){\n'
    '    return {\n'
    "      brand: brand || (proto === 'mibeacon' ? 'MiBeacon' : proto.toUpperCase()),\n"
    "      proto: proto || 'ble',\n"
    '    };\n'
    '  }\n'
    "  const ln = String(b.local_name || '').toLowerCase();\n"
    "  if(b.pdid === 0x055B || ln.includes('scale') || ln.includes('miscale')) return { brand: 'Xiaomi Scale', proto: 'xiaomi_scale' };\n"
    "  if(b.pdid && Number(b.pdid) > 0 && Number(b.version || 0) > 0) return { brand: 'MiBeacon', proto: 'mibeacon' };\n"
    "  if(ln.startsWith('atc_') || ln.includes('pvvx')) return { brand: 'ATC/PVVX', proto: 'pvvx' };\n"
    "  if(ln.includes('qingping') || ln.startsWith('cg')) return { brand: 'Qingping', proto: 'qingping' };\n"
    "  if(ln.includes('bthome')) return { brand: 'BTHome', proto: 'bthome' };\n"
    "  return { brand: b.pdid ? 'MiBeacon' : '被动 BLE', proto: b.pdid ? 'mibeacon' : 'ble' };\n"
    '}\n'
    '\n'
    'function formatReadingsPreview(readings){\n'
    '  if(!readings || typeof readings !== \'object\') return \'<span class="muted">--</span>\';\n'
    '  const entries = Object.entries(readings);\n'
    '  if(!entries.length) return \'<span class="muted">等待解码样本</span>\';\n'
    '  return entries.slice(0, 4).map(([k, v]) => `<span class="pill mono">${esc(k)}=${esc(v)}</span>`).join(\' \');\n'
    '}\n'
    '\n'
    'function updateConnBadge(){\n'
    "  const badge = $('sseBadge');\n"
    '  if(!badge) return;\n'
    '  if(state.sseHealthy){\n'
    "    badge.className = 'pill ok';\n"
    "    setTextIfChanged('sseBadge', '实时推送: SSE');\n"
    "  }else if(typeof EventSource !== 'undefined'){\n"
    "    badge.className = 'pill info';\n"
    "    setTextIfChanged('sseBadge', '同步: 轮询 4s');\n"
    '  }else{\n'
    "    badge.className = 'pill';\n"
    "    setTextIfChanged('sseBadge', '同步: 轮询');\n"
    '  }\n'
    '}\n'
    '\n'
    'function applyStatus(s){\n'
    '  if(!s) return;\n'
    '  if(state._scrollActive){\n'
    '    state._pendingStatus = s;\n'
    '    return;\n'
    '  }\n'
    '  state.status = s;\n'
    "  state.nextAddrHex = s.mesh.next_free_address_hex || '0x0010';\n"
    '  state.devicesByDid = {};\n'
    '  for(const d of (s.mesh.devices || [])) state.devicesByDid[d.did] = d;\n'
    '\n'
    "  setTextIfChanged('ver', 'v' + (s.version || APP_VER));\n"
    "  setTextIfChanged('nextAddrPill', `建议空闲地址: ${state.nextAddrHex} (${s.mesh.next_free_address || 16})`);\n"
    '\n'
    "  const gb = $('gattBadge');\n"
    '  const gattSessions = Array.isArray(s.pool.gatt_sessions) ? s.pool.gatt_sessions : [];\n'
    '  const advProxies = Array.isArray(s.pool.adv_tx_proxies) ? s.pool.adv_tx_proxies : [];\n'
    '  const cl = s.pool.cluster || {};\n'
    "  const clusterTip = cl.primary ? `\\n集群主节点: ${cl.primary} (epoch ${cl.epoch || 0})` : '';\n"
    '  if(gattSessions.length > 1 && s.pool.gatt_session){\n'
    "    gb.className = 'pill ok';\n"
    "    setTextIfChanged('gattBadge', `GATT Proxy: ${gattSessions.length} 路协同 (${s.pool.gatt_session.ble_mac} +${gattSessions.length - 1})`);\n"
    "    gb.title = gattSessions.map(x => `${x.ble_mac} @ ${x.proxy} (${x.rssi}dBm)`).join('\\n') + clusterTip;\n"
    '  }else if(s.pool.gatt_session){\n'
    "    gb.className = 'pill ok';\n"
    "    setTextIfChanged('gattBadge', `GATT Proxy: ${s.pool.gatt_session.ble_mac} (${s.pool.gatt_session.proxy})`);\n"
    '    gb.title = clusterTip.trim();\n'
    '  }else if(s.local_ble && s.local_ble.connected){\n'
    "    gb.className = 'pill ok';\n"
    "    setTextIfChanged('gattBadge', `GATT Proxy: ${s.local_ble.ble_mac || 'local'} (本机 BLE)`);\n"
    "    gb.title = '';\n"
    '  }else if(advProxies.length > 0){\n'
    "    gb.className = 'pill ok';\n"
    "    setTextIfChanged('gattBadge', `0x2A 广播直发就绪 (${advProxies.length} 节点)`);\n"
    "    gb.title = '已启用 xiaomi_mesh_adv，无需 0x1828 GATT 长连接也可直接下发指令' + clusterTip;\n"
    '  }else{\n'
    "    gb.className = 'pill warn';\n"
    "    setTextIfChanged('gattBadge', `GATT Proxy: 未连接 (匹配候选 ${s.pool.candidates})`);\n"
    "    gb.title = s.pool.last_gatt_error || '';\n"
    '  }\n'
    '\n'
    "  const mb = $('mqttBadge');\n"
    "  mb.className = s.mqtt.connected ? 'pill ok' : (s.mqtt.last_error ? 'pill err' : 'pill');\n"
    "  setTextIfChanged('mqttBadge', s.mqtt.connected\n"
    '    ? `MQTT: 已连接 (${s.mqtt.published})`\n'
    "    : (s.config.mqtt.enabled ? (`MQTT: ${s.mqtt.last_error || '重连中'}`) : 'MQTT: 未启用'));\n"
    '\n'
    '  // Local host / TV-box BLE bar\n'
    '  const lb = s.local_ble || {};\n'
    "  const lbChk = $('localBleChk');\n"
    "  const lbInp = $('localBleAdapter');\n"
    "  const lbPill = $('localBlePill');\n"
    '  if(lbChk && document.activeElement !== lbChk) lbChk.checked = lb.enabled !== false;\n'
    "  if(lbInp && document.activeElement !== lbInp && (lbInp.value === '' || lbInp.value === (lb.adapter || ''))){\n"
    "    setFieldPreservingCaret(lbInp, lb.adapter || '');\n"
    '  }\n'
    '  if(lbPill){\n'
    '    if(lb.connected){\n'
    "      lbPill.className = 'pill ok';\n"
    "      setTextIfChanged('localBlePill', `已连接 0x1828 (${lb.ble_mac || 'local'})`);\n"
    '    }else if(lb.active){\n'
    "      lbPill.className = 'pill info';\n"
    "      setTextIfChanged('localBlePill', '扫描监听中');\n"
    '    }else if(lb.enabled === false){\n'
    "      lbPill.className = 'pill';\n"
    "      setTextIfChanged('localBlePill', '已关闭');\n"
    '    }else if(lb.error){\n'
    "      lbPill.className = 'pill warn';\n"
    "      setTextIfChanged('localBlePill', lb.error);\n"
    '    }else{\n'
    "      lbPill.className = 'pill warn';\n"
    "      setTextIfChanged('localBlePill', '未启动');\n"
    '    }\n'
    '  }\n'
    '\n'
    '  // Diagnostics banners\n'
    "  const diagCard = $('diagCard');\n"
    '  const diags = s.diagnostics || [];\n'
    '  diagCard.hidden = diags.length === 0;\n'
    "  setHtmlIfChanged('diagList', diags.map(d =>\n"
    '    `<div class="banner ${esc(d.level)}">${esc(d.message)}</div>`\n'
    "  ).join(''));\n"
    '\n'
    '  // Sync live Learn Mode dialog if open\n'
    '  renderLearnState(s.mesh.learn);\n'
    '\n'
    "  const curTab = state.activeTab || 'devices';\n"
    "  for(const tk of ['devices', 'onboard', 'deploy', 'system']){\n"
    '    state.staleTabs[tk] = (tk !== curTab);\n'
    '  }\n'
    '  renderTabSection(s, curTab);\n'
    '}\n'
    '\n'
    'function renderTabSection(s, tabKey){\n'
    '  if(!s) return;\n'
    '  const m = s.mesh || {};\n'
    '  const st = (s.pool && s.pool.stats) || {};\n'
    '  const nb = (s.pool && s.pool.nearby) || {};\n'
    '\n'
    "  if(tabKey === 'deploy'){\n"
    "    const conflictTip = 'ESPHome 蓝牙代理同一时间仅允许单个原始广播订阅者（如 HA 内置 ESPHome / Xiaomi BLE 正在使用）。建议在 HA 中安装本项目的 HACS 集成以零冲突共享 HA 蓝牙管线。';\n"
    '    patchKeyedRows(\n'
    "      'proxyList',\n"
    '      (s.pool && s.pool.proxies) || [],\n'
    '      p => `${p.host}:${p.port}`,\n'
    '      4,\n'
    "      '尚未添加 ESPHome 代理',\n"
    '      (p, idx) => {\n'
    '        const tipId = `proxyConflictTip_${idx}`;\n'
    '        const conflictBadge = p.subscription_conflict\n'
    '          ? ` <span class="pill warn" title="${esc(conflictTip)}">订阅冲突</span>`\n'
    '            + `<button type="button" class="sm tip-btn" interestfor="${tipId}" popovertarget="${tipId}" popovertargetaction="toggle" aria-expanded="false" aria-label="查看 ${esc(p.name)} 订阅冲突说明">?</button>`\n'
    '            + `<div id="${tipId}" popover="hint" role="tooltip" class="tip-pop">${esc(conflictTip)}</div>`\n'
    "          : '';\n"
    "        const txArgs = Array.isArray(p.adv_tx_args) && p.adv_tx_args.length ? ` (${p.adv_tx_args.join(',')})` : '';\n"
    "        const rttTxt = typeof p.rtt_ms === 'number' ? `RTT ${p.rtt_ms}ms` : '';\n"
    "        const ackTxt = typeof p.ema_ack_ms === 'number' ? `ACK ${p.ema_ack_ms}ms` : '';\n"
    "        const emaTxt = typeof p.ema_rssi === 'number' ? `EMA ${p.ema_rssi}dBm` : '';\n"
    "        const assignTxt = typeof p.assigned_devices === 'number' && p.assigned_devices > 0 ? `归属 ${p.assigned_devices} 台` : '';\n"
    "        const srTxt = typeof p.success_rate === 'number' ? `成功率 ${Math.round(p.success_rate * 100)}%` : '';\n"
    "        const metrics = [rttTxt, ackTxt, emaTxt, assignTxt, srTxt].filter(Boolean).join(' · ');\n"
    '        const pKey = p.key || `${p.host}:${p.port}`;\n'
    '        const roomTag = p.room ? ` <span class="pill info">${esc(p.room)}</span>` : \'\';\n'
    '        const roleMap = {\n'
    "          primary: ['主节点', 'ok'],\n"
    "          secondary: ['备协同', 'info'],\n"
    "          follower: ['从节点', ''],\n"
    "          standby: ['待命', 'warn'],\n"
    '        };\n'
    '        const rInfo = p.role && roleMap[p.role] ? roleMap[p.role] : null;\n'
    "        const rTitle = rInfo ? `${rInfo[0]}${typeof p.election_score === 'number' ? ` · 评分 ${p.election_score}` : ''}` : '';\n"
    '        const roleBadge = rInfo ? ` <span class="pill ${rInfo[1]}" title="${esc(rTitle)}">${esc(rInfo[0])}</span>` : \'\';\n'
    '        return [\n'
    '          `<div>${esc(p.name)}${roleBadge}${roomTag}${p.supports_adv_tx ? ` <span class="pill ok">0x2A TX${esc(txArgs)}</span>` : \'\'}</div>`,\n'
    '          `<div class="mono">${esc(p.host)}:${p.port}</div>${metrics ? `<div class="muted mono">${esc(metrics)}</div>` : \'\'}`,\n'
    '          `<div class="btn-group"><span class="pill ${p.connected ? \'ok\' : \'warn\'}">${p.connected ? `在线 · 广播 ${p.adv_count} · 槽 ${p.connections_free}/${p.connections_limit}` : esc(p.last_error || \'连接中\')}</span>${conflictBadge}</div>`,\n'
    '          `<div class="btn-group"><button type="button" class="sm" data-act="test-tx" data-proxy="${esc(pKey)}">⚡ 自检</button><button type="button" class="sm danger" data-act="del-proxy" data-host="${esc(p.host)}" data-port="${p.port}">删</button></div>`,\n'
    '        ];\n'
    '      },\n'
    "      (td, colIdx) => colIdx === 2 && !!(td.querySelector(':popover-open') || (document.activeElement && td.contains(document.activeElement))),\n"
    '    );\n'
    '    return;\n'
    '  }\n'
    '\n'
    "  if(tabKey === 'onboard'){\n"
    '    const ctlHex = fmtHexAddr(m.unicast_address || 1);\n'
    "    setHtmlIfChanged('meshSummary', m.keys_ready\n"
    '      ? `状态: <b style="color:var(--ok)">已就绪</b> · 控制地址: <span class="mono">${ctlHex}</span> · NetworkID: <span class="mono">${esc(m.network_id)}</span> · NID: <span class="mono">0x${m.nid.toString(16)}</span> · IV: ${m.iv_index} · SEQ: ${m.seq} · 收包 GATT:${st.mesh_gatt_rx || 0} / 0x2A:${st.mesh_adv_rx || 0}${st.mesh_adv_rx_unmatched ? ` (<span style="color:var(--warn)">未解密:${st.mesh_adv_rx_unmatched}</span>)` : \'\'}`\n'
    '      : \'状态: <b style="color:var(--warn)">未配置 NetKey / AppKey</b>\');\n'
    '    if(!state.dirty.meshKeys){\n'
    "      if(document.activeElement !== $('ivIndex')) setFieldPreservingCaret($('ivIndex'), m.iv_index);\n"
    "      if(document.activeElement !== $('uniAddr')) setFieldPreservingCaret($('uniAddr'), m.unicast_address > 1 ? ctlHex : String(m.unicast_address));\n"
    '    }\n'
    '\n'
    "    const aarChk = $('chkAutoAssignRoom');\n"
    "    const adbChk = $('chkAutoDiscoverBle');\n"
    "    const ashChk = $('chkAutoSelfHeal');\n"
    '    if(aarChk && document.activeElement !== aarChk){\n'
    '      aarChk.checked = !(s.config && s.config.mesh && s.config.mesh.auto_assign_room === false);\n'
    '    }\n'
    '    if(adbChk && document.activeElement !== adbChk){\n'
    '      adbChk.checked = !!(s.config && s.config.mibeacon && s.config.mibeacon.auto_discover_ble);\n'
    '    }\n'
    '    if(ashChk && document.activeElement !== ashChk){\n'
    '      ashChk.checked = !(s.config && s.config.mesh && s.config.mesh.auto_self_heal === false);\n'
    '    }\n'
    '\n'
    "    const gwListEl = $('gwList');\n"
    '    if(gwListEl){\n'
    '      const gws = (s.self_heal && s.self_heal.gateways) || (s.config && s.config.mesh_gateways) || [];\n'
    '      if(!gws.length){\n'
    '        setHtmlIfChanged(\'gwList\', \'<span class="muted">未配置局域网小米网关（仅标准 0x1827 设备自动 PB-GATT 自愈）</span>\');\n'
    '      }else{\n'
    "        setHtmlIfChanged('gwList', gws.map(g => (\n"
    '          `<span class="pill ok">${esc(g.name || g.ip)} · ${esc(g.ip)}${g.model ? \' · \' + esc(g.model) : \'\'}`\n'
    '          + ` <button type="button" class="sm" data-act="del-gw" data-ip="${esc(g.ip)}" aria-label="删除网关">×</button></span>`\n'
    "        )).join(' '));\n"
    '      }\n'
    '    }\n'
    "    const shHistEl = $('selfHealHistory');\n"
    '    if(shHistEl){\n'
    '      const hist = (s.self_heal && s.self_heal.history) || [];\n'
    '      if(!hist.length){\n'
    "        setTextIfChanged('selfHealHistory', '近期无自愈记录');\n"
    '      }else{\n'
    '        const recent = hist.slice(-4).reverse().map(h => {\n'
    '          const extras = [];\n'
    "          if(h.restored_flex) extras.push('凌动已恢复');\n"
    "          if(h.restored_power_on) extras.push('上电状态已恢复');\n"
    "          const extraTxt = extras.length ? `（${extras.join('、')}）` : '';\n"
    '          return `${h.name || h.mac} [${h.path}]${extraTxt}`;\n'
    '        });\n'
    "        setTextIfChanged('selfHealHistory', '最近自愈: ' + recent.join(' | '));\n"
    '      }\n'
    '    }\n'
    '\n'
    '    setTextIfChanged(\n'
    "      'nearbyStats',\n"
    '      `累计广播 ${st.adv_total || 0} · 0x1828:${(nb.mesh_proxies||[]).length} · 0x1827:${(nb.unprov_sig||[]).length} · 被动传感器:${(nb.mibeacon||[]).length}`\n'
    '    );\n'
    '\n'
    '    patchKeyedRows(\n'
    "      'unprovSigList',\n"
    '      nb.unprov_sig || [],\n'
    '      u => u.mac,\n'
    '      4,\n'
    "      '暂未扫到待配网 0x1827 标准 SIG Mesh 设备',\n"
    '      u => [\n'
    '        `<div class="mono">${esc(u.mac)}</div><div class="muted">${esc(u.local_name || (u.uuid ? \'UUID:\' + u.uuid.slice(0,12) + \'…\' : \'SIG PB-GATT\'))}</div>`,\n'
    '        rssiQualityBadge(u.rssi),\n'
    '        `<span class="muted">${esc(u.proxy)}</span>`,\n'
    '        `<button type="button" class="sm primary" data-act="open-prov" data-mac="${esc(u.mac)}" data-proxy="${esc(u.proxy)}" data-name="${esc(u.local_name || \'\')}">一键离线配网</button>`,\n'
    '      ],\n'
    '    );\n'
    '\n'
    '    patchKeyedRows(\n'
    "      'nearbyProxyList',\n"
    '      nb.mesh_proxies || [],\n'
    '      p => p.mac,\n'
    '      4,\n'
    "      '暂未扫到 0x1828 Mesh Proxy 节点',\n"
    '      p => [\n'
    '        `<div class="mono">${esc(p.mac)}</div>${p.saved_name ? `<div class="muted">${esc(p.saved_name)}</div>` : \'\'}`,\n'
    '        `<span class="mono">${esc(p.network_id || (p.id_type === 1 ? \'NodeIdentity\' : \'--\'))}</span>`,\n'
    '        rssiQualityBadge(p.rssi),\n'
    '        `<div class="btn-group">${p.matches_network\n'
    '          ? `<span class="pill ok">已匹配</span><button type="button" class="sm" data-act="fill-mesh-mac" data-mac="${esc(p.mac)}">按 MAC 添加</button>`\n'
    '          : (m.keys_ready ? (p.is_saved_device ? \'<span class="pill err">自家设备·密钥不匹配</span>\' : \'<span class="pill warn">其他网络/邻居</span>\') : \'<span class="pill warn">未配密钥</span>\')}</div>`,\n'
    '      ],\n'
    '    );\n'
    '\n'
    '    patchKeyedRows(\n'
    "      'unprovMiList',\n"
    '      nb.unprov_xiaomi || [],\n'
    '      u => u.mac,\n'
    '      4,\n'
    "      '暂未扫到小米待入网设备',\n"
    '      u => [\n'
    '        `<span class="mono">${esc(u.mac)}</span>`,\n'
    '        `<span class="mono">${u.pdid}</span>`,\n'
    '        rssiQualityBadge(u.rssi),\n'
    '        \'<span class="muted">小米原厂待入网（需先在米家/XiaomiHub 入网）</span>\',\n'
    '      ],\n'
    '    );\n'
    '\n'
    '    patchKeyedRows(\n'
    "      'nearbyMbList',\n"
    '      nb.mibeacon || [],\n'
    '      b => b.mac,\n'
    '      5,\n'
    "      '暂未扫到被动 BLE / MiBeacon 传感器',\n"
    '      b => {\n'
    '        const info = inferPassiveBrandInfo(b);\n'
    "        const dispName = b.saved_name || b.local_name || `${info.brand} ${String(b.mac || '').slice(-5)}`;\n"
    '        const age = fmtAgeShort(b.age_s);\n'
    "        const sigExtra = [b.proxy, age].filter(Boolean).join(' · ');\n"
    '        const roomBadge = b.room\n'
    '          ? `<span class="pill ok">房间: ${esc(b.room)}</span>`\n'
)
_STR__RAW_INDEX_HTML_7 = (
    '          : (b.predicted_room ? `<span class="pill info">预计: ${esc(b.predicted_room)}</span>` : \'\');\n'
    "        const roomTarget = esc(b.room || b.predicted_room || '');\n"
    '        return [\n'
    '          `<div class="mono">${esc(b.mac)}</div><div class="btn-group" style="margin-top:3px"><span class="pill info">${esc(info.brand)}</span><span class="pill mono">${esc(info.proto)}</span>${b.pdid ? `<span class="muted mono">PDID ${b.pdid}</span>` : \'\'}${roomBadge}</div>`,\n'
    '          `<div class="btn-group">${formatReadingsPreview(b.readings)}</div>`,\n'
    '          `<div>${rssiQualityBadge(b.rssi)}</div>${sigExtra ? `<div class="muted mono" style="margin-top:3px">${esc(sigExtra)}</div>` : \'\'}`,\n'
    '          b.saved ? \'<span class="pill ok">已添加</span>\' : (b.encrypted ? \'<span class="pill warn">加密·缺Key</span>\' : \'<span class="pill info">明文·可免密直连</span>\'),\n'
    '          b.saved\n'
    '            ? `<button type="button" class="sm" data-act="fill-mb" data-mac="${esc(b.mac)}" data-name="${esc(dispName)}" data-room="${roomTarget}">编辑密钥</button>`\n'
    '            : (b.encrypted\n'
    '              ? `<button type="button" class="sm" data-act="fill-mb" data-mac="${esc(b.mac)}" data-name="${esc(dispName)}" data-room="${roomTarget}">填入表单</button>`\n'
    '              : `<div class="btn-group"><button type="button" class="sm primary" data-act="quick-save-mb" data-mac="${esc(b.mac)}" data-name="${esc(dispName)}" data-room="${roomTarget}">立即接入</button><button type="button" class="sm" data-act="fill-mb" data-mac="${esc(b.mac)}" data-name="${esc(dispName)}" data-room="${roomTarget}">填入表单</button></div>`),\n'
    '        ];\n'
    '      },\n'
    '    );\n'
    '    return;\n'
    '  }\n'
    '\n'
    "  if(tabKey === 'devices'){\n"
    '    const unsavedMesh = (m.devices || []).filter(d => !d.saved);\n'
    '    const readyBle = (nb.mibeacon || []).filter(b => !b.saved && !b.encrypted);\n'
    "    const batchBanner = $('batchSaveBanner');\n"
    '    if(batchBanner){\n'
    '      if(unsavedMesh.length || readyBle.length){\n'
    '        batchBanner.hidden = false;\n'
    "        setTextIfChanged('batchSaveDesc', `发现未保存设备：Mesh ${unsavedMesh.length} 台、免密被动 BLE ${readyBle.length} 台，可一键批量保存并推送至 Home Assistant。`);\n"
    '      }else{\n'
    '        batchBanner.hidden = true;\n'
    '      }\n'
    '    }\n'
    '    patchMeshDevices(m.devices || [], s);\n'
    '\n'
    "    const q = ($('devSearchInp') ? $('devSearchInp').value : '').trim().toLowerCase();\n"
    '    const nbByMac = {};\n'
    '    for(const item of (nb.mibeacon || [])) nbByMac[item.mac] = item;\n'
    '    const mbFiltered = (s.mibeacon || []).filter(b => {\n'
    '      if(!q) return true;\n'
    "      return [b.name, b.mac, b.model, b.room].filter(Boolean).join(' ').toLowerCase().includes(q);\n"
    '    });\n'
    '    patchKeyedRows(\n'
    "      'mbDevs',\n"
    '      mbFiltered,\n'
    '      b => b.mac,\n'
    '      5,\n'
    "      (s.mibeacon || []).length ? '没有匹配筛选条件的传感器' : '暂无已保存的被动 BLE / MiBeacon 传感器',\n"
    '      b => {\n'
    '        const nbMatch = nbByMac[b.mac];\n'
    "        const rssiSample = bestRssiForKeys(s, [b.mac]) || (nbMatch ? { rssi: nbMatch.rssi, last_rssi: nbMatch.rssi, proxy: nbMatch.proxy, age_s: nbMatch.age_s, source: 'ble_passive' } : null);\n"
    '        return [\n'
    '          `<div>${esc(b.name)}${b.room ? ` <span class="pill ok">${esc(b.room)}</span>` : \'\'}</div>${b.model ? `<div class="muted mono">${esc(b.model)}</div>` : \'\'}`,\n'
    '          `<div class="mono">${esc(b.mac)}</div><div style="margin-top:3px">${b.has_beaconkey ? \'<span class="pill ok">已配Key</span>\' : \'<span class="pill">明文</span>\'}</div>`,\n'
    '          formatSignalCell(rssiSample),\n'
    '          `<div class="btn-group">${formatReadingsPreview(b.readings)}</div>`,\n'
    '          `<div class="btn-group"><button type="button" class="sm" data-act="fill-mb" data-mac="${esc(b.mac)}" data-name="${esc(b.name || \'\')}" data-room="${esc(b.room || \'\')}">编辑</button><button type="button" class="sm danger" data-act="del-mb" data-mac="${esc(b.mac)}">删</button></div>`,\n'
    '        ];\n'
    '      },\n'
    '    );\n'
    '    return;\n'
    '  }\n'
    '\n'
    "  if(tabKey === 'system'){\n"
    '    const mq = (s.config && s.config.mqtt) || {};\n'
    '    if(!state.dirty.mqtt){\n'
    "      if(document.activeElement !== $('mHost')) setFieldPreservingCaret($('mHost'), mq.host || '');\n"
    "      if(document.activeElement !== $('mPort')) setFieldPreservingCaret($('mPort'), mq.port || 1883);\n"
    "      if(document.activeElement !== $('mUser')) setFieldPreservingCaret($('mUser'), mq.username || '');\n"
    "      if(document.activeElement !== $('mEn')) $('mEn').checked = !!mq.enabled;\n"
    "      if(document.activeElement !== $('mTls')) $('mTls').checked = !!mq.tls;\n"
    '    }\n'
    '    patchEvtLog(s.recent_events || []);\n'
    '  }\n'
    '}\n'
    '\n'
    '/* --- Polling + SSE --- */\n'
    'function clearPollTimer(){\n'
    '  if(state.pollTimer){ clearTimeout(state.pollTimer); state.pollTimer = null; }\n'
    '}\n'
    '\n'
    'function nextPollDelayMs(){\n'
    "  const dlg = $('learnDialog');\n"
    '  if(dlg && dlg.open) return 1000;\n'
    '  const baseMs = state.sseHealthy ? 15000 : 4000;\n'
    '  return state.pollErrorCount > 0\n'
    '    ? Math.min(30000, baseMs * Math.pow(2, Math.min(state.pollErrorCount, 4)))\n'
    '    : baseMs;\n'
    '}\n'
    '\n'
    'function scheduleNextPoll(){\n'
    '  clearPollTimer();\n'
    "  if(document.visibilityState === 'hidden') return;\n"
    '  state.pollTimer = setTimeout(refresh, nextPollDelayMs());\n'
    '}\n'
    '\n'
    'function scheduleDebouncedSseRefresh(){\n'
    '  if(state.sseRefreshTimer) return;\n'
    '  state.sseRefreshTimer = setTimeout(() => {\n'
    '    state.sseRefreshTimer = null;\n'
    '    refresh();\n'
    '  }, 150);\n'
    '}\n'
    '\n'
    'function connectSse(){\n'
    "  if(state.authRequired || typeof EventSource === 'undefined' || document.visibilityState === 'hidden') return;\n"
    '  if(state.sse){\n'
    '    state.sse.close();\n'
    '    state.sse = null;\n'
    '  }\n'
    '  try{\n'
    "    const es = new EventSource(apiUrl('api/events'), { withCredentials: true });\n"
    '    state.sse = es;\n'
    '    es.onopen = () => {\n'
    '      state.sseHealthy = true;\n'
    '      state.pollErrorCount = 0;\n'
    "      $('connCard').hidden = true;\n"
    '      updateConnBadge();\n'
    '      scheduleNextPoll();\n'
    '    };\n'
    '    es.onerror = () => {\n'
    '      const wasHealthy = state.sseHealthy;\n'
    '      state.sseHealthy = false;\n'
    '      updateConnBadge();\n'
    '      if(wasHealthy || !state.pollTimer) scheduleNextPoll();\n'
    '    };\n'
    '    const onSseMsg = evt => {\n'
    '      state.sseHealthy = true;\n'
    '      updateConnBadge();\n'
    '      if(evt && evt.data){\n'
    '        try{\n'
    '          const payload = JSON.parse(evt.data);\n'
    '          if(payload && payload.mesh && payload.pool){\n'
    '            applyStatus(payload);\n'
    '            return;\n'
    '          }\n'
    '          if(payload && payload.ts && payload.summary && !state.logPaused){\n'
    '            const evId = Number(payload.id || 0);\n'
    '            if(evId > 0 && (evId <= state.lastEvtId || evId <= state.clearedEvtId)) return;\n'
    "            const el = $('evtLog');\n"
    '            if(el){\n'
    "              if(state.evtEmpty){ el.textContent = ''; state.evtEmpty = false; }\n"
    '              el.prepend(makeEvtRow(payload));\n'
    '              while(el.childElementCount > 80) el.lastElementChild.remove();\n'
    '              if(evId > 0) state.lastEvtId = Math.max(state.lastEvtId, evId);\n'
    '              state.evtInit = true;\n'
    '            }\n'
    '          }\n'
    '        }catch(_e){}\n'
    '      }\n'
    '      scheduleDebouncedSseRefresh();\n'
    '    };\n'
    '    es.onmessage = onSseMsg;\n'
    "    for(const evName of ['status', 'status_dirty', 'update', 'event', 'mesh', 'mibeacon']){\n"
    '      es.addEventListener(evName, onSseMsg);\n'
    '    }\n'
    '  }catch(_e){\n'
    '    state.sseHealthy = false;\n'
    '    updateConnBadge();\n'
    '  }\n'
    '}\n'
    '\n'
    'function closeSse(){\n'
    '  if(state.sse){\n'
    '    state.sse.close();\n'
    '    state.sse = null;\n'
    '  }\n'
    '  state.sseHealthy = false;\n'
    '  updateConnBadge();\n'
    '}\n'
    '\n'
    'async function refresh(){\n'
    '  if(state.refreshInFlight) return;\n'
    '  clearPollTimer();\n'
    '  state.refreshInFlight = true;\n'
    '  try{\n'
    "    const s = await api('api/status');\n"
    "    $('connCard').hidden = true;\n"
    '    state.pollErrorCount = 0;\n'
    '    if(s) applyStatus(s);\n'
    '  }catch(e){\n'
    '    console.error(e);\n'
    '    state.pollErrorCount += 1;\n'
    '    const waitS = Math.round(nextPollDelayMs() / 1000);\n'
    "    $('connBanner').textContent = `与后端服务通信失败（${e.message || '网络异常'}），将在 ${waitS} 秒后重试...`;\n"
    "    $('connCard').hidden = false;\n"
    '  }finally{\n'
    '    state.refreshInFlight = false;\n'
    '    scheduleNextPoll();\n'
    '  }\n'
    '}\n'
    '\n'
    '// Track unsaved edits in polled forms so background refresh never reverts user input\n'
    "for(const id of ['netKey', 'appKey', 'ivIndex', 'uniAddr']){\n"
    '  const el = $(id);\n'
    "  el.addEventListener('input', () => { state.dirty.meshKeys = true; });\n"
    "  el.addEventListener('change', () => { state.dirty.meshKeys = true; });\n"
    '}\n'
    "for(const id of ['mHost', 'mPort', 'mUser', 'mPass', 'mEn', 'mTls']){\n"
    '  const el = $(id);\n'
    "  el.addEventListener('input', () => { state.dirty.mqtt = true; });\n"
    "  el.addEventListener('change', () => { state.dirty.mqtt = true; });\n"
    '}\n'
    '\n'
    '// Search & filter live updates\n'
    "for(const id of ['devSearchInp', 'devCatFilter', 'devUnsavedOnly']){\n"
    '  const el = $(id);\n'
    "  if(el) el.addEventListener(el.type === 'search' ? 'input' : 'change', () => {\n"
    '    if(state.status) applyStatus(state.status);\n'
    '  });\n'
    '}\n'
    '\n'
    '// Dialog light-dismiss fallback for browsers without native HTMLDialogElement.closedBy\n'
    "if(!('closedBy' in HTMLDialogElement.prototype)){\n"
    '  const outside = (e, dlg) => {\n'
    '    const r = dlg.getBoundingClientRect();\n'
    '    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;\n'
    '  };\n'
    '  for(const dlg of document.querySelectorAll(\'dialog[closedby="any"]\')){\n'
    '    let pressedOutside = false;\n'
    "    dlg.addEventListener('pointerdown', e => {\n"
    '      pressedOutside = outside(e, dlg);\n'
    '    });\n'
    "    dlg.addEventListener('pointerup', e => {\n"
    "      if(dlg.id === 'provDialog' && state.provRunning) return;\n"
    '      if(pressedOutside && outside(e, dlg)) dlg.close();\n'
    '    });\n'
    '  }\n'
    '}\n'
    "for(const dlg of document.querySelectorAll('dialog')){\n"
    "  dlg.addEventListener('close', () => { dlg.returnValue = ''; });\n"
    '}\n'
    '{\n'
    "  const authDlg = $('authDialog');\n"
    "  const authForm = $('authForm');\n"
    '  if(authDlg){\n'
    "    authDlg.addEventListener('cancel', e => {\n"
    '      if(state.authRequired) e.preventDefault();\n'
    '    });\n'
    '  }\n'
    '  if(authForm){\n'
    "    authForm.addEventListener('submit', async e => {\n"
    '      e.preventDefault();\n'
    "      const inp = $('authTokenInput');\n"
    "      const btn = $('btnAuthLogin');\n"
    "      const msgEl = $('authMsg');\n"
    "      const tok = inp ? inp.value.trim() : '';\n"
    '      if(!tok){\n'
    "        if(msgEl) msgEl.textContent = '请输入访问令牌';\n"
    '        return;\n'
    '      }\n'
    '      if(btn) btn.disabled = true;\n'
    "      if(msgEl) msgEl.textContent = '';\n"
    '      try{\n'
    "        await api('api/auth/session', {\n"
    "          method: 'POST',\n"
    '          body: JSON.stringify({ token: tok }),\n'
    '        });\n'
    '        finishAuthSuccess();\n'
    '      }catch(err){\n'
    "        if(msgEl) msgEl.textContent = '登录失败：' + (err && err.message ? err.message : '令牌无效');\n"
    '        if(inp) inp.select();\n'
    '      }finally{\n'
    '        if(btn) btn.disabled = false;\n'
    '      }\n'
    '    });\n'
    '  }\n'
    '}\n'
    '\n'
    '// Toggletip popover="hint" fallback & aria-expanded synchronization\n'
    '{\n'
    "  const probe = document.createElement('div');\n"
    "  if('popover' in probe){\n"
    "    probe.popover = 'hint';\n"
    "    if(probe.popover !== 'hint'){\n"
    "      document.addEventListener('beforetoggle', e => {\n"
    '        const tgt = e.target;\n'
    "        if(e.newState === 'open' && tgt && tgt.getAttribute && tgt.getAttribute('popover') === 'hint' && tgt.id){\n"
    '          if(document.querySelector(`[popovertarget="${CSS.escape(tgt.id)}"]`)){\n'
    "            tgt.popover = 'auto';\n"
    '          }\n'
    '        }\n'
    '      }, true);\n'
    '    }\n'
    "    document.addEventListener('toggle', e => {\n"
    '      const tgt = e.target;\n'
    "      if(!tgt || !tgt.id || !tgt.hasAttribute || !tgt.hasAttribute('popover')) return;\n"
    "      const expanded = e.newState === 'open' ? 'true' : 'false';\n"
    '      for(const btn of document.querySelectorAll(`[popovertarget="${CSS.escape(tgt.id)}"]`)){\n'
    "        btn.setAttribute('aria-expanded', expanded);\n"
    '      }\n'
    '    }, true);\n'
    '  }\n'
    '}\n'
    '\n'
    '// Validation helpers for unicast / Mesh group address\n'
    "const dAddrEl = $('dAddr');\n"
    'function validateAddrField(el){\n'
    '  const v = el.value.trim();\n'
    "  if(!v){ el.setCustomValidity(''); el.removeAttribute('aria-invalid'); return false; }\n"
    '  if(parseAddrClient(v, true) === null){\n'
    "    el.setCustomValidity('请输入单播地址 0x0001～0x7FFF 或组控地址 0xC000～0xFEFF（如 0x0010、0xC001）');\n"
    "    el.setAttribute('aria-invalid', 'true');\n"
    '    return false;\n'
    '  }\n'
    "  el.setCustomValidity('');\n"
    "  el.removeAttribute('aria-invalid');\n"
    '  return true;\n'
    '}\n'
    "dAddrEl.addEventListener('blur', () => { if(dAddrEl.value.trim()) validateAddrField(dAddrEl); });\n"
    "dAddrEl.addEventListener('input', () => { dAddrEl.setCustomValidity(''); dAddrEl.removeAttribute('aria-invalid'); });\n"
    '\n'
    '// Header & Log actions\n'
    "$('btnRefresh').addEventListener('click', () => {\n"
    "  state.statusEtag = '';\n"
    '  state.pollErrorCount = 0;\n'
    '  refresh();\n'
    '});\n'
    "$('btnToggleLogPause').addEventListener('click', () => {\n"
    '  state.logPaused = !state.logPaused;\n'
    "  $('btnToggleLogPause').textContent = state.logPaused ? '恢复滚动' : '暂停滚动';\n"
    '});\n'
    "$('btnClearEvtLog').addEventListener('click', () => {\n"
    "  $('evtLog').textContent = '已清空显示（等待新事件...）';\n"
    '  state.evtEmpty = true;\n'
    '  state.clearedEvtId = Math.max(state.clearedEvtId, state.lastEvtId);\n'
    '});\n'
    '\n'
    '/* --- Tab 3: Deploy Generators & TX Self-Test --- */\n'
    'function genBrowserNoisePsk(){\n'
    '  if(window.crypto && window.crypto.getRandomValues){\n'
    '    const bytes = new Uint8Array(32);\n'
    '    window.crypto.getRandomValues(bytes);\n'
    "    let bin = '';\n"
    '    for(const b of bytes) bin += String.fromCharCode(b);\n'
    '    return btoa(bin);\n'
    '  }\n'
    "  return '';\n"
    '}\n'
    '\n'
    'function triggerBlobDownload(filename, blob){\n'
    '  const url = URL.createObjectURL(blob);\n'
    "  const a = document.createElement('a');\n"
    '  a.href = url;\n'
    '  a.download = filename;\n'
    '  document.body.appendChild(a);\n'
    '  a.click();\n'
    '  a.remove();\n'
    '  setTimeout(() => URL.revokeObjectURL(url), 1000);\n'
    '}\n'
    '\n'
    'function downloadTextFile(filename, content){\n'
    "  triggerBlobDownload(filename, new Blob([content], { type: 'text/plain;charset=utf-8' }));\n"
    '}\n'
    '\n'
    'function buildEspDeployPayload(sourceOverride){\n'
    '  return {\n'
    "    board_profile: $('espBoardProfile').value || 'esp32dev',\n"
    "    node_name: $('espNodeName').value.trim() || 'xiaomi-mesh-adv-proxy',\n"
    "    friendly_name: $('espFriendlyName').value.trim() || 'Xiaomi Mesh ADV Proxy',\n"
    '    mode: state.espMode,\n'
    '    source_mode: sourceOverride || state.espSource,\n'
    '    api_syntax: state.espSyntax,\n'
    "    wifi_ssid: $('espWifiSsid').value,\n"
    "    wifi_password: $('espWifiPass').value,\n"
    "    api_key: $('espApiKey').value.trim() || (sourceOverride ? (state.espApiKey || '') : ''),\n"
    "    ota_password: $('espOtaPass').value,\n"
    "    tx_duration_ms: +$('espTxDur').value || 120,\n"
    "    repeat_count: +$('espRepeat').value || 1,\n"
    "    active_scan: !!$('espActiveScan').checked,\n"
    '  };\n'
    '}\n'
    '\n'
    'function updateEspWifiVisibility(){\n'
    "  const sel = $('espBoardProfile');\n"
    '  if(!sel) return;\n'
    '  const opt = sel.options[sel.selectedIndex];\n'
    "  const isEth = opt && opt.dataset && opt.dataset.network === 'ethernet';\n"
    "  const row = $('espWifiRow');\n"
    '  if(row) row.hidden = !!isEth;\n'
    '}\n'
    '\n'
    'async function generateEspYamlPreview(){\n'
    '  updateEspWifiVisibility();\n'
    '  const payload = buildEspDeployPayload();\n'
    '  try{\n'
    "    const r = await api('api/deploy/esphome-yaml', { method: 'POST', body: JSON.stringify(payload) });\n"
    "    state.espYaml = r.yaml || '';\n"
    "    state.espApiKey = r.api_key || '';\n"
    "    if(r.api_key && !$('espApiKey').value.trim() && document.activeElement !== $('espApiKey')){\n"
    "      $('espApiKey').value = r.api_key;\n"
    '    }\n'
    "    $('espYamlOut').textContent = state.espYaml;\n"
    "    const zipEl = $('btnDownloadAdvZip');\n"
    '    if(zipEl){\n'
    '      const qs = new URLSearchParams({\n'
    "        include_yaml: '1',\n"
    '        board_profile: payload.board_profile,\n'
    '        node_name: r.node_name || payload.node_name,\n'
    '        friendly_name: payload.friendly_name,\n'
    '        mode: payload.mode,\n'
    "        source_mode: 'local',\n"
    '        api_syntax: payload.api_syntax,\n'
    '        wifi_ssid: payload.wifi_ssid,\n'
    '        tx_duration_ms: String(payload.tx_duration_ms),\n'
    '        repeat_count: String(payload.repeat_count),\n'
    "        active_scan: payload.active_scan ? 'true' : 'false',\n"
    '      });\n'
    "      zipEl.href = apiUrl('api/deploy/xiaomi_mesh_adv.zip?' + qs.toString());\n"
    '    }\n'
    "    setMsg('espDeployMsg', '');\n"
    '  }catch(err){\n'
    "    setMsg('espDeployMsg', 'YAML 生成失败: ' + err.message, true);\n"
    '  }\n'
    '}\n'
    '\n'
    'async function generateDockerPreview(){\n'
    '  const payload = {\n'
    "    proxy_name: $('dkProxyName').value.trim() || 'N1-BLE-Proxy',\n"
    "    adapter: $('dkAdapter').value.trim() || 'hci0',\n"
    "    port: +$('dkPort').value || 6053,\n"
    "    psk: $('dkPsk').value.trim(),\n"
    "    tx_duration_ms: +$('dkTxDur').value || 120,\n"
)
_STR__RAW_INDEX_HTML_8 = (
    "    image: $('dkImage').value.trim() || 'ghcr.io/elvin-li/esphome-xiaomi-mesh:ble',\n"
    '  };\n'
    '  try{\n'
    "    const r = await api('api/deploy/docker-proxy', { method: 'POST', body: JSON.stringify(payload) });\n"
    "    state.dockerYaml = r.yaml || '';\n"
    "    state.dockerPsk = r.psk || '';\n"
    "    if(r.psk && !$('dkPsk').value.trim() && document.activeElement !== $('dkPsk')){\n"
    "      $('dkPsk').value = r.psk;\n"
    '    }\n'
    "    $('dockerYamlOut').textContent = state.dockerYaml;\n"
    "    setMsg('dockerDeployMsg', '');\n"
    '  }catch(err){\n'
    "    setMsg('dockerDeployMsg', 'Compose 生成失败: ' + err.message, true);\n"
    '  }\n'
    '}\n'
    '\n'
    "document.addEventListener('click', e => {\n"
    "  const seg = e.target.closest('button[data-seg]');\n"
    '  if(!seg) return;\n'
    '  const kind = seg.dataset.seg;\n'
    '  const val = seg.dataset.val;\n'
    '  const grp = seg.parentElement;\n'
    '  if(grp){\n'
    "    for(const b of grp.querySelectorAll('button[data-seg]')){\n"
    "      b.setAttribute('aria-pressed', b === seg ? 'true' : 'false');\n"
    '    }\n'
    '  }\n'
    '  state[kind] = val;\n'
    '  generateEspYamlPreview();\n'
    '});\n'
    '\n'
    "$('espDeployForm').addEventListener('submit', e => { e.preventDefault(); generateEspYamlPreview(); });\n"
    "for(const id of ['espBoardProfile', 'espNodeName', 'espFriendlyName', 'espWifiSsid', 'espWifiPass', 'espOtaPass', 'espApiKey', 'espTxDur', 'espRepeat', 'espActiveScan']){\n"
    '  const el = $(id);\n'
    "  if(el) el.addEventListener('change', generateEspYamlPreview);\n"
    '}\n'
    "$('btnGenEspKey').addEventListener('click', () => {\n"
    '  const k = genBrowserNoisePsk();\n'
    "  if(k) $('espApiKey').value = k;\n"
    '  generateEspYamlPreview();\n'
    '});\n'
    "$('btnCopyEspKey').addEventListener('click', e => copyTextWithFeedback(e.currentTarget, $('espApiKey').value.trim(), 'espDeployMsg'));\n"
    "$('btnCopyEspYaml').addEventListener('click', e => copyTextWithFeedback(e.currentTarget, state.espYaml || $('espYamlOut').textContent, 'espDeployMsg'));\n"
    "$('btnDownloadEspYaml').addEventListener('click', () => {\n"
    "  const name = ($('espNodeName').value.trim() || 'xiaomi-mesh-adv-proxy') + '.yaml';\n"
    "  downloadTextFile(name, state.espYaml || $('espYamlOut').textContent);\n"
    '});\n'
    "$('btnDownloadAdvZip').addEventListener('click', async e => {\n"
    '  e.preventDefault();\n'
    "  const payload = { include_yaml: true, ...buildEspDeployPayload('local') };\n"
    '  try{\n'
    "    const fetchZip = () => fetch(apiUrl('api/deploy/xiaomi_mesh_adv.zip'), {\n"
    "      method: 'POST',\n"
    "      credentials: 'same-origin',\n"
    "      headers: { 'Content-Type': 'application/json' },\n"
    '      body: JSON.stringify(payload),\n'
    '    });\n'
    '    let r = await fetchZip();\n'
    '    if(r.status === 401 && await promptForAuth()){\n'
    '      r = await fetchZip();\n'
    '    }\n'
    "    if(!r.ok) throw new Error('HTTP ' + r.status);\n"
    "    triggerBlobDownload('xiaomi_mesh_adv.zip', await r.blob());\n"
    "    setMsg('espDeployMsg', '');\n"
    '  }catch(err){\n'
    "    setMsg('espDeployMsg', '离线组件 ZIP 下载失败: ' + err.message, true);\n"
    '  }\n'
    '});\n'
    "$('btnFillProxyFromEsp').addEventListener('click', () => {\n"
    "  const name = $('espNodeName').value.trim() || 'xiaomi-mesh-adv-proxy';\n"
    "  $('pName').value = $('espFriendlyName').value.trim() || name;\n"
    "  if(!$('pHost').value.trim()) $('pHost').value = name + '.local';\n"
    "  $('pPort').value = '6053';\n"
    "  $('pPsk').value = $('espApiKey').value.trim() || state.espApiKey;\n"
    "  $('pHost').focus();\n"
    "  setMsg('proxyMsg', '已自动填入节点名称、mDNS 主机名与 Noise API Key（请核对 IP 或主机名后点击「添加 / 更新代理」）');\n"
    '});\n'
    '\n'
    "$('dockerDeployForm').addEventListener('submit', e => { e.preventDefault(); generateDockerPreview(); });\n"
    "for(const id of ['dkProxyName', 'dkAdapter', 'dkPort', 'dkPsk', 'dkTxDur', 'dkImage']){\n"
    '  const el = $(id);\n'
    "  if(el) el.addEventListener('change', generateDockerPreview);\n"
    '}\n'
    "$('btnGenDkKey').addEventListener('click', () => {\n"
    '  const k = genBrowserNoisePsk();\n'
    "  if(k) $('dkPsk').value = k;\n"
    '  generateDockerPreview();\n'
    '});\n'
    "$('btnCopyDockerYaml').addEventListener('click', e => copyTextWithFeedback(e.currentTarget, state.dockerYaml || $('dockerYamlOut').textContent, 'dockerDeployMsg'));\n"
    "$('btnDownloadDockerYaml').addEventListener('click', () => {\n"
    "  downloadTextFile('docker-compose.proxy.yml', state.dockerYaml || $('dockerYamlOut').textContent);\n"
    '});\n'
    "$('btnFillProxyFromDocker').addEventListener('click', () => {\n"
    "  $('pName').value = $('dkProxyName').value.trim() || 'N1-BLE-Proxy';\n"
    "  $('pPort').value = $('dkPort').value || '6053';\n"
    "  $('pPsk').value = $('dkPsk').value.trim() || state.dockerPsk;\n"
    "  $('pHost').focus();\n"
    "  setMsg('proxyMsg', '已自动填入端口与 Noise PSK，请填写 Linux/N1 主机 IP 后保存');\n"
    '});\n'
    '\n'
    "async function runProxyTxSelfTest(proxyKey=''){\n"
    "  const box = $('txTestResult');\n"
    '  box.hidden = false;\n'
    "  box.className = 'banner info';\n"
    "  box.textContent = `正在执行发射自检${proxyKey ? ` (${proxyKey})` : ''}...`;\n"
    '  try{\n'
    "    const r = await api('api/proxies/test-tx', {\n"
    "      method: 'POST',\n"
    '      body: JSON.stringify({ proxy_key: proxyKey }),\n'
    '    });\n'
    '    const parts = [\n'
    "      `代理: ${r.proxy_name || r.proxy || '--'}`,\n"
    "      `Ping: ${r.ping_ok ? `通 (${r.rtt_ms ?? '--'} ms)` : '失败'}`,\n"
    "      `0x2A TX: ${r.supports_adv_tx ? (r.adv_tx_ok ? '已发射' : '失败') : '未刷 xiaomi_mesh_adv'}`,\n"
    '    ];\n'
    '    if(r.rf_loopback_ok !== null && r.rf_loopback_ok !== undefined){\n'
    "      parts.push(`射频回环: ${r.rf_loopback_ok ? `通过 (见证 ${r.rf_witness_proxy}, ${r.rf_witness_rssi} dBm)` : '未收到邻节点回环'}`);\n"
    '    }\n'
    "    parts.push(`GATT 会话: ${r.has_gatt_session ? '活跃' : '无'}`);\n"
    '    if(r.error) parts.push(`详情: ${r.error}`);\n'
    "    box.className = r.ok ? 'banner ok' : 'banner warn';\n"
    "    box.textContent = parts.join(' · ');\n"
    '  }catch(err){\n'
    "    box.className = 'banner err';\n"
    "    box.textContent = '发射自检请求失败: ' + err.message;\n"
    '  }\n'
    '}\n'
    "$('btnTestAllTx').addEventListener('click', () => runProxyTxSelfTest(''));\n"
    '\n'
    "$('btnScanMdns').addEventListener('click', async () => {\n"
    "  const out = $('mdnsOut');\n"
    "  out.textContent = '正在扫描局域网 _esphomelib._tcp.local. ...';\n"
    '  try{\n'
    "    const r = await api('api/discover/esphome');\n"
    '    if(!r.devices.length){\n'
    "      out.textContent = '未扫描到 ESPHome 设备（Docker 环境需使用 host 网络，也可手动填 IP）';\n"
    '      return;\n'
    '    }\n'
    "    out.innerHTML = '发现: ' + r.devices.map(d =>\n"
    '      `<button type="button" class="sm" data-act="fill-proxy" data-host="${esc(d.host)}" data-port="${d.port}" data-name="${esc(d.name)}">${esc(d.name)} (${esc(d.host)})</button>`\n'
    "    ).join(' ');\n"
    '  }catch(e){\n'
    "    out.textContent = '扫描失败: ' + e.message;\n"
    '  }\n'
    '});\n'
    '\n'
    "$('mdnsOut').addEventListener('click', e => {\n"
    '  const btn = e.target.closest(\'button[data-act="fill-proxy"]\');\n'
    '  if(!btn) return;\n'
    "  $('pHost').value = btn.dataset.host || '';\n"
    "  $('pPort').value = btn.dataset.port || '6053';\n"
    "  $('pName').value = btn.dataset.name || '';\n"
    "  $('pPsk').focus();\n"
    '});\n'
    '\n'
    'async function saveLocalBle(){\n'
    '  try{\n'
    "    const r = await api('api/local_ble', {\n"
    "      method: 'POST',\n"
    '      body: JSON.stringify({\n'
    "        enabled: !!$('localBleChk').checked,\n"
    "        adapter: $('localBleAdapter').value.trim(),\n"
    '      }),\n'
    '    });\n'
    '    const lb = r.local_ble || {};\n'
    '    setMsg(\n'
    "      'proxyMsg',\n"
    '      lb.error\n'
    '        ? lb.error\n'
    "        : (lb.enabled ? '已启用本机 / 盒子自带蓝牙扫描' : '已关闭本机蓝牙'),\n"
    '      !!lb.error\n'
    '    );\n'
    '    refresh();\n'
    "  }catch(err){ setMsg('proxyMsg', '设置本机蓝牙失败: ' + err.message, true); }\n"
    '}\n'
    '\n'
    "$('saveLocalBleBtn').addEventListener('click', saveLocalBle);\n"
    "$('localBleChk').addEventListener('change', saveLocalBle);\n"
    '\n'
    "$('proxyForm').addEventListener('submit', async e => {\n"
    '  e.preventDefault();\n'
    "  const host = $('pHost').value.trim();\n"
    "  if(!host){ setMsg('proxyMsg', '请填写 ESP32 IP 或主机名', true); $('pHost').focus(); return; }\n"
    '  try{\n'
    "    await api('api/proxies', {\n"
    "      method: 'POST',\n"
    '      body: JSON.stringify({\n'
    '        host,\n'
    "        port: +$('pPort').value || 6053,\n"
    "        name: $('pName').value,\n"
    "        room: $('pRoom').value.trim(),\n"
    "        noise_psk: $('pPsk').value,\n"
    '      }),\n'
    '    });\n'
    "    $('pPsk').value = '';\n"
    "    setMsg('proxyMsg', '已保存代理配置');\n"
    '    refresh();\n'
    "  }catch(err){ setMsg('proxyMsg', '错误: ' + err.message, true); }\n"
    '});\n'
    '\n'
    "$('meshKeyForm').addEventListener('submit', async e => {\n"
    '  e.preventDefault();\n'
    '  try{\n'
    "    const uniVal = parseAddrClient($('uniAddr').value);\n"
    '    if(uniVal === null){\n'
    "      setMsg('meshMsg', '控制端单播地址格式无效（请输入 1～32767 或 0x0001～0x7FFF）', true);\n"
    "      $('uniAddr').focus();\n"
    '      return;\n'
    '    }\n'
    "    const r = await api('api/mesh/keys', {\n"
    "      method: 'POST',\n"
    '      body: JSON.stringify({\n'
    "        net_key: $('netKey').value,\n"
    "        app_key: $('appKey').value,\n"
    "        iv_index: +$('ivIndex').value || 0,\n"
    '        unicast_address: uniVal,\n'
    '      }),\n'
    '    });\n'
    "    $('netKey').value = '';\n"
    "    $('appKey').value = '';\n"
    '    state.dirty.meshKeys = false;\n'
    "    setMsg('meshMsg', `Mesh 密钥已更新 (NetworkID: ${r.network_id})`);\n"
    '    refresh();\n'
    "  }catch(err){ setMsg('meshMsg', '错误: ' + err.message, true); }\n"
    '});\n'
    '\n'
    "$('btnRotateAddr').addEventListener('click', async () => {\n"
    '  try{\n'
    "    const r = await api('api/mesh/rotate-addr', { method: 'POST', body: '{}' });\n"
    '    state.dirty.meshKeys = false;\n'
    "    setMsg('meshMsg', `已切换为独立控制地址 ${r.unicast_address_hex}（SEQ 已重置为 ${r.seq}，可避免与原小米网关 0x0001 发生防重放冲突）`);\n"
    '    refresh();\n'
    "  }catch(err){ setMsg('meshMsg', '切换失败: ' + err.message, true); }\n"
    '});\n'
    '\n'
    "$('importForm').addEventListener('submit', async e => {\n"
    '  e.preventDefault();\n'
    '  try{\n'
    "    const obj = JSON.parse($('importJson').value);\n"
    "    const r = await api('api/import', { method: 'POST', body: JSON.stringify(obj) });\n"
    "    $('importJson').value = '';\n"
    '    state.dirty.meshKeys = false;\n'
    "    setMsg('meshMsg', '导入成功: ' + (r.imported || []).join(', '));\n"
    '    refresh();\n'
    "  }catch(err){ setMsg('meshMsg', '导入失败: ' + err.message, true); }\n"
    '});\n'
    '\n'
    "const keyDialog = $('keyDialog');\n"
    "const exportIncludeSecrets = $('exportIncludeSecrets');\n"
    '\n'
    'async function loadExportIntoDialog(includeSecrets){\n'
    "  const r = await api('api/export', { method: 'POST', body: JSON.stringify({ include_secrets: !!includeSecrets }) });\n"
    "  $('keyDialogText').value = JSON.stringify(r.bundle, null, 2);\n"
    '}\n'
    '\n'
    "$('btnGenKeys').addEventListener('click', async () => {\n"
    '  const hasKeys = !!(state.status && state.status.mesh && state.status.mesh.keys_ready);\n'
    '  const hasDevKey = !!(state.status && state.status.mesh && (state.status.mesh.devices || []).some(d => d.has_dev_key));\n'
    '  const warnText = (hasKeys || hasDevKey)\n'
    "    ? '警告：当前已有 Mesh 密钥或已配网设备 DevKey！继续生成会覆盖现有 NetKey / AppKey 并导致小米设备无法解密（系统会自动备份当前配置至 .bak 文件）。确定传入 force=true 强制覆盖吗？'\n"
    "    : '将生成一组全新的纯本地私有 SIG Mesh 密钥（仅适用于标准 0x1827 设备或开源固件；米家已入网设备请改用扫码提取）。确定生成吗？';\n"
    '  if(!window.confirm(warnText)) return;\n'
    '  try{\n'
    "    const r = await api('api/mesh/generate', {\n"
    "      method: 'POST',\n"
    '      body: JSON.stringify({ force: !!(hasKeys || hasDevKey) }),\n'
    '    });\n'
    '    state.dirty.meshKeys = false;\n'
    "    setMsg('meshMsg', '已生成本地离线密钥 (NetworkID: ' + r.network_id + ')');\n"
    "    $('keyDialogTitle').textContent = '已生成本地离线 SIG Mesh 密钥（一次性展示）';\n"
    "    $('keyDialogDesc').textContent =\n"
    "      '这组密钥仅适用于支持标准 0x1827 PB-GATT 离线配网或开源固件的设备。请妥善保存下方 JSON（可直接导入 HACS 集成或抄录 NetKey/AppKey 到 nRF Mesh）：';\n"
    "    $('exportSecretRow').hidden = true;\n"
    "    $('keyDialogText').value = JSON.stringify({\n"
    '      network_id: r.network_id,\n'
    '      mesh: {\n'
    '        net_key: r.net_key,\n'
    '        app_key: r.app_key,\n'
    '        iv_index: r.iv_index,\n'
    '        unicast_address: r.unicast_address,\n'
    '      },\n'
    '    }, null, 2);\n'
    "    setMsg('keyDialogMsg', '');\n"
    '    keyDialog.showModal();\n'
    '    refresh();\n'
    "  }catch(err){ setMsg('meshMsg', '生成失败: ' + err.message, true); }\n"
    '});\n'
    '\n'
    'async function openExportDialog(){\n'
    '  try{\n'
    "    $('keyDialogTitle').textContent = '导出配置包 JSON（备份 / 迁移到 HACS）';\n"
    "    $('keyDialogDesc').textContent =\n"
    "      '默认仅导出设备单播地址与拓扑结构（不含明文密钥）；如需完整迁移到 HACS 集成或 nRF Mesh，请勾选下方包含密钥选项。';\n"
    "    $('exportSecretRow').hidden = false;\n"
    '    exportIncludeSecrets.checked = false;\n'
    '    await loadExportIntoDialog(false);\n'
    "    setMsg('keyDialogMsg', '');\n"
    '    keyDialog.showModal();\n'
    "  }catch(err){ setMsg('meshMsg', '导出失败: ' + err.message, true); }\n"
    '}\n'
    "$('btnExportJson').addEventListener('click', openExportDialog);\n"
    "$('btnExportJsonSys').addEventListener('click', openExportDialog);\n"
    '\n'
    "exportIncludeSecrets.addEventListener('change', async () => {\n"
    '  try{\n'
    '    await loadExportIntoDialog(exportIncludeSecrets.checked);\n'
    "  }catch(err){ setMsg('keyDialogMsg', '导出失败: ' + err.message, true); }\n"
    '});\n'
    '\n'
    "$('btnCopyKeyJson').addEventListener('click', e => {\n"
    "  copyTextWithFeedback(e.currentTarget, $('keyDialogText').value, 'keyDialogMsg');\n"
    '});\n'
    '\n'
    '// Mi Home QR login & one-click Mesh key/device extractor\n'
    "const cloudQrDialog = $('cloudQrDialog');\n"
    "let qrFlowId = '';\n"
    'let qrPollTimer = null;\n'
    'let qrPolling = false;\n'
    'let qrStartSeq = 0;\n'
    '\n'
    'function stopQrPoll(){\n'
    '  if(qrPollTimer){ clearInterval(qrPollTimer); qrPollTimer = null; }\n'
    '  qrPolling = false;\n'
    '}\n'
    '\n'
    'function renderCloudExtractionSummary(s){\n'
    "  const box = $('cloudQrLastSummary');\n"
    '  if(!box || !s) return;\n'
    '  const homes = Array.isArray(s.homes) ? s.homes : [];\n'
    '  const homeInfo = homes.length\n'
    "    ? ` · 家庭: ${homes.map(h => `${esc(h.name || h.id)}${h.selected ? ' [当前]' : ''}${h.shared ? '(共享)' : ''}`).join('、')}`\n"
    "    : '';\n"
    '  const skipWifi = Number(s.skipped_wifi_devices || 0);\n'
    '  const skipOther = Number(s.skipped_other_devices || 0);\n'
    '  const skipTotal = Number(s.skipped_non_ble_devices || (skipWifi + skipOther));\n'
    "  const skipPart = skipTotal > 0 ? ` · 已跳过非蓝牙设备 ${skipTotal} 台 (Wi-Fi ${skipWifi} / 其他 ${skipOther})` : '';\n"
    '  box.hidden = false;\n'
    "  box.className = s.warning ? 'banner warn' : 'banner ok';\n"
    '  box.innerHTML = `最近一次扫码提取 (${esc(s.region || \'cn\')} 区)：Mesh 设备 <b>${s.mesh_devices || 0}</b> 台、BLE/MiBeacon <b>${s.mibeacon_devices || 0}</b> 台${s.has_mesh_keys ? \' · 已导入 NetKey/AppKey\' : \'\'}${s.network_id ? ` (<span class="mono">${esc(s.network_id)}</span>)` : \'\'}${homeInfo}${skipPart}${s.warning ? `<div style="margin-top:4px">${esc(s.warning)}</div>` : \'\'}`;\n'
    '\n'
    "  const homeWrap = $('qrHomeWrap');\n"
    "  const homeSel = $('qrHomeSelect');\n"
    '  if(homeWrap && homeSel){\n'
    '    if(homes.length > 1){\n'
    '      homeWrap.hidden = false;\n'
    '      homeSel.innerHTML = \'<option value="">自动选择主家庭</option>\' + homes.map(h =>\n'
    '        `<option value="${esc(h.id)}"${h.selected ? \' selected\' : \'\'}>${esc(h.name || h.id)}${h.shared ? \' (共享)\' : \'\'} · Mesh ${h.mesh_devices || 0}</option>`\n'
    "      ).join('');\n"
    '    }else{\n'
    '      homeWrap.hidden = true;\n'
    '    }\n'
    '  }\n'
    '}\n'
    '\n'
    'async function startCloudQrFlow(){\n'
    '  const mySeq = ++qrStartSeq;\n'
    '  stopQrPoll();\n'
    "  const banner = $('qrStatusBanner');\n"
    "  const img = $('qrImg');\n"
    "  const ph = $('qrPlaceholder');\n"
    "  const lnk = $('qrLink');\n"
    "  banner.className = 'banner warn';\n"
    "  banner.textContent = '正在向小米账号服务请求二维码...';\n"
    "  img.style.display = 'none';\n"
    "  img.removeAttribute('src');\n"
    '  ph.hidden = false;\n'
    "  ph.textContent = '正在加载二维码...';\n"
    '  lnk.hidden = true;\n'
    "  qrFlowId = '';\n"
    '  try{\n'
    "    const region = $('qrRegion').value || 'cn';\n"
    "    const homeId = $('qrHomeSelect') ? $('qrHomeSelect').value : '';\n"
    '    const payload = { region };\n'
    '    if(homeId) payload.home_id = homeId;\n'
    "    const r = await api('api/cloud/qr/start', { method: 'POST', body: JSON.stringify(payload) });\n"
    '    if(mySeq !== qrStartSeq || !cloudQrDialog.open) return;\n'
    "    qrFlowId = r.flow_id || '';\n"
    "    const src = r.qr_data_uri || r.qr_image_url || '';\n"
    '    if(src){\n'
    '      img.src = src;\n'
    "      img.style.display = 'block';\n"
    '      ph.hidden = true;\n'
    '    }else{\n'
    "      ph.textContent = '请点击下方链接确认登录';\n"
    '    }\n'
    '    if(r.login_url){\n'
    '      lnk.href = r.login_url;\n'
    '      lnk.hidden = false;\n'
    '    }\n'
    "    banner.className = 'banner warn';\n"
    '    banner.textContent = `请用小米手机「设置→小米账号→扫一扫」/ 手机相机扫码，或直接点下方链接在浏览器登录确认（${region} 区）...`;\n'
    '    stopQrPoll();\n'
    '    qrPollTimer = setInterval(pollCloudQrOnce, 1500);\n'
    '  }catch(err){\n'
    '    if(mySeq !== qrStartSeq || !cloudQrDialog.open) return;\n'
    "    banner.className = 'banner err';\n"
    "    banner.textContent = '获取二维码失败: ' + err.message;\n"
    "    ph.textContent = '加载失败';\n"
    '  }\n'
    '}\n'
    '\n'
    'async function pollCloudQrOnce(){\n'
    "  if(document.visibilityState === 'hidden' || !cloudQrDialog.open || !qrFlowId || qrPolling) return;\n"
    '  qrPolling = true;\n'
    '  try{\n'
    "    const homeId = $('qrHomeSelect') ? $('qrHomeSelect').value : '';\n"
    '    const payload = { flow_id: qrFlowId };\n'
    '    if(homeId) payload.home_id = homeId;\n'
    "    const r = await api('api/cloud/qr/poll', { method: 'POST', body: JSON.stringify(payload) });\n"
    "    const banner = $('qrStatusBanner');\n"
    "    if(r.state === 'done'){\n"
    '      stopQrPoll();\n'
    '      const s = r.summary || {};\n'
    "      const warn = s.warning ? `（提示：${s.warning}）` : '';\n"
    "      const nidNote = (s.has_mesh_keys && s.network_id) ? `（NetworkID: ${s.network_id}）` : '';\n"
    "      const msg = `提取成功（${s.region || 'cn'} 区）：Mesh 设备 ${s.mesh_devices || 0} 台、MiBeacon ${s.mibeacon_devices || 0} 台${s.has_mesh_keys ? '，已导入 NetKey/AppKey' : ''}${nidNote}${warn}`;\n"
    "      banner.className = s.warning ? 'banner warn' : 'banner ok';\n"
    '      banner.textContent = msg;\n'
    "      setMsg('meshMsg', msg);\n"
    '      renderCloudExtractionSummary(s);\n'
)
_STR__RAW_INDEX_HTML_9 = (
    '      refresh();\n'
    '      if(!s.warning){ setTimeout(() => { if(cloudQrDialog.open) cloudQrDialog.close(); }, 1500); }\n'
    "    }else if(r.state === 'expired' || r.state === 'error'){\n"
    '      stopQrPoll();\n'
    "      banner.className = 'banner err';\n"
    "      banner.textContent = r.error || '扫码提取失败，请点击上方按钮重新获取二维码';\n"
    '    }\n'
    '  }catch(_err){\n'
    '  }finally{\n'
    '    qrPolling = false;\n'
    '  }\n'
    '}\n'
    '\n'
    "$('btnCloudQr').addEventListener('click', () => {\n"
    '  cloudQrDialog.showModal();\n'
    '  startCloudQrFlow();\n'
    '});\n'
    "$('btnRefreshQr').addEventListener('click', startCloudQrFlow);\n"
    "$('qrRegion').addEventListener('change', () => {\n"
    '  if(cloudQrDialog.open) startCloudQrFlow();\n'
    '});\n'
    "$('btnCloseCloudQr').addEventListener('click', () => cloudQrDialog.close());\n"
    "cloudQrDialog.addEventListener('close', () => {\n"
    '  qrStartSeq++;\n'
    '  stopQrPoll();\n'
    '  const oldFid = qrFlowId;\n'
    "  qrFlowId = '';\n"
    '  if(oldFid){\n'
    "    api('api/cloud/qr/cancel', { method: 'POST', body: JSON.stringify({ flow_id: oldFid }) }).catch(() => {});\n"
    '  }\n'
    '});\n'
    '\n'
    '// Device form: add / edit / fill next free address\n'
    'function resetDevForm(){\n'
    "  $('dEditDid').value = '';\n"
    "  $('dName').value = '';\n"
    "  $('dAddr').value = '';\n"
    "  $('dCat').value = 'switch';\n"
    "  $('dEle').value = '1';\n"
    "  $('dMac').value = '';\n"
    "  $('dModel').value = '';\n"
    "  $('dRoom').value = '';\n"
    "  $('dProto').value = 'auto';\n"
    "  $('btnSaveDev').textContent = '添加设备';\n"
    "  $('btnCancelEdit').hidden = true;\n"
    '}\n'
    '\n'
    "$('btnFillNextAddr').addEventListener('click', () => {\n"
    '  dAddrEl.value = state.nextAddrHex;\n'
    '  validateAddrField(dAddrEl);\n'
    '  dAddrEl.focus();\n'
    '});\n'
    '\n'
    "$('btnCancelEdit').addEventListener('click', resetDevForm);\n"
    '\n'
    "$('btnQueryAll').addEventListener('click', async () => {\n"
    '  try{\n'
    "    const r = await api('api/mesh/query', { method: 'POST', body: '{}' });\n"
    "    setMsg('devMsg', r.queried ? `已向 ${r.queried} 台设备发送状态查询` : '当前无可用 GATT Proxy 或无设备可查询', !r.queried);\n"
    "  }catch(err){ setMsg('devMsg', '查询失败: ' + err.message, true); }\n"
    '});\n'
    '\n'
    "async function runBatchSave(meshDids, mibeaconMacs, msgId='devMsg'){\n"
    '  try{\n'
    "    const r = await api('api/devices/batch-save', {\n"
    "      method: 'POST',\n"
    '      body: JSON.stringify({ mesh_dids: meshDids, mibeacon_macs: mibeaconMacs }),\n'
    '    });\n'
    '    const mCnt = Number(r.mesh_saved || (r.mesh && r.mesh.length) || 0);\n'
    '    const bCnt = Number(r.mibeacon_saved || (r.mibeacon && r.mibeacon.length) || 0);\n'
    '    setMsg(msgId, `已批量接入保存：Mesh ${mCnt} 台、BLE/MiBeacon ${bCnt} 台`);\n'
    '    refresh();\n'
    '  }catch(err){\n'
    "    setMsg(msgId, '批量保存失败: ' + err.message, true);\n"
    '  }\n'
    '}\n'
    '\n'
    "$('btnBatchSaveAll').addEventListener('click', () => {\n"
    '  const s = state.status;\n'
    '  if(!s) return;\n'
    '  const meshDids = (s.mesh && s.mesh.devices ? s.mesh.devices : []).filter(d => !d.saved).map(d => d.did);\n'
    '  const mbMacs = (s.pool && s.pool.nearby && s.pool.nearby.mibeacon ? s.pool.nearby.mibeacon : [])\n'
    '    .filter(b => !b.saved && !b.encrypted)\n'
    '    .map(b => b.mac);\n'
    "  runBatchSave(meshDids, mbMacs, 'devMsg');\n"
    '});\n'
    '\n'
    "$('btnBatchSaveBle').addEventListener('click', () => {\n"
    '  const s = state.status;\n'
    '  if(!s) return;\n'
    '  const mbMacs = (s.pool && s.pool.nearby && s.pool.nearby.mibeacon ? s.pool.nearby.mibeacon : [])\n'
    '    .filter(b => !b.saved && !b.encrypted)\n'
    '    .map(b => b.mac);\n'
    '  if(!mbMacs.length){\n'
    "    setMsg('onboardBleMsg', '当前没有未保存的免密蓝牙传感器', true);\n"
    '    return;\n'
    '  }\n'
    "  runBatchSave([], mbMacs, 'onboardBleMsg');\n"
    '});\n'
    '\n'
    "$('meshDevForm').addEventListener('submit', async e => {\n"
    '  e.preventDefault();\n'
    "  const name = $('dName').value.trim();\n"
    "  const mac = $('dMac').value.trim();\n"
    '  const addrRaw = dAddrEl.value.trim();\n'
    "  if(!name){ setMsg('devMsg', '请填写设备名称', true); $('dName').focus(); return; }\n"
    '  if(!mac && !addrRaw){\n'
    "    setMsg('devMsg', '请填写设备 MAC 地址（或展开高级选项填写单播 / 组控地址），也可直接用「按键识别添加」', true);\n"
    "    $('dMac').focus();\n"
    '    return;\n'
    '  }\n'
    '  if(addrRaw && !validateAddrField(dAddrEl)){\n'
    "    setMsg('devMsg', dAddrEl.validationMessage || '地址格式错误（单播 0x0001～0x7FFF 或组控 0xC000～0xFEFF）', true);\n"
    "    $('advAddrDetails').open = true;\n"
    '    dAddrEl.focus();\n'
    '    return;\n'
    '  }\n'
    '  const payload = {\n'
    '    name,\n'
    '    mac,\n'
    "    model: $('dModel').value.trim(),\n"
    "    room: $('dRoom').value.trim(),\n"
    '    pri_address: addrRaw || 0,\n'
    "    category: $('dCat').value,\n"
    "    ele_num: +$('dEle').value || 1,\n"
    "    proto: $('dProto').value || 'auto',\n"
    '  };\n'
    "  const editDid = $('dEditDid').value.trim();\n"
    '  if(editDid) payload.did = editDid;\n'
    '  try{\n'
    "    const r = await api('api/mesh/devices', { method: 'POST', body: JSON.stringify(payload) });\n"
    '    resetDevForm();\n'
    "    const pendingMsg = r.device && !r.device.pri_address ? '（按一下实体开关或点「按键绑定」即可自动完成地址绑定）' : '';\n"
    "    setMsg('devMsg', (editDid ? '设备已更新' : '已保存设备') + pendingMsg);\n"
    '    refresh();\n'
    "  }catch(err){ setMsg('devMsg', '错误: ' + err.message, true); }\n"
    '});\n'
    '\n'
    "$('mbForm').addEventListener('submit', async e => {\n"
    '  e.preventDefault();\n'
    '  try{\n'
    "    await api('api/mibeacon/devices', {\n"
    "      method: 'POST',\n"
    '      body: JSON.stringify({\n'
    "        mac: $('mbMac').value,\n"
    "        name: $('mbName').value,\n"
    "        room: $('mbRoom').value.trim(),\n"
    "        beaconkey: $('mbKey').value,\n"
    '      }),\n'
    '    });\n'
    "    $('mbKey').value = '';\n"
    "    setMsg('mbMsg', '已保存传感器');\n"
    '    refresh();\n'
    "  }catch(err){ setMsg('mbMsg', '错误: ' + err.message, true); }\n"
    '});\n'
    '\n'
    'async function saveDiscoveryOptions(runAssign=false){\n'
    "  const aarEl = $('chkAutoAssignRoom');\n"
    "  const adbEl = $('chkAutoDiscoverBle');\n"
    "  const ashEl = $('chkAutoSelfHeal');\n"
    '  try{\n'
    "    const r = await api('api/discovery/options', {\n"
    "      method: 'POST',\n"
    '      body: JSON.stringify({\n'
    '        auto_assign_room: aarEl ? !!aarEl.checked : true,\n'
    '        auto_discover_ble: adbEl ? !!adbEl.checked : false,\n'
    '        auto_self_heal: ashEl ? !!ashEl.checked : true,\n'
    '        run_assign: !!runAssign,\n'
    '      }),\n'
    '    });\n'
    "    const note = runAssign ? `（已为 ${Number(r.assigned_rooms || 0)} 台设备匹配房间）` : '';\n"
    "    setMsg('onboardBleMsg', `发现与自愈策略已更新${note}`);\n"
    '    refresh();\n'
    '  }catch(err){\n'
    "    setMsg('onboardBleMsg', '保存发现设置失败: ' + err.message, true);\n"
    '  }\n'
    '}\n'
    "if($('chkAutoAssignRoom')) $('chkAutoAssignRoom').addEventListener('change', () => saveDiscoveryOptions(false));\n"
    "if($('chkAutoDiscoverBle')) $('chkAutoDiscoverBle').addEventListener('change', () => saveDiscoveryOptions(false));\n"
    "if($('chkAutoSelfHeal')) $('chkAutoSelfHeal').addEventListener('change', () => saveDiscoveryOptions(false));\n"
    "if($('btnRunRoomAssign')) $('btnRunRoomAssign').addEventListener('click', () => saveDiscoveryOptions(true));\n"
    "if($('btnRunSelfHeal')) $('btnRunSelfHeal').addEventListener('click', async () => {\n"
    '  try{\n'
    "    setMsg('onboardBleMsg', '正在扫描并自愈误重置设备...');\n"
    "    const r = await api('api/mesh/self-heal', { method: 'POST', body: JSON.stringify({}) });\n"
    '    const pbN = (r.pb_gatt_healed || []).length;\n'
    '    const gwN = (r.gateway_bound || []).length;\n'
    "    setMsg('onboardBleMsg', `自愈扫描完成：PB-GATT 恢复 ${pbN} 台，局域网网关重绑 ${gwN} 台`);\n"
    '    refresh();\n'
    '  }catch(err){\n'
    "    setMsg('onboardBleMsg', '自愈执行失败: ' + err.message, true);\n"
    '  }\n'
    '});\n'
    "if($('gwForm')) $('gwForm').addEventListener('submit', async e => {\n"
    '  e.preventDefault();\n'
    '  try{\n'
    "    await api('api/mesh/gateways', {\n"
    "      method: 'POST',\n"
    '      body: JSON.stringify({\n'
    "        ip: $('gwIp').value.trim(),\n"
    "        token: $('gwToken').value.trim(),\n"
    "        name: $('gwName').value.trim(),\n"
    '      }),\n'
    '    });\n'
    "    $('gwToken').value = '';\n"
    "    setMsg('selfHealMsg', '已保存局域网小米网关配置');\n"
    '    refresh();\n'
    '  }catch(err){\n'
    "    setMsg('selfHealMsg', '保存网关失败: ' + err.message, true);\n"
    '  }\n'
    '});\n'
    '\n'
    "$('mqttForm').addEventListener('submit', async e => {\n"
    '  e.preventDefault();\n'
    '  try{\n'
    "    await api('api/mqtt', {\n"
    "      method: 'POST',\n"
    '      body: JSON.stringify({\n'
    "        enabled: $('mEn').checked,\n"
    "        tls: $('mTls').checked,\n"
    "        host: $('mHost').value,\n"
    "        port: +$('mPort').value || 1883,\n"
    "        username: $('mUser').value,\n"
    "        password: $('mPass').value,\n"
    '      }),\n'
    '    });\n'
    "    $('mPass').value = '';\n"
    '    state.dirty.mqtt = false;\n'
    "    setMsg('mqttMsg', 'MQTT 配置已更新');\n"
    '    refresh();\n'
    "  }catch(err){ setMsg('mqttMsg', '错误: ' + err.message, true); }\n"
    '});\n'
    '\n'
    '// Interactive Switch-Press Learn Mode Dialog\n'
    "const learnDialog = $('learnDialog');\n"
    'let learnHadHit = false;\n'
    "let learnProto = 'auto';\n"
    '\n'
    'function renderLearnState(learn){\n'
    '  if(!learnDialog.open || !learn) return;\n'
    "  const banner = $('learnStatusBanner');\n"
    '  const hits = learn.hits || [];\n'
    '  const sug = learn.suggested;\n'
    '  if(hits.length){\n'
    "    setHtmlIfChanged('learnHitsLog', hits.slice().reverse().map(h =>\n"
    '      `<div><span class="muted">${esc(h.ts)}</span> ${h.mac ? `<span class="mono">${esc(h.mac)}</span> · ` : \'\'}内部 ${esc(h.src_hex)} · ${esc(h.summary)} (${esc(h.bearer)})</div>`\n'
    "    ).join(''));\n"
    '  }else{\n'
    '    setTextIfChanged(\n'
    "      'learnHitsLog',\n"
    '      learn.active\n'
    '        ? `正在监听... 剩余 ${Math.ceil(learn.remaining_s)} 秒（请按一下开关或在米家点一下该设备）`\n'
    "        : '尚未收到按键信号，可关闭后重新开启或检查密钥是否匹配。'\n"
    '    );\n'
    '  }\n'
    "  let bannerCls = 'banner warn';\n"
    "  let bannerTxt = '识别窗口已结束。如未收到信号，请确认 GATT Proxy 已连接且 NetKey 匹配。';\n"
    '  if(sug){\n'
    "    learnProto = sug.proto || 'auto';\n"
    "    bannerCls = 'banner ok';\n"
    "    bannerTxt = `已识别到设备！${sug.mac ? `MAC: ${sug.mac} · ` : ''}检测到 ${sug.ele_num} 路 (${(sug.channels_seen||[]).join(', ')})${learnProto !== 'auto' ? ` · 协议 ${learnProto.toUpperCase()}` : ''}。如果是多键开关，可继续按其他按键自动累加路数，确认后起名保存即可。`;\n"
    "    $('learnAddr').value = String(sug.pri_address);\n"
    "    if(sug.mac && document.activeElement !== $('learnMac') && !$('learnMac').value){\n"
    "      $('learnMac').value = sug.mac;\n"
    '    }\n'
    "    if(document.activeElement !== $('learnEle')){\n"
    "      const curEle = Number($('learnEle').value) || 1;\n"
    "      $('learnEle').value = String(Math.max(curEle, Number(sug.ele_num) || 1));\n"
    '    }\n'
    "    if(document.activeElement !== $('learnCat') && !$('learnTargetDid').value){\n"
    "      $('learnCat').value = sug.category || 'switch';\n"
    '    }\n'
    "    $('btnSaveLearn').disabled = false;\n"
    '    if(!learnHadHit){\n'
    '      learnHadHit = true;\n'
    "      if(!$('learnName').value){\n"
    "        $('learnName').focus();\n"
    '      }\n'
    '    }\n'
    '  }else if(learn.active){\n'
    '    bannerTxt = `监听中（剩余 ${Math.ceil(learn.remaining_s)} 秒）：请走过去按一下你要添加的领普开关（双键/三键把各键各按一遍可自动识别路数）...`;\n'
    '  }\n'
    '  if(banner.className !== bannerCls) banner.className = bannerCls;\n'
    '  if(banner.textContent !== bannerTxt) banner.textContent = bannerTxt;\n'
    '}\n'
    '\n'
    "async function openLearnDialog(targetDid='', targetName=''){\n"
    '  learnHadHit = false;\n'
    '  const existing = targetDid ? state.devicesByDid[targetDid] : null;\n'
    "  learnProto = (existing && existing.proto) ? existing.proto : 'auto';\n"
    "  $('learnTargetDid').value = targetDid || '';\n"
    "  $('learnAddr').value = '';\n"
    "  $('learnName').value = (existing && existing.name) || targetName || '';\n"
    "  $('learnMac').value = (existing && existing.mac) || '';\n"
    "  $('learnCat').value = (existing && existing.category) || 'switch';\n"
    "  $('learnEle').value = String((existing && existing.ele_num) || 1);\n"
    "  $('btnSaveLearn').disabled = true;\n"
    "  setMsg('learnMsg', '');\n"
    '  try{\n'
    "    const r = await api('api/mesh/learn/start', { method: 'POST', body: JSON.stringify({ duration_s: 45, target_did: targetDid }) });\n"
    '    learnDialog.showModal();\n'
    '    renderLearnState(r.learn);\n'
    '    scheduleNextPoll();\n'
    '  }catch(err){\n'
    "    setMsg('devMsg', '开启按键识别失败: ' + err.message, true);\n"
    '  }\n'
    '}\n'
    '\n'
    "$('btnStartLearn').addEventListener('click', () => openLearnDialog());\n"
    "$('btnOnboardLearn').addEventListener('click', () => openLearnDialog());\n"
    "$('btnCloseLearn').addEventListener('click', () => learnDialog.close());\n"
    "learnDialog.addEventListener('close', () => {\n"
    '  scheduleNextPoll();\n'
    "  api('api/mesh/learn/stop', { method: 'POST', body: '{}' }).catch(() => {});\n"
    '});\n'
    '\n'
    "$('learnSaveForm').addEventListener('submit', async e => {\n"
    '  e.preventDefault();\n'
    "  const name = $('learnName').value.trim();\n"
    "  const pri = $('learnAddr').value.trim();\n"
    "  const tdid = $('learnTargetDid').value.trim();\n"
    "  if(!name){ setMsg('learnMsg', '请先给设备起个名字', true); $('learnName').focus(); return; }\n"
    "  if(!pri){ setMsg('learnMsg', '尚未收到设备按键信号', true); return; }\n"
    '  const payload = {\n'
    '    name,\n'
    "    mac: $('learnMac').value.trim(),\n"
    '    pri_address: Number(pri),\n'
    "    category: $('learnCat').value,\n"
    "    ele_num: +$('learnEle').value || 1,\n"
    "    proto: learnProto || 'auto',\n"
    '  };\n'
    '  if(tdid) payload.did = tdid;\n'
    '  try{\n'
    "    await api('api/mesh/devices', {\n"
    "      method: 'POST',\n"
    '      body: JSON.stringify(payload),\n'
    '    });\n'
    "    setMsg('devMsg', `已保存设备「${name}」`);\n"
    '    learnDialog.close();\n'
    '    refresh();\n'
    "  }catch(err){ setMsg('learnMsg', '保存失败: ' + err.message, true); }\n"
    '});\n'
    '\n'
    '// PB-GATT Provisioning Dialog\n'
    "const provDialog = $('provDialog');\n"
    "const btnCloseProv = $('btnCloseProv');\n"
    "btnCloseProv.addEventListener('click', () => { if(!state.provRunning) provDialog.close(); });\n"
    "provDialog.addEventListener('cancel', e => { if(state.provRunning) e.preventDefault(); });\n"
    '\n'
    "$('provForm').addEventListener('submit', async e => {\n"
    '  e.preventDefault();\n'
    '  if(state.provRunning) return;\n'
    "  const btn = $('btnRunProv');\n"
    "  const stepsEl = $('provSteps');\n"
    '  state.provRunning = true;\n'
    '  btn.disabled = true;\n'
    '  btnCloseProv.disabled = true;\n'
    "  provDialog.setAttribute('closedby', 'none');\n"
    '  stepsEl.hidden = false;\n'
    "  stepsEl.textContent = '正在通过 ESPHome 蓝牙代理连接 0x1827 并执行 ECDH 离线配网（最多约 25 秒）...';\n"
    "  setMsg('provMsg', '配网中，请保持设备处于可配网状态...');\n"
    '  try{\n'
    "    const r = await api('api/mesh/provision', {\n"
    "      method: 'POST',\n"
    '      body: JSON.stringify({\n'
    "        mac: $('provMac').value,\n"
    "        name: $('provName').value,\n"
    "        pri_address: $('provAddr').value,\n"
    "        category: $('provCat').value,\n"
    "        proxy_key: $('provProxy').value,\n"
    '        auto_configure: true,\n'
    '      }),\n'
    '    });\n'
    "    stepsEl.textContent = (r.steps || []).join('\\n');\n"
    "    setMsg('provMsg', r.configured\n"
    '      ? `离线配网并自动绑定成功！单播地址 ${fmtHexAddr(r.device.pri_address)}`\n'
    "      : '设备已入网保存；自动下发 AppKey 暂未确认，稍后可在设备表点「下发AppKey」重试');\n"
    '    refresh();\n'
    '  }catch(err){\n'
    "    setMsg('provMsg', '配网失败: ' + err.message, true);\n"
    "    stepsEl.textContent = '失败原因: ' + err.message;\n"
    '  }finally{\n'
    '    state.provRunning = false;\n'
    '    btn.disabled = false;\n'
    '    btnCloseProv.disabled = false;\n'
    "    provDialog.setAttribute('closedby', 'any');\n"
    '  }\n'
    '});\n'
    '\n'
    '// Delegated table actions (no inline onclick)\n'
    "document.addEventListener('click', async e => {\n"
    "  const btn = e.target.closest('button[data-act]');\n"
    '  if(!btn) return;\n'
    '  const act = btn.dataset.act;\n'
    '  try{\n'
    "    if(act === 'del-proxy'){\n"
    '      if(!window.confirm(`确定删除代理 ${btn.dataset.host}:${btn.dataset.port} 吗？`)) return;\n'
    "      await api('api/proxies', { method: 'DELETE', body: JSON.stringify({ host: btn.dataset.host, port: +btn.dataset.port }) });\n"
    '      refresh();\n'
    "    }else if(act === 'test-tx'){\n"
    "      await runProxyTxSelfTest(btn.dataset.proxy || '');\n"
    "    }else if(act === 'ctrl'){\n"
    '      const valRaw = btn.dataset.val;\n'
    "      const value = valRaw === 'true' ? true : (valRaw === 'false' ? false : Number(valRaw));\n"
    "      const r = await api('api/mesh/control', {\n"
    "        method: 'POST',\n"
    '        body: JSON.stringify({ did: btn.dataset.did, siid: +btn.dataset.siid, piid: +btn.dataset.piid, value }),\n'
    '      });\n'
    '      setMsg(\n'
    "        'devMsg',\n"
    '        r.sent\n'
    "          ? `已下发 ${btn.dataset.did} (${btn.dataset.siid}:${btn.dataset.piid}=${value}) · 通道 ${r.bearer || 'ok'} · 协议 ${r.proto || 'auto'} · src=${r.src || ''} seq=${r.seq || ''}`\n"
    "          : `下发失败: ${r.detail || '当前无可用的 GATT Proxy 或 0x2A TX 代理'}`,\n"
    '        !r.sent\n'
    '      );\n'
    "    }else if(act === 'ctrl-num'){\n"
    '      const inp = document.querySelector(`input[data-num-for="${CSS.escape(btn.dataset.did + \'_\' + btn.dataset.siid + \'_\' + btn.dataset.piid)}"]`);\n'
    '      if(!inp) return;\n'
    '      const value = Number(inp.value);\n'
    "      const r = await api('api/mesh/control', {\n"
)
_STR__RAW_INDEX_HTML_10 = (
    "        method: 'POST',\n"
    '        body: JSON.stringify({ did: btn.dataset.did, siid: +btn.dataset.siid, piid: +btn.dataset.piid, value }),\n'
    '      });\n'
    "      setMsg('devMsg', r.sent ? `已设置 ${btn.dataset.did} (${btn.dataset.siid}:${btn.dataset.piid}=${value})` : `下发失败: ${r.detail || ''}`, !r.sent);\n"
    "    }else if(act === 'ctrl-step'){\n"
    '      const inp = document.querySelector(`input[data-num-for="${CSS.escape(btn.dataset.target || \'\')}"]`);\n'
    '      if(!inp) return;\n'
    '      const delta = Number(btn.dataset.delta || 0);\n'
    "      const lo = inp.min !== '' ? Number(inp.min) : -Infinity;\n"
    "      const hi = inp.max !== '' ? Number(inp.max) : Infinity;\n"
    '      const step = Number(inp.step) > 0 ? Number(inp.step) : 1;\n'
    '      const cur = Number.isFinite(Number(inp.value)) ? Number(inp.value) : (Number.isFinite(lo) ? lo : 24);\n'
    '      const next = Math.max(lo, Math.min(hi, Math.round((cur + delta) / step) * step));\n'
    '      const clean = Number.isInteger(step) ? Math.round(next) : Number(next.toFixed(1));\n'
    '      inp.value = String(clean);\n'
    "      const r = await api('api/mesh/control', {\n"
    "        method: 'POST',\n"
    '        body: JSON.stringify({ did: btn.dataset.did, siid: +btn.dataset.siid, piid: +btn.dataset.piid, value: clean }),\n'
    '      });\n'
    "      setMsg('devMsg', r.sent ? `已设置 ${btn.dataset.did} (${btn.dataset.siid}:${btn.dataset.piid}=${clean})` : `下发失败: ${r.detail || ''}`, !r.sent);\n"
    "    }else if(act === 'save-disc'){\n"
    '      const d = state.devicesByDid[btn.dataset.did];\n'
    '      if(!d) return;\n'
    "      await api('api/mesh/devices', {\n"
    "        method: 'POST',\n"
    "        body: JSON.stringify({ did: d.did, name: d.name, pri_address: d.pri_address, category: d.category, ele_num: d.ele_num, mac: d.mac, proto: d.proto || 'auto', room: d.room || d.predicted_room || '' }),\n"
    '      });\n'
    "      setMsg('devMsg', `已将自动发现的设备 ${fmtHexAddr(d.pri_address)} 持久化保存`);\n"
    '      refresh();\n'
    "    }else if(act === 'fill-mesh-mac'){\n"
    "      selectTab('devices');\n"
    "      $('meshDevDrawer').open = true;\n"
    '      resetDevForm();\n'
    "      $('dMac').value = btn.dataset.mac || '';\n"
    "      $('dName').value = 'Mesh ' + (btn.dataset.mac || '').slice(-5);\n"
    "      $('dName').focus();\n"
    "      setMsg('devMsg', '已填入 MAC，填写设备名称后直接点「添加设备」即可（无需填单播地址）');\n"
    "    }else if(act === 'bind-learn'){\n"
    "      await openLearnDialog(btn.dataset.did || '', btn.dataset.name || '');\n"
    "    }else if(act === 'edit-dev'){\n"
    '      const d = state.devicesByDid[btn.dataset.did];\n'
    '      if(!d) return;\n'
    "      selectTab('devices');\n"
    "      $('meshDevDrawer').open = true;\n"
    "      $('dEditDid').value = d.did;\n"
    "      $('dName').value = d.name || '';\n"
    "      $('dAddr').value = d.pri_address ? fmtHexAddr(d.pri_address) : '';\n"
    "      if(isGroupAddr(d.pri_address)) $('advAddrDetails').open = true;\n"
    "      $('dCat').value = d.category || 'switch';\n"
    "      $('dEle').value = String(d.ele_num || 1);\n"
    "      $('dMac').value = d.mac || '';\n"
    "      $('dModel').value = d.model || '';\n"
    "      $('dRoom').value = d.room || '';\n"
    "      $('dProto').value = d.proto || 'auto';\n"
    "      $('btnSaveDev').textContent = '更新设备';\n"
    "      $('btnCancelEdit').hidden = false;\n"
    "      $('dName').focus();\n"
    "    }else if(act === 'query-dev'){\n"
    "      const r = await api('api/mesh/query', { method: 'POST', body: JSON.stringify({ did: btn.dataset.did }) });\n"
    "      setMsg('devMsg', r.queried ? `已查询 ${btn.dataset.did} 状态` : '查询失败: 无可用 GATT Proxy', !r.queried);\n"
    "    }else if(act === 'cfg-dev'){\n"
    "      setMsg('devMsg', `正在为 ${btn.dataset.did} 下发 AppKey 并绑定模型...`);\n"
    "      const r = await api('api/mesh/configure', { method: 'POST', body: JSON.stringify({ did: btn.dataset.did }) });\n"
    "      setMsg('devMsg', r.configured ? `下发成功（已绑定 ${(r.models_bound||[]).length} 个模型）` : `未完成: ${(r.steps||[]).join(' / ')}`, !r.configured);\n"
    '      refresh();\n'
    "    }else if(act === 'del-dev'){\n"
    '      const d = state.devicesByDid[btn.dataset.did];\n'
    '      if(!window.confirm(`确定删除 Mesh 设备「${(d && d.name) || btn.dataset.did}」吗？`)) return;\n'
    "      await api('api/mesh/devices', { method: 'DELETE', body: JSON.stringify({ did: btn.dataset.did }) });\n"
    "      if($('dEditDid').value === btn.dataset.did) resetDevForm();\n"
    '      refresh();\n'
    "    }else if(act === 'quick-save-mb'){\n"
    "      await api('api/mibeacon/devices', {\n"
    "        method: 'POST',\n"
    '        body: JSON.stringify({\n'
    "          mac: btn.dataset.mac || '',\n"
    "          name: btn.dataset.name || '',\n"
    "          room: btn.dataset.room || '',\n"
    "          beaconkey: '',\n"
    '        }),\n'
    '      });\n'
    "      setMsg('onboardBleMsg', `已接入蓝牙设备 ${btn.dataset.name || btn.dataset.mac}`);\n"
    '      refresh();\n'
    "    }else if(act === 'fill-mb'){\n"
    "      selectTab('devices');\n"
    "      $('mbFormDrawer').open = true;\n"
    "      $('mbMac').value = btn.dataset.mac || '';\n"
    "      $('mbName').value = btn.dataset.name || '';\n"
    "      $('mbRoom').value = btn.dataset.room || '';\n"
    "      $('mbKey').focus();\n"
    "    }else if(act === 'del-mb'){\n"
    '      if(!window.confirm(`确定删除 MiBeacon 传感器 ${btn.dataset.mac} 吗？`)) return;\n'
    "      await api('api/mibeacon/devices', { method: 'DELETE', body: JSON.stringify({ mac: btn.dataset.mac }) });\n"
    '      refresh();\n'
    "    }else if(act === 'del-gw'){\n"
    "      await api('api/mesh/gateways', { method: 'DELETE', body: JSON.stringify({ ip: btn.dataset.ip || '' }) });\n"
    "      setMsg('selfHealMsg', `已移除网关 ${btn.dataset.ip || ''}`);\n"
    '      refresh();\n'
    "    }else if(act === 'open-prov'){\n"
    "      $('provMac').value = btn.dataset.mac || '';\n"
    "      $('provProxy').value = btn.dataset.proxy || '';\n"
    "      $('provAddr').value = state.nextAddrHex;\n"
    "      $('provName').value = btn.dataset.name || `SIG Mesh ${state.nextAddrHex}`;\n"
    "      $('provSteps').hidden = true;\n"
    "      $('provSteps').textContent = '';\n"
    "      setMsg('provMsg', '');\n"
    '      provDialog.showModal();\n'
    '    }\n'
    '  }catch(err){\n'
    "    setMsg('devMsg', '操作失败: ' + err.message, true);\n"
    '  }\n'
    '});\n'
    '\n'
    "document.addEventListener('change', async e => {\n"
    '  const colInp = e.target.closest(\'input[data-act="ctrl-color"]\');\n'
    '  if(colInp){\n'
    '    try{\n'
    "      const hex = String(colInp.value || '#ffffff').trim();\n"
    '      const rgbVal = parseInt(hex.slice(1), 16) & 0xffffff;\n'
    "      const r = await api('api/mesh/control', {\n"
    "        method: 'POST',\n"
    '        body: JSON.stringify({ did: colInp.dataset.did, siid: +colInp.dataset.siid, piid: +colInp.dataset.piid, value: rgbVal }),\n'
    '      });\n'
    "      setMsg('devMsg', r.sent ? `已设置 ${colInp.dataset.did} RGB ${hex}` : `下发失败: ${r.detail || ''}`, !r.sent);\n"
    '    }catch(err){\n'
    "      setMsg('devMsg', '操作失败: ' + err.message, true);\n"
    '    }\n'
    '    return;\n'
    '  }\n'
    '  const sel = e.target.closest(\'select[data-act="ctrl-select"]\');\n'
    '  if(!sel) return;\n'
    '  try{\n'
    '    const value = Number(sel.value);\n'
    "    const r = await api('api/mesh/control', {\n"
    "      method: 'POST',\n"
    '      body: JSON.stringify({ did: sel.dataset.did, siid: +sel.dataset.siid, piid: +sel.dataset.piid, value }),\n'
    '    });\n'
    "    setMsg('devMsg', r.sent ? `已设置 ${sel.dataset.did} (${sel.dataset.siid}:${sel.dataset.piid}=${value})` : `下发失败: ${r.detail || ''}`, !r.sent);\n"
    '  }catch(err){\n'
    "    setMsg('devMsg', '操作失败: ' + err.message, true);\n"
    '  }\n'
    '});\n'
    '\n'
    "document.addEventListener('visibilitychange', () => {\n"
    "  if(document.visibilityState === 'hidden'){\n"
    '    clearPollTimer();\n'
    '    closeSse();\n'
    '  }else{\n'
    '    connectSse();\n'
    '    refresh();\n'
    '    if(cloudQrDialog.open && qrFlowId) pollCloudQrOnce();\n'
    '  }\n'
    '});\n'
    '\n'
    'updateConnBadge();\n'
    'connectSse();\n'
    'refresh();\n'
    '</script>\n'
    '</body>\n'
    '</html>\n'
)
_RAW_INDEX_HTML = _STR__RAW_INDEX_HTML_1 + _STR__RAW_INDEX_HTML_2 + _STR__RAW_INDEX_HTML_3 + _STR__RAW_INDEX_HTML_4 + _STR__RAW_INDEX_HTML_5 + _STR__RAW_INDEX_HTML_6 + _STR__RAW_INDEX_HTML_7 + _STR__RAW_INDEX_HTML_8 + _STR__RAW_INDEX_HTML_9 + _STR__RAW_INDEX_HTML_10

_INDEX_HTML = _RAW_INDEX_HTML.replace("__EXM_VERSION__", __version__).replace(
    "__EXM_BOARD_OPTIONS__", _build_board_options_html()
)
del _RAW_INDEX_HTML
del (
    _STR__RAW_INDEX_HTML_1, _STR__RAW_INDEX_HTML_2, _STR__RAW_INDEX_HTML_3, _STR__RAW_INDEX_HTML_4,
    _STR__RAW_INDEX_HTML_5, _STR__RAW_INDEX_HTML_6, _STR__RAW_INDEX_HTML_7, _STR__RAW_INDEX_HTML_8,
    _STR__RAW_INDEX_HTML_9, _STR__RAW_INDEX_HTML_10,
)

_INDEX_CACHE_LOCK = threading.Lock()
_INDEX_HTML_GZIP: bytes | None = None
_INDEX_HTML_ETAG: str = ""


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


_INDEX_HTML_GZIP, _INDEX_HTML_ETAG = _get_index_gzip_and_etag()
