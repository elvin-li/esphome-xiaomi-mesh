"""String segment 10 for `template`."""
from __future__ import annotations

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
