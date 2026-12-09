const MAX_BUFFER = 8 * 1024 * 1024
const decoder = new TextDecoder()

export class MultipartJPEG {
  constructor() { this.buffer = new Uint8Array(); this.part = null }

  push(chunk) {
    if (this.buffer.length + chunk.length > MAX_BUFFER) throw new Error('Preview buffer too large')
    const joined = new Uint8Array(this.buffer.length + chunk.length)
    joined.set(this.buffer); joined.set(chunk, this.buffer.length); this.buffer = joined
    const frames = []
    while (true) {
      if (!this.part) {
        let end = -1
        for (let i = 0; i < this.buffer.length - 3; i++) {
          if (this.buffer[i] === 13 && this.buffer[i + 1] === 10 && this.buffer[i + 2] === 13 && this.buffer[i + 3] === 10) { end = i; break }
        }
        if (end < 0) {
          if (this.buffer.length > 16384) throw new Error('Preview header buffer too large')
          break
        }
        const header = decoder.decode(this.buffer.subarray(0, end))
        const fields = Object.fromEntries(header.split('\r\n').slice(1).map(line => {
          const colon = line.indexOf(':'); return [line.slice(0, colon).toLowerCase(), line.slice(colon + 1).trim()]
        }))
        if (!/^\d+$/.test(fields['content-length'] || '')) throw new Error('Invalid preview content length')
        const length = Number(fields['content-length'])
        if (!length || length > MAX_BUFFER / 2) throw new Error('Invalid preview content length')
        if (fields['content-type'] !== 'image/jpeg') throw new Error('Unexpected preview content type')
        this.part = { length, sequence: Number(fields['x-sequence']), capturedAt: Number(fields['x-captured-at']) }
        this.buffer = this.buffer.slice(end + 4)
      }
      if (this.buffer.length < this.part.length + 2) break
      const { length, sequence, capturedAt } = this.part
      if (this.buffer[length] !== 13 || this.buffer[length + 1] !== 10) throw new Error('Invalid preview frame boundary')
      frames.push({ data: this.buffer.slice(0, length), sequence, capturedAt })
      this.buffer = this.buffer.slice(length + 2); this.part = null
    }
    return frames
  }
}

export class LivePreview {
  constructor(image, onFrame, onError) {
    this.image = image; this.onFrame = onFrame; this.onError = onError
    this.controller = null; this.url = null; this.imageFallback = false
  }

  start() {
    if (this.controller) return
    const controller = new AbortController(); this.controller = controller
    this.run(controller).catch(error => {
      if (!controller.signal.aborted && this.controller === controller) this.onError(error)
    }).finally(() => { if (this.controller === controller) this.controller = null })
  }

  stop() { this.controller?.abort(); this.controller = null }

  async run(controller) {
    try { await this.runFetch(controller) }
    catch (error) {
      if (controller.signal.aborted || !(error instanceof TypeError)) throw error
      await this.runImageFallback(controller)
    }
  }

  async runImageFallback(controller) {
    const { signal } = controller
    this.imageFallback = true
    await new Promise((resolve, reject) => {
      let loaded = false, refreshTimer = null
      const cleanup = () => {
        clearInterval(refreshTimer)
        signal.removeEventListener('abort', onAbort)
        this.image.removeEventListener('load', onLoad)
        this.image.removeEventListener('error', onError)
      }
      const onAbort = () => {
        cleanup()
        this.imageFallback = false
        this.image.removeAttribute('src')
        resolve()
      }
      const onLoad = () => {
        if (loaded || signal.aborted) return
        loaded = true
        this.onFrame({ fps: 0, sequence: 0 })
        refreshTimer = setInterval(() => this.onFrame({ fps: 0, sequence: 0 }), 1000)
      }
      const onError = () => {
        cleanup()
        this.imageFallback = false
        reject(new Error('实时预览无法加载，请检查摄像头连接后重试。'))
      }
      signal.addEventListener('abort', onAbort, { once: true })
      this.image.addEventListener('load', onLoad)
      this.image.addEventListener('error', onError, { once: true })
      this.image.src = `/api/preview/stream?transport=image&ts=${Date.now()}`
    })
  }

  async runFetch(controller) {
    const { signal } = controller
    const response = await fetch('/api/preview/stream', { signal, cache: 'no-store' })
    if (!response.ok) { const data = await response.json().catch(() => ({})); throw new Error(data.error || '预览连接失败') }
    const reader = response.body.getReader(), parser = new MultipartJPEG()
    let pending = null, painting = null, rendered = 0, windowCount = 0, windowStart = performance.now(), fps = 0
    const paint = async () => {
      while (pending && !signal.aborted) {
        const frame = pending; pending = null
        const url = URL.createObjectURL(new Blob([frame.data], { type: 'image/jpeg' }))
        let displayed = false
        try {
          const candidate = new Image(); candidate.src = url; await candidate.decode()
          if (signal.aborted || this.controller !== controller) return
          this.image.src = url
          if (this.url) URL.revokeObjectURL(this.url)
          this.url = url; displayed = true; rendered++; windowCount++
          const now = performance.now()
          if (now - windowStart >= 750) { fps = windowCount * 1000 / (now - windowStart); windowStart = now; windowCount = 0 }
          this.image.dataset.renderedFrames = rendered
          this.image.dataset.sequence = frame.sequence
          this.image.dataset.frameAgeMs = Math.max(0, Date.now() - frame.capturedAt).toFixed(1)
          this.image.dataset.fps = fps.toFixed(1)
          this.onFrame({ fps, sequence: frame.sequence })
        } finally { if (!displayed) URL.revokeObjectURL(url) }
      }
    }
    const schedule = () => {
      if (painting || !pending || signal.aborted) return
      painting = paint().catch(error => {
        if (!signal.aborted && this.controller === controller) { this.onError(error); controller.abort() }
      }).finally(() => { painting = null; schedule() })
    }
    try {
      while (!signal.aborted) {
        const { value, done } = await reader.read()
        if (done) { if (!signal.aborted) throw new Error('预览已中断，请检查相机连接后重试。'); break }
        const frames = parser.push(value)
        // Read continuously while decoding; retain only the latest complete image.
        if (frames.length) { pending = frames.at(-1); schedule() }
      }
    } finally {
      pending = null
      await reader.cancel().catch(() => {})
      await painting
    }
  }
}
