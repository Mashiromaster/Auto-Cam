const $ = selector => document.querySelector(selector)
const form = $('#connect-form')
const button = $('#connect-phone')
const status = $('#remote-status')
const video = $('#phone-preview')
const canvas = document.createElement('canvas')
let socket, stream, frameTimer, sourceName, active = false, framePending = false

function stopFrames() {
  clearInterval(frameTimer)
  frameTimer = null
  framePending = false
}

function stopCamera() {
  stopFrames()
  stream?.getTracks().forEach(track => track.stop())
  stream = null
  video.srcObject = null
  video.classList.remove('active')
  $('#preview-empty').hidden = false
}

async function startCamera() {
  if (stream) return
  stream = await navigator.mediaDevices.getUserMedia({
    video: {
      facingMode: { ideal: $('#facing').value },
      width: { ideal: 1280 },
      height: { ideal: 720 },
      frameRate: { ideal: 30 },
    },
    audio: false,
  })
  stream.getVideoTracks()[0]?.addEventListener('ended', () => socket?.close())
  try {
    video.srcObject = stream
    await video.play()
    video.classList.add('active')
    $('#preview-empty').hidden = true
    const scale = Math.min(1, 1280 / video.videoWidth, 720 / video.videoHeight)
    canvas.width = Math.round(video.videoWidth * scale)
    canvas.height = Math.round(video.videoHeight * scale)
  } catch (error) {
    stopCamera()
    throw error
  }
}

function startFrames() {
  if (frameTimer) return
  frameTimer = setInterval(() => {
    if (!active || framePending || !stream || socket?.readyState !== WebSocket.OPEN) return
    framePending = true
    canvas.getContext('2d').drawImage(video, 0, 0, canvas.width, canvas.height)
    canvas.toBlob(async blob => {
      try {
        if (blob && active && socket?.readyState === WebSocket.OPEN) socket.send(await blob.arrayBuffer())
      } finally {
        framePending = false
      }
    }, 'image/jpeg', 0.72)
  }, 1000 / 15)
}

form.addEventListener('submit', async event => {
  event.preventDefault()
  if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
    status.textContent = '手机摄像头需要 HTTPS 安全连接。请检查工作台地址和局域网证书。'
    return
  }
  button.disabled = true
  status.textContent = '正在配对…'
  try {
    sourceName = `手机${$('#facing').value === 'environment' ? '后置' : '前置'}摄像头`
    await startCamera()
    const response = await fetch('/api/inputs/claim', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ code: $('#pair-code').value.trim() }),
    })
    const result = await response.json()
    if (!response.ok) throw new Error(result.detail || '配对失败，请重新生成配对码。')
    const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
    socket = new WebSocket(`${protocol}//${location.host}/api/inputs/stream`)
    socket.onopen = () => {
      socket.send(JSON.stringify({ type: 'hello', kind: 'phone', name: sourceName, ticket: result.ticket }))
      status.textContent = '等待工作台选择此画面…'
    }
    socket.onmessage = async message => {
      const data = JSON.parse(message.data)
      if (data.type === 'connected') status.textContent = '已连接到工作台；可在电脑端切换输入设备。'
      if (data.type === 'active') {
        active = data.active
        if (active) {
          try { await startCamera(); startFrames(); status.textContent = '正在向工作台传送实时画面。' }
          catch (error) { status.textContent = `无法开启摄像头：${error.message}` }
        } else {
          stopCamera()
          status.textContent = '已连接，当前未选中；手机摄像头已暂停。'
        }
      }
      if (data.type === 'error') status.textContent = data.message
    }
    socket.onerror = () => { status.textContent = '连接中断。请保持手机和工作台在同一 Wi‑Fi 网络。' }
    socket.onclose = () => {
      active = false
      stopCamera()
      button.disabled = false
      status.textContent = '已断开。请回到电脑工作台重新配对。'
    }
  } catch (error) {
    stopCamera()
    button.disabled = false
    status.textContent = error.message
  }
})

window.addEventListener('pagehide', () => {
  socket?.close()
  stopCamera()
})
document.addEventListener('visibilitychange', () => {
  if (document.hidden) stopCamera()
  else if (active) startCamera().then(startFrames).catch(error => { status.textContent = `无法恢复摄像头：${error.message}` })
})
