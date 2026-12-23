"""String segment 6 for `template`."""
from __future__ import annotations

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
