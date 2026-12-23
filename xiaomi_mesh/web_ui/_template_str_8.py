"""String segment 8 for `template`."""
from __future__ import annotations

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
