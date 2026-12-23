"""String segment 9 for `template`."""
from __future__ import annotations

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
