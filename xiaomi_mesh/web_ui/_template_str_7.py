"""String segment 7 for `template`."""
from __future__ import annotations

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
