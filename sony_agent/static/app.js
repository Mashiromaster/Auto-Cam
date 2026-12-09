import { LivePreview } from './preview.js'
import { ShotGuide } from './guidance.js'

const $ = s => document.querySelector(s)
const $$ = s => [...document.querySelectorAll(s)]
const state = { connected: false, inputAvailable: false, selectedInputId: null, selectedInputKind: null, live: false, photos: [], references: [], prefs: {}, selectedRefs: new Set(), current: null, chatBusy: false, view: 'shoot' }
const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c])
let toastTimer, shotGuide
const localInputs = new Map()

async function api(path, options = {}) {
  const response = await fetch('/api' + path, { ...options, headers: { ...(options.body instanceof FormData ? {} : { 'content-type': 'application/json' }), ...options.headers } })
  if (!response.ok) {
    const data = await response.json().catch(() => ({}))
    throw new Error(typeof data.error === 'string' ? data.error : typeof data.detail === 'string' ? data.detail : `操作失败（${response.status}）`)
  }
  return response.json()
}
const post = (path, body = {}) => api(path, { method: 'POST', body: JSON.stringify(body) })
function toast(text) { $('#toast').textContent = text; $('#toast').classList.remove('hidden'); clearTimeout(toastTimer); toastTimer = setTimeout(() => $('#toast').classList.add('hidden'), 6500) }
function notice(text = '') { $('#notice').textContent = text; $('#notice').classList.toggle('hidden', !text) }
function showView(view) { state.view = view; $$('.view').forEach(e => e.classList.toggle('active', e.id === `view-${view}`)); $$('.nav-item').forEach(e => e.classList.toggle('active', e.dataset.view === view)); syncPreview() }
async function action(button, fn) { if (button.disabled) return; button.disabled = true; try { await fn() } catch (error) { toast(error.message) } finally { button.disabled = false } }

async function refreshStatus() {
  try {
    const data = await api('/status')
    const selected = data.inputs?.selected || null
    const inputChanged = state.selectedInputId !== (selected?.id || null)
    state.connected = data.connected
    state.inputAvailable = !!selected
    state.selectedInputId = selected?.id || null
    state.selectedInputKind = selected?.kind || null
    if (inputChanged) {
      livePreview.stop()
      $('#preview').classList.add('hidden')
      $('#preview').removeAttribute('src')
      if (livePreview.url) URL.revokeObjectURL(livePreview.url)
      livePreview.url = null
      $('#preview-empty').classList.remove('hidden')
      $('#preview-time').textContent = '—'
      $('#preview-label').textContent = selected ? '输入已切换' : '等待输入'
    }
    const status = $('#device-status')
    status.classList.toggle('connected', !!selected)
    const statusText = !selected ? '等待输入' : selected.kind === 'sony' && data.demo ? '演示模式' : selected.kind === 'sony' ? 'Sony 已连接' : selected.kind === 'phone' ? '手机画面已连接' : '电脑摄像头已连接'
    status.replaceChildren(Object.assign(document.createElement('i')), document.createTextNode(statusText))
    $('#camera-model').textContent = selected?.name || data.camera?.model || 'Sony 相机'
    $('#camera-detail').textContent = selected?.kind === 'sony' ? (data.camera ? `${data.camera.port}${data.camera.firmware ? ' · FW ' + data.camera.firmware : ''}` : '通过 USB 连接到电脑') : selected ? '实时视频输入 · 仅支持快照' : '等待连接输入设备'
    $('#backend').textContent = selected?.kind === 'sony' ? data.backend : selected?.kind || '未连接'
    $('#demo-label').classList.toggle('hidden', !(selected?.kind === 'sony' && data.demo))
    $('#connect').textContent = data.connected
      ? selected?.kind === 'sony' ? '重新连接' : '选择 Sony' : '连接相机'
    $('#capture').disabled = !selected
    $('#open-timelapse').disabled = !selected
    $('#focus').disabled = selected?.kind !== 'sony'
    $('#open-camera-options').disabled = selected?.kind !== 'sony'
    $('#refresh-settings').disabled = selected?.kind !== 'sony'
    $('#capture-caption').textContent = selected?.kind === 'sony'
      ? '保留存储卡原片并下载到本机' : selected ? '保存当前画面快照到本机照片库' : '等待输入设备'
    $('#input-note').textContent = selected?.kind === 'sony'
      ? 'Sony 输入已选中：可控制机身参数、自动对焦与实体快门。'
      : selected ? '此输入仅提供实时画面与快照归档；Sony 参数控制和实体快门不可用。'
        : '连接 Sony 相机、添加电脑摄像头，或从手机连接页面共享画面。'
    renderInputs(data.inputs)
    $('#model-label').textContent = data.agent.model
    if (!$('#settings-dialog').open) {
      $('#agent-model').value = data.agent.model
      $('#agent-provider').value = data.agent.provider
    }
    $('#agent-indicator').style.background = data.agent.error ? 'var(--amber)' : data.agent.running ? 'var(--green)' : 'var(--blue)'
    if (data.camera_settings && Object.keys(data.camera_settings).length) renderSettings(data.camera_settings)
    renderJobs(data.jobs || [])
    syncPreview()
  } catch (error) { notice('工作台连接已断开。请确认本机服务仍在运行。') }
}
function renderInputs(inputs = {}) {
  const select = $('#input-source'), sources = inputs.sources || []
  select.innerHTML = sources.length
    ? sources.map(source => `<option value="${escape(source.id)}">${escape(source.name)} · ${source.kind === 'sony' ? 'Sony' : source.kind === 'phone' ? '手机' : '电脑摄像头'}</option>`).join('')
    : '<option value="">等待输入设备</option>'
  select.value = inputs.selected_id || ''
}
function renderSettings(props) {
  if (state.selectedInputKind !== 'sony') {
    for (const select of $$('[data-setting]')) {
      select.replaceChildren(new Option('—', ''))
      select.disabled = true
    }
    $('#finder-exif').textContent = '实时输入 · 无机身参数'
    return
  }
  for (const select of $$('[data-setting]')) {
    const prop = props[select.dataset.setting]
    if (!prop || state.selectedInputKind !== 'sony') { select.disabled = true; continue }
    if (document.activeElement === select) continue
    const values = prop.choices?.length ? prop.choices : [prop.current]
    select.innerHTML = values.map(v => `<option value="${escape(v)}">${escape(v)}</option>`).join('')
    select.value = prop.current; select.disabled = prop.readonly || !prop.choices?.length
    select.title = prop.readonly ? '当前模式只读' : prop.label || ''
  }
  const get = key => props[key]?.current || '—'
  $('#finder-exif').textContent = `${get('shutter')}   ƒ ${get('aperture').replace(/^f\//, '')}   ISO ${get('iso')}`
}
async function connect() {
  $('#connect').textContent = '正在连接…'
  livePreview.stop()
  try { await post('/connect'); notice(); await refreshStatus(); await refreshSettings(); toast('相机已连接，可以开启预览。') }
  catch (error) { notice(error.message); throw error }
}
async function refreshSettings() { const data = await api('/settings?refresh=true'); renderSettings(data.settings) }
function cameraSocket(ticket) {
  const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
  return new WebSocket(`${protocol}//${location.host}/api/inputs/stream`)
}
function releaseLocalCamera(client) {
  clearInterval(client.frameTimer)
  client.frameTimer = null
  client.framePending = false
  client.stream?.getTracks().forEach(track => track.stop())
  client.stream = null
  if (client.video) { client.video.pause(); client.video.srcObject = null }
}
async function startLocalCamera(client) {
  if (client.stream) return
  client.stream = await navigator.mediaDevices.getUserMedia({
    video: {
      deviceId: { exact: client.deviceId },
      width: { ideal: 1280 },
      height: { ideal: 720 },
      frameRate: { ideal: 30 },
    },
    audio: false,
  })
  client.stream.getVideoTracks()[0]?.addEventListener('ended', () => client.socket?.close())
  try {
    if (!client.video) {
      client.video = document.createElement('video')
      client.video.muted = true
      client.video.playsInline = true
      Object.assign(client.video.style, { position: 'fixed', width: '1px', height: '1px', opacity: '0', pointerEvents: 'none' })
      document.body.append(client.video)
    }
    client.video.srcObject = client.stream
    await client.video.play()
    client.canvas = document.createElement('canvas')
    const scale = Math.min(1, 1280 / client.video.videoWidth, 720 / client.video.videoHeight)
    client.canvas.width = Math.round(client.video.videoWidth * scale)
    client.canvas.height = Math.round(client.video.videoHeight * scale)
    client.frameTimer = setInterval(() => {
      if (!client.active || client.framePending || client.socket?.readyState !== WebSocket.OPEN) return
      client.framePending = true
      client.canvas.getContext('2d').drawImage(client.video, 0, 0, client.canvas.width, client.canvas.height)
      client.canvas.toBlob(async blob => {
        try {
          if (blob && client.active && client.socket?.readyState === WebSocket.OPEN) client.socket.send(await blob.arrayBuffer())
        } finally { client.framePending = false }
      }, 'image/jpeg', 0.72)
    }, 1000 / 15)
  } catch (error) {
    releaseLocalCamera(client)
    throw error
  }
}
async function addComputerCamera() {
  if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
    throw new Error('浏览器摄像头需要安全页面。电脑请用 localhost 或 HTTPS 打开工作台。')
  }
  const probe = await navigator.mediaDevices.getUserMedia({ video: true, audio: false })
  probe.getTracks().forEach(track => track.stop())
  const devices = (await navigator.mediaDevices.enumerateDevices()).filter(device => device.kind === 'videoinput')
  const select = $('#computer-camera-device')
  select.replaceChildren(...devices.map((device, index) => {
    const option = document.createElement('option')
    option.value = device.deviceId
    option.textContent = device.label || `摄像头 ${index + 1}`
    return option
  }))
  if (!devices.length) throw new Error('浏览器没有发现可用摄像头。')
  $('#computer-camera-error').textContent = ''
  $('#computer-camera-dialog').showModal()
}
async function enableComputerCamera() {
  const select = $('#computer-camera-device'), device = select.selectedOptions[0]
  if (!device) throw new Error('请先选择摄像头。')
  const { source_id, ticket } = await post('/inputs/register', { name: device.textContent })
  const client = { sourceId: source_id, ticket, deviceId: select.value, name: device.textContent,
    socket: null, stream: null, video: null, canvas: null, active: false, frameTimer: null, framePending: false }
  localInputs.set(source_id, client)
  const socket = cameraSocket(ticket)
  client.socket = socket
  $('#computer-camera-error').textContent = '正在连接摄像头…'
  socket.onopen = () => socket.send(JSON.stringify({ type: 'hello', kind: 'computer', name: client.name, ticket }))
  socket.onmessage = async event => {
    const message = JSON.parse(event.data)
    if (message.type === 'connected') {
      try {
        await post('/inputs/select', { source_id: client.sourceId })
        $('#computer-camera-dialog').close()
        await refreshStatus()
      } catch (error) {
        $('#computer-camera-error').textContent = error.message
        toast(error.message)
        client.socket.close()
      }
    } else if (message.type === 'active') {
      client.active = message.active
      if (client.active) {
        try { await startLocalCamera(client) }
        catch (error) {
          $('#computer-camera-error').textContent = `无法开启摄像头：${error.message}`
          toast(error.message)
          client.socket.close()
        }
      } else releaseLocalCamera(client)
    } else if (message.type === 'error') {
      $('#computer-camera-error').textContent = message.message
      toast(message.message)
    }
  }
  socket.onerror = () => {
    const message = '实时连接失败：请确认工作台后端支持 WebSocket，然后重试。'
    $('#computer-camera-error').textContent = message
    toast(message)
  }
  socket.onclose = () => {
    releaseLocalCamera(client)
    client.video?.remove()
    localInputs.delete(source_id)
    if ($('#computer-camera-dialog').open && $('#computer-camera-error').textContent === '正在连接摄像头…') {
      $('#computer-camera-error').textContent = '摄像头连接已断开，请重试。'
    }
    refreshStatus()
  }
}
async function selectInput(sourceId) {
  if (!sourceId) return
  await post('/inputs/select', { source_id: sourceId })
  await refreshStatus()
}
const livePreview = new LivePreview($('#preview'), ({ fps }) => {
  $('#preview').classList.remove('hidden'); $('#preview-empty').classList.add('hidden')
  $('#preview-time').textContent = `${fps ? fps.toFixed(1) + ' fps · ' : ''}${new Date().toLocaleTimeString('zh-CN', { hour12: false })}`
  $('#preview-label').textContent = 'LIVE VIEW'; notice()
  shotGuide?.frameUpdated()
}, async error => {
  state.live = false; livePreview.stop(); $('#live-toggle').textContent = '重试预览'
  const data = await api('/status').catch(() => ({})); notice(data.preview?.error || error.message)
})
function syncPreview() {
  if (state.live && state.inputAvailable && !document.hidden && state.view === 'shoot' && !$('#photo-dialog').open) livePreview.start()
  else livePreview.stop()
  shotGuide?.contextChanged()
}
document.addEventListener('visibilitychange', () => {
  syncPreview()
  for (const client of localInputs.values()) {
    if (document.hidden) releaseLocalCamera(client)
    else if (client.active) startLocalCamera(client).catch(error => { toast(`无法恢复摄像头：${error.message}`); client.socket.close() })
  }
})
window.addEventListener('pagehide', () => livePreview.stop())
$('#photo-dialog').addEventListener('close', syncPreview)
function shortTime(iso) { return new Date(iso).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false }) }
function photoName(p) { return p.metadata.demo ? '演示照片' : p.kind === 'graded' ? '调色版本' : p.metadata.snapshot ? `${p.metadata.input_source || '摄像头'} 快照` : p.metadata.raw ? '原格式文件' : '相机回传' }
function card(p, reference = false) {
  const selected = reference ? state.selectedRefs.has(p.id) : p.selected
  return `<button class="photo-card ${selected ? 'chosen' : ''}" data-${reference ? 'reference' : 'photo'}="${p.id}"><img loading="lazy" src="${p.thumb_url}" alt="${escape(reference ? '风格参考图' : photoName(p))}" onerror="this.style.visibility='hidden'"><span class="picked ${selected ? '' : 'hidden'}">✓</span><span class="card-info"><span>${reference ? escape(p.metadata.original_name || '参考照片') : photoName(p)}</span><span>${reference ? '参考' : '★'.repeat(p.rating) || shortTime(p.created)}</span></span></button>`
}
async function refreshPhotos() {
  state.photos = (await api('/photos')).photos
  $('#photo-count').textContent = state.photos.length
  const photos = $('#only-selected').checked ? state.photos.filter(p => p.selected) : state.photos
  $('#photo-grid').innerHTML = photos.map(p => card(p)).join('')
  $('#library-empty').classList.toggle('hidden', photos.length > 0)
  $('#filmstrip').innerHTML = state.photos.length ? state.photos.slice(0, 10).map(p => `<button class="film-frame" data-photo="${p.id}"><img src="${p.thumb_url}" alt="${photoName(p)}"><span>${shortTime(p.created)} · ${photoName(p)}</span></button>`).join('') : '<p class="muted">拍摄的照片将在这里出现。</p>'
}
const presetColors = { natural: '#a6b5b4', soft_daylight: '#c2bda8', warm_film: '#b78e6d', cinema: '#728c9c', monochrome: '#a4a7ab' }
async function refreshStyles() {
  const data = await api('/styles'); state.references = data.references; state.prefs = data.preferences
  state.selectedRefs = new Set(state.prefs.reference_ids || [])
  if (document.activeElement !== $('#preference-notes')) $('#preference-notes').value = state.prefs.notes || ''
  renderReferences()
  shotGuide?.setReferences(state.references)
  $('#preset-list').innerHTML = Object.entries(data.presets).map(([id, p]) => `<button class="preset-card ${id === (state.prefs.default_preset || 'natural') ? 'selected' : ''}" data-preset="${id}"><i style="background:${presetColors[id]}"></i>${escape(p.name)}</button>`).join('')
  $('#grade-preset').innerHTML = Object.entries(data.presets).map(([id, p]) => `<option value="${id}">${escape(p.name)}</option>`).join('')
}
function renderReferences() {
  $('#reference-grid').innerHTML = state.references.map(p => card(p, true)).join('')
  $('#reference-selection').textContent = state.selectedRefs.size ? `已选择 ${state.selectedRefs.size} 张参考图` : '尚未选择参考图'
  $('#grade-reference').innerHTML = '<option value="">不进行参考图色彩匹配</option>' + state.references.map((p, i) => `<option value="${p.id}">${escape(p.metadata.original_name || `参考图 ${i + 1}`)}</option>`).join('')
}
function drawHistogram(histogram) {
  const canvas = $('#histogram'), ctx = canvas.getContext('2d'); ctx.clearRect(0, 0, 160, 42)
  if (!histogram) return
  const max = Math.max(...histogram, 1); ctx.fillStyle = '#d4dde8'
  histogram.forEach((v, i) => ctx.fillRect(i * 2.5, 42 - v / max * 40, 2, v / max * 40))
}
async function openPhoto(id) {
  comparing = false
  $('#compare-original').textContent = '查看原片'
  const { photo } = await api(`/photos/${id}/review?include_image=false`); state.current = photo
  $('#detail-image').src = photo.url; $('#detail-title').textContent = photoName(photo)
  const e = photo.metadata.exif || {}
  const seconds = Number(e.shutter)
  const shutter = Number.isFinite(seconds) && seconds > 0 ? (seconds < 1 ? `1/${Math.round(1 / seconds)} s` : `${seconds} s`) : e.shutter || ''
  $('#detail-exif').textContent = [photo.metadata.input_source, e.model, `${photo.metadata.width || '—'} × ${photo.metadata.height || '—'}`, e.focal_length ? `${e.focal_length} mm` : '', e.aperture ? `ƒ ${e.aperture}` : '', shutter, e.iso ? `ISO ${e.iso}` : ''].filter(Boolean).join(' · ')
  $('#detail-metrics').innerHTML = [['平均亮度', photo.metadata.brightness], ['高光溢出', photo.metadata.clipped_highlights == null ? '—' : `${(photo.metadata.clipped_highlights * 100).toFixed(1)}%`], ['曝光统计参考', photo.metadata.technical_score == null ? '—' : `${photo.metadata.technical_score} / 100`]].map(([k, v]) => `<div class="metric-row"><span>${k}</span><b>${escape(v)}</b></div>`).join('')
  $('#detail-warnings').textContent = (photo.metadata.warnings || [photo.metadata.note || '']).join('\n')
  $('#rating-stars').innerHTML = [1, 2, 3, 4, 5].map(n => `<button aria-label="评分 ${n} 星" data-rating="${n}" class="${n <= photo.rating ? 'on' : ''}">★</button>`).join('')
  $('#select-photo').textContent = photo.selected ? '✓ 已选中' : '选中这张'
  $('#download-photo').href = photo.url
  $('#grade-preset').value = state.prefs.default_preset || 'natural'
  $('#grade-reference').value = [...state.selectedRefs][0] || ''
  $('#compare-original').classList.toggle('hidden', !photo.parent_id)
  $('#grade-photo').disabled = !!photo.metadata.raw
  drawHistogram(photo.metadata.histogram)
  if (!$('#photo-dialog').open) $('#photo-dialog').showModal()
  syncPreview()
}
function addMessage(role, text, error = false) {
  $('.assistant-welcome')?.remove()
  const el = document.createElement('div'); el.className = `chat-message ${role}${error ? ' error' : ''}`
  const label = document.createElement('div'); label.className = 'role'; label.textContent = role === 'user' ? '你' : 'SONY CAM AGENT'
  const content = document.createElement('div'); content.textContent = text; el.append(label, content); $('#messages').append(el); $('#messages').scrollTop = $('#messages').scrollHeight
}
function activity(text) { $('#agent-activity').textContent = text; $('#agent-activity').classList.toggle('hidden', !text) }
async function sendChat(message) {
  if (state.chatBusy || !message.trim()) return
  state.chatBusy = true; $('#chat-send').disabled = true; $('#chat-stop').classList.remove('hidden'); $('#chat-input').value = ''
  addMessage('user', message); activity('正在连接 DeepSeek Harness…')
  try {
    const response = await fetch('/api/chat', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ message, include_preview: $('#include-preview').checked, reference_ids: [...state.selectedRefs].slice(0, 4), photo_id: state.current?.id || null }) })
    if (!response.ok) { const data = await response.json(); throw new Error(data.detail || data.error || '无法连接助手') }
    const reader = response.body.getReader(), decoder = new TextDecoder(); let buffer = '', completed = false
    while (true) {
      const { done, value } = await reader.read(); if (done) break
      buffer += decoder.decode(value, { stream: true })
      let index
      while ((index = buffer.indexOf('\n\n')) >= 0) {
        const line = buffer.slice(0, index); buffer = buffer.slice(index + 2)
        if (!line.startsWith('data: ')) continue
        const event = JSON.parse(line.slice(6))
        if (event.type === 'done') { completed = true; addMessage('assistant', event.response || event.error || '本轮未完成。', !event.ok) }
        else if (event.event === 'tool') activity(`正在执行 · ${event.name}`)
        else if (event.event === 'tool_result') activity(event.isError ? '工具返回错误，助手正在检查…' : '操作已返回，正在回看…')
        else if (event.event === 'notice') activity(event.text)
      }
    }
    if (!completed) throw new Error('对话连接提前结束。请检查照片库，勿因网络中断重复拍摄。')
  } catch (error) { addMessage('assistant', error.message, true) }
  finally { state.chatBusy = false; $('#chat-send').disabled = false; $('#chat-stop').classList.add('hidden'); activity(''); await Promise.all([refreshPhotos(), refreshStatus(), refreshStyles()]) }
}
function renderJobs(jobs) {
  $('#jobs').innerHTML = jobs.filter(j => j.status === 'running' || j.status === 'failed').map(j => `<div class="job-row"><span>间隔拍摄 ${j.done} / ${j.total} · ${j.status === 'failed' ? escape(j.error) : '运行中'}</span>${j.status === 'running' ? `<button class="text-button" data-stop-job="${j.id}">停止后续拍摄</button>` : ''}</div>`).join('')
}

document.addEventListener('click', event => {
  const target = event.target.closest('button'); if (!target) return
  if (target.dataset.view) showView(target.dataset.view)
  if (target.dataset.close) $(`#${target.dataset.close}`).close()
  if (target.dataset.photo) openPhoto(target.dataset.photo).catch(e => toast(e.message))
  if (target.dataset.reference) { const id = target.dataset.reference; state.selectedRefs.has(id) ? state.selectedRefs.delete(id) : state.selectedRefs.add(id); if (state.selectedRefs.size > 12) state.selectedRefs.delete(id); renderReferences() }
  if (target.dataset.preset) { state.prefs.default_preset = target.dataset.preset; $$('.preset-card').forEach(el => el.classList.toggle('selected', el === target)); toast('已选择调色起点，保存个人偏好后用于后续拍摄。') }
  if (target.dataset.rating) action(target, async () => { await api(`/photos/${state.current.id}`, { method: 'PATCH', body: JSON.stringify({ rating: Number(target.dataset.rating) }) }); await openPhoto(state.current.id); await refreshPhotos() })
  if (target.dataset.stopJob) action(target, async () => { const data = await post(`/jobs/${target.dataset.stopJob}/stop`); toast(data.note); await refreshStatus() })
  if (target.closest('.suggestions')) sendChat(target.textContent)
})
$('#connect').onclick = event => action(event.currentTarget, connect)
$('#refresh-settings').onclick = event => action(event.currentTarget, refreshSettings)
$('#input-source').onchange = event => action(event.currentTarget, () => selectInput(event.target.value))
$('#add-computer-camera').onclick = event => action(event.currentTarget, addComputerCamera)
$('#enable-computer-camera').onclick = event => action(event.currentTarget, enableComputerCamera)
$('#pair-phone').onclick = event => action(event.currentTarget, async () => {
  const pair = await post('/inputs/pair')
  const link = $('#phone-camera-url')
  link.href = pair.url
  link.textContent = pair.url
  $('#phone-pair-code').textContent = pair.code
  $('#phone-pair-dialog').showModal()
})
$('#grid').onclick = () => $('#grid-lines').classList.toggle('hidden')
$('#live-toggle').onclick = () => { state.live = !state.live; $('#live-toggle').textContent = state.live ? '暂停预览' : '开启预览'; if (state.live && !state.inputAvailable) { state.live = false; $('#live-toggle').textContent = '开启预览'; toast('请先连接或选择一个摄像头输入。') } else { if (state.live) $('#preview-label').textContent = '正在连接预览…'; else $('#preview-label').textContent = '预览已暂停'; syncPreview() } }
$$('[data-setting]').forEach(select => select.onchange = () => action(select, async () => { const result = await post('/settings', { changes: { [select.dataset.setting]: select.value } }); renderSettings(result.settings); toast(result.verified ? '参数已写入并读回确认' : '相机读回值与请求不同，请检查机身模式。') }))
$('#capture').onclick = event => action(event.currentTarget, async () => { if (!state.inputAvailable) throw new Error('请先连接或选择一个摄像头输入。'); const wasLive = state.live, inputId = state.selectedInputId, inputKind = state.selectedInputKind; state.live = false; syncPreview(); toast(inputKind === 'sony' ? '正在曝光并下载照片…' : '正在保存当前画面快照…'); try { const data = await post('/capture', { input_source_id: inputId }); await refreshPhotos(); if (data.photos.find(p => !p.metadata.raw)) await openPhoto(data.photos.find(p => !p.metadata.raw).id); toast(data.demo ? '演示照片已生成，未触发真实快门' : inputKind === 'sony' ? '照片已下载，原片保留' : '画面快照已归档') } finally { state.live = wasLive; await refreshStatus() } })
$('#focus').onclick = event => action(event.currentTarget, async () => { const data = await post('/focus'); toast(data.focus_confirmed ? '相机已确认对焦' : data.note || '已提交对焦请求') })
$('#only-selected').onchange = refreshPhotos
$('#save-preferences').onclick = event => action(event.currentTarget, async () => { await api('/preferences', { method: 'PATCH', body: JSON.stringify({ notes: $('#preference-notes').value, reference_ids: [...state.selectedRefs], default_preset: state.prefs.default_preset || 'natural' }) }); toast('个人偏好已保存'); await refreshStyles() })
$('#reference-upload').onchange = async event => { for (const file of event.target.files) { const data = new FormData(); data.append('file', file); try { await api('/references', { method: 'POST', body: data }); toast(`已添加 ${file.name}`) } catch (error) { toast(error.message) } } await refreshStyles(); event.target.value = '' }
$('#select-photo').onclick = event => action(event.currentTarget, async () => { await api(`/photos/${state.current.id}`, { method: 'PATCH', body: JSON.stringify({ selected: !state.current.selected }) }); await openPhoto(state.current.id); await refreshPhotos() })
$('#grade-strength').oninput = event => $('#strength-value').textContent = event.target.value + '%'
$('#grade-photo').onclick = event => action(event.currentTarget, async () => { toast('正在创建调色版本…'); const result = await post(`/photos/${state.current.id}/grade`, { preset: $('#grade-preset').value, strength: Number($('#grade-strength').value) / 100, reference_id: $('#grade-reference').value || null }); await refreshPhotos(); await openPhoto(result.photo.id); toast('调色版本已保存，原片未修改') })
let comparing = false
$('#compare-original').onclick = async () => { if (!state.current?.parent_id) return; const parent = state.photos.find(p => p.id === state.current.parent_id); if (!parent) return; comparing = !comparing; $('#detail-image').src = comparing ? parent.url : state.current.url; $('#compare-original').textContent = comparing ? '返回调色版本' : '查看原片' }
$('#chat-form').onsubmit = event => { event.preventDefault(); sendChat($('#chat-input').value) }
$('#chat-input').onkeydown = event => { if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); sendChat(event.target.value) } }
$('#chat-stop').onclick = event => action(event.currentTarget, async () => { const data = await post('/chat/stop'); toast(data.note) })
$('#open-settings').onclick = () => $('#settings-dialog').showModal()
$('#open-camera-options').onclick = event => action(event.currentTarget, async () => { await refreshSettings(); $('#camera-options-dialog').showModal() })
$('#save-agent-config').onclick = event => action(event.currentTarget, async () => { const body = { model: $('#agent-model').value, provider: $('#agent-provider').value }; if ($('#api-key').value) body.api_key = $('#api-key').value; const data = await post('/agent/config', body); $('#api-key').value = ''; $('#config-result').textContent = data.note; await refreshStatus() })
$('#open-timelapse').onclick = () => $('#timelapse-dialog').showModal()
$('#start-job').onclick = event => action(event.currentTarget, async () => { await post('/jobs', { count: Number($('#job-count').value), interval_s: Number($('#job-interval').value) }); $('#timelapse-dialog').close(); toast('间隔拍摄已开始，可在工作台停止'); await refreshStatus() })
setInterval(async () => { if (!document.hidden) { await refreshStatus(); if (!state.chatBusy) await refreshPhotos() } }, 6500)
shotGuide = new ShotGuide({ api, post, context: () => ({ connected: state.inputAvailable, live: state.live, view: state.view, photoOpen: $('#photo-dialog').open, chatBusy: state.chatBusy }), referencesChanged: refreshStyles })
await Promise.all([refreshStatus(), refreshPhotos(), refreshStyles(), shotGuide.init()])
try { for (const message of (await api('/chat/history')).messages) addMessage(message.role, message.text, message.ok === false) } catch {}
window.addEventListener('pagehide', () => {
  for (const client of localInputs.values()) {
    client.socket?.close()
    releaseLocalCamera(client)
  }
})
