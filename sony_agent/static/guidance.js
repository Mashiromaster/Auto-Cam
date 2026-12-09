const SVG = 'http://www.w3.org/2000/svg'
const labels = { translate_left: '机位向左移动', translate_right: '机位向右移动', raise: '抬高机位', lower: '降低机位', move_closer: '向主体靠近', move_back: '远离主体', pan_left: '镜头向左转', pan_right: '镜头向右转', tilt_up: '镜头向上转', tilt_down: '镜头向下转', roll_cw: '相机顺时针旋转', roll_ccw: '相机逆时针旋转', hold: '保持当前机位' }
const strengths = { small: '小幅', medium: '适度', large: '较大幅度' }

export function fitImageRect(cw, ch, iw, ih) {
  if (![cw, ch, iw, ih].every(n => Number.isFinite(n) && n > 0)) return null
  const scale = Math.min(cw / iw, ch / ih), width = iw * scale, height = ih * scale
  return { left: (cw - width) / 2, top: (ch - height) / 2, width, height }
}

export function movementGeometry(type, w, h) {
  if (!labels[type]) return null
  const result = { label: labels[type], lines: [], arc: null }
  const positions = {
    translate_left: [.65, .5, .35, .5], translate_right: [.35, .5, .65, .5],
    pan_left: [.65, .5, .35, .5], pan_right: [.35, .5, .65, .5],
    raise: [.5, .65, .5, .35], lower: [.5, .35, .5, .65],
    tilt_up: [.5, .65, .5, .35], tilt_down: [.5, .35, .5, .65],
  }
  if (positions[type]) result.lines = [positions[type].map((v, i) => v * (i % 2 ? h : w))]
  if (type === 'move_closer' || type === 'move_back') {
    result.lines = [[-1, -1], [1, -1], [-1, 1], [1, 1]].map(([x, y]) => {
      const line = [(.5 + x * .07) * w, (.5 + y * .07) * h, (.5 + x * .23) * w, (.5 + y * .23) * h]
      return type === 'move_back' ? [line[2], line[3], line[0], line[1]] : line
    })
  }
  if (type === 'roll_cw' || type === 'roll_ccw') {
    const r = Math.min(w, h) * .2, cx = w / 2, cy = h / 2
    result.arc = `M ${cx - r} ${cy} A ${r} ${r} 0 1 ${type === 'roll_cw' ? 1 : 0} ${cx + r} ${cy}`
  }
  return result
}

export function overlayIsFresh(result, referenceId, now = Date.now() / 1000) {
  return !!result?.advice && result.reference_id === referenceId && result.advice.confidence >= .5 &&
    now >= result.completed_at && now - result.completed_at <= 30 && now - result.frame_captured_at <= 90
}

function svgElement(tag, attrs) {
  const node = document.createElementNS(SVG, tag)
  for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, value)
  return node
}

export class ShotGuide {
  constructor({ api, post, context, referencesChanged }) {
    this.api = api; this.post = post; this.context = context; this.referencesChanged = referencesChanged
    this.$ = id => document.getElementById(id)
    this.data = { config: { enabled: false, auto: false, arrows: true, framing: true, reference_id: null, intent: '', interval_s: 1 }, analysis: {}, busy: false }
    this.references = []; this.revision = 0; this.pending = Promise.resolve(); this.polling = false
    this.lastPoll = 0; this.lastFrame = 0; this.activeAction = 0; this.resultKey = ''; this.overlayKey = ''; this.error = ''; this.changing = 0
    for (const key of ['enabled', 'auto', 'arrows', 'framing']) this.$(`guide-${key}`).onchange = event => this.change({ [key]: event.target.checked })
    this.$('guide-reference-select').onchange = event => this.change({ reference_id: event.target.value || null })
    this.$('guide-interval').onchange = event => this.change({ interval_s: Number(event.target.value) })
    this.$('guide-intent').oninput = () => { this.overlayKey = ''; this.drawOverlay() }
    this.$('guide-intent').onchange = () => this.change({ intent: this.$('guide-intent').value })
    this.$('guide-upload').onchange = event => this.upload(event.target)
    this.$('guide-upload-label').onclick = () => this.$('guide-upload').click()
    this.$('guide-analyze').onclick = () => this.analyze()
    this.$('guide-stop').onclick = async () => {
      const revision = ++this.revision; this.stopping = true; this.data.config.auto = false; this.data.analysis = {}; this.drawOverlay()
      try { await this.pending; const data = await this.post('/guidance/stop'); if (revision === this.revision) this.consume(data) } catch (e) { this.error = e.message; this.render() }
      finally { this.stopping = false }
    }
    this.resizeObserver = new ResizeObserver(() => { this.overlayKey = ''; this.drawOverlay() })
    this.resizeObserver.observe(this.$('viewfinder'))
  }

  async init() {
    await this.poll()
    this.timer = setInterval(() => this.tick(), 1000)
  }

  consume(data) {
    this.error = ''
    this.data = data; this.retryUntil = Date.now() + (data.retry_after_s || 0) * 1000
    this.render()
  }

  setReferences(references) { this.references = references; this.renderReferences() }

  renderReferences() {
    const select = this.$('guide-reference-select')
    const key = JSON.stringify(this.references.map(ref => [ref.id, ref.metadata.original_name]))
    if (key !== this.referenceOptionsKey) {
      select.replaceChildren(new Option('选择已有参考图…', ''))
      for (const ref of this.references) select.add(new Option(ref.metadata.original_name || '参考图片', ref.id))
      this.referenceOptionsKey = key
    }
    if (document.activeElement !== select) select.value = this.data.config.reference_id || ''
    const ref = this.references.find(r => r.id === this.data.config.reference_id)
    this.$('guide-example-image').classList.toggle('hidden', !ref)
    this.$('guide-example-empty').classList.toggle('hidden', !!ref)
    if (ref && this.$('guide-example-image').getAttribute('src') !== ref.thumb_url) this.$('guide-example-image').src = ref.thumb_url
  }

  change(changes) {
    const revision = ++this.revision
    this.changing++
    this.error = ''; this.data.config = { ...this.data.config, ...changes }
    if ('reference_id' in changes || 'intent' in changes || changes.enabled === false) this.data.analysis = {}
    this.render()
    this.pending = this.pending.catch(() => {}).then(async () => {
      try {
        const data = await this.api('/guidance', { method: 'PATCH', body: JSON.stringify(changes) })
        if (revision === this.revision) this.consume(data)
      } catch (error) { if (revision === this.revision) { this.error = error.message; this.render() } }
      finally { this.changing-- }
    })
    return this.pending
  }

  async upload(input) {
    const file = input.files[0]; if (!file) return
    this.$('guide-upload-label').classList.add('uploading'); this.error = ''
    try {
      const form = new FormData(); form.append('file', file)
      const { photo } = await this.api('/references', { method: 'POST', body: form })
      await this.change({ reference_id: photo.id, enabled: true })
      await this.referencesChanged()
    } catch (error) { this.error = error.message; this.render() }
    finally { input.value = ''; this.$('guide-upload-label').classList.remove('uploading') }
  }

  async poll() {
    if (this.polling || this.changing || this.stopping || this.starting) return
    this.polling = true; const revision = this.revision
    try {
      const data = await this.api('/guidance')
      if (revision === this.revision) this.consume(data)
    } catch (error) { this.error = error.message; this.render() }
    finally { this.polling = false; this.lastPoll = Date.now() }
  }

  visibleLive() {
    const c = this.context()
    return c.connected && c.live && c.view === 'shoot' && !document.hidden && !c.photoOpen && Date.now() - this.lastFrame < 1800
  }

  contextChanged() { this.overlayKey = ''; this.drawOverlay(); this.renderControls() }
  frameUpdated() { this.lastFrame = Date.now(); this.drawOverlay() }

  async analyze() {
    if (this.starting) return
    this.starting = true; this.error = ''; this.renderControls()
    try {
      if (this.$('guide-intent').value !== this.data.config.intent) await this.change({ intent: this.$('guide-intent').value })
      await this.pending
      const revision = ++this.revision
      const data = await this.post('/guidance/analyze')
      if (revision === this.revision) { this.activeAction = 0; this.consume(data) }
    } catch (error) { this.error = error.message; this.render() }
    finally { this.starting = false; this.renderControls() }
  }

  async tick() {
    if (!document.hidden && (this.data.busy || (this.data.config.enabled && Date.now() - this.lastPoll > 5000))) await this.poll()
    const { config, analysis } = this.data
    this.renderControls(); this.updateAge(); this.drawOverlay()
    const due = (analysis.completed_at || 0) * 1000 + config.interval_s * 1000
    if (config.enabled && config.auto && config.reference_id && !this.data.busy && !this.starting &&
        !this.error && this.data.vision_supported && this.visibleLive() && !this.context().chatBusy &&
        Date.now() >= due && Date.now() >= (this.retryUntil || 0)) this.analyze()
  }

  renderControls() {
    const { config, busy, vision_supported: vision } = this.data
    const cooldown = Math.max(0, Math.ceil(((this.retryUntil || 0) - Date.now()) / 1000))
    for (const key of ['enabled', 'auto', 'arrows', 'framing']) {
      this.$(`guide-${key}`).checked = !!config[key]
      this.$(`guide-${key}`).disabled = key !== 'enabled' && !config.enabled
    }
    this.$('guide-interval').value = config.interval_s
    this.$('guide-interval').disabled = !config.enabled || !config.auto
    this.$('guide-intent').disabled = !config.enabled
    this.$('guide-analyze').disabled = !config.enabled || !config.reference_id || !this.context().connected || !vision || busy || this.starting || Date.now() < (this.retryUntil || 0)
    this.$('guide-analyze').textContent = busy || this.starting ? '正在分析…' : config.enabled && cooldown ? `${cooldown} 秒后可再分析` : '分析当前画面'
    this.$('guide-stop').classList.toggle('hidden', !busy && !config.auto)
    const status = this.$('guide-status')
    const message = this.error || (this.data.analysis.status === 'failed' ? this.data.analysis.error : '')
    status.classList.toggle('is-error', !!message)
    status.textContent = message || (!config.enabled ? '开启后可对照示例，获取机位与构图建议。' :
      !config.reference_id ? '添加一张示例图，或从参考图库选择。' : !vision ? '请在助手设置中选择支持图片的图文模型。' :
        busy ? '正在比较示例图和当前画面，实时预览继续运行…' : config.auto && !this.visibleLive() ? '自动分析已暂停，回到拍摄页并开启预览后继续。' :
          config.auto ? `自动分析已开启 · 结果完成后 ${config.interval_s} 秒获取新画面` : '示例已就绪，点击「分析当前画面」。')
  }

  render() {
    this.renderControls(); this.renderReferences()
    if (document.activeElement !== this.$('guide-intent')) this.$('guide-intent').value = this.data.config.intent || ''
    const result = this.data.analysis, advice = result.advice
    this.$('guide-result').classList.toggle('hidden', !this.data.config.enabled || !advice)
    const key = result.request_id + ':' + result.status
    if (advice && key !== this.resultKey) {
      this.resultKey = key; this.activeAction = 0
      this.$('guide-summary').textContent = advice.summary
      this.$('guide-live-observation').textContent = advice.live_observation
      this.$('guide-reference-observation').textContent = advice.reference_observation
      this.$('guide-actions').replaceChildren(...advice.actions.map((action, i) => {
        const button = document.createElement('button'); button.type = 'button'; button.className = 'guide-action'
        const title = document.createElement('strong'); title.textContent = `${i + 1}. ${labels[action.type]} · ${strengths[action.strength]}`
        const reason = document.createElement('span'); reason.textContent = action.reason
        button.append(title, reason); button.onclick = () => { this.activeAction = i; this.overlayKey = ''; this.drawOverlay(); this.markAction() }
        return button
      }))
      this.$('guide-tips').replaceChildren(...[['参数建议', advice.exposure_tips], ['光线与角度', advice.light_tips]].filter(([, tips]) => tips.length).map(([title, tips]) => {
        const p = document.createElement('p'), strong = document.createElement('strong'); strong.textContent = title + '：'
        p.append(strong, document.createTextNode(tips.join('；'))); return p
      }))
    }
    this.markAction(); this.updateAge(); this.overlayKey = ''; this.drawOverlay()
  }

  markAction() { [...this.$('guide-actions').children].forEach((node, i) => { node.classList.toggle('active', i === this.activeAction); node.setAttribute('aria-pressed', String(i === this.activeAction)) }) }

  updateAge() {
    const result = this.data.analysis; if (!result.advice) return
    const age = Math.max(0, Math.round(Date.now() / 1000 - result.frame_captured_at))
    const time = new Date(result.frame_captured_at * 1000).toLocaleTimeString('zh-CN', { hour12: false })
    this.$('guide-age').textContent = `基于 ${time} 的画面 · ${age} 秒前`
    this.$('guide-overlay-note').textContent = result.advice.confidence < .5 ? '模型把握较低，暂不显示方向箭头或构图框。' :
      !overlayIsFresh(result, this.data.config.reference_id) ? '这份建议已过期，箭头已隐藏。请重新分析当前画面。' : '箭头表示持相机者的移动或镜头转动方向；构图框为模型估计。'
  }

  drawOverlay() {
    const host = this.$('guide-overlay'), image = this.$('preview'), finder = this.$('viewfinder')
    const { config, analysis } = this.data
    const visible = config.enabled && (config.arrows || config.framing) && this.visibleLive() &&
      this.$('guide-intent').value === config.intent && overlayIsFresh(analysis, config.reference_id)
    const key = [visible, analysis.request_id, this.activeAction, config.arrows, config.framing, image.naturalWidth, image.naturalHeight, finder.clientWidth, finder.clientHeight].join(':')
    if (key === this.overlayKey) return
    this.overlayKey = key; host.classList.toggle('hidden', !visible)
    if (!visible) return
    const rect = fitImageRect(finder.clientWidth, finder.clientHeight, image.naturalWidth, image.naturalHeight)
    if (!rect) { host.classList.add('hidden'); return }
    for (const [name, value] of Object.entries(rect)) host.style[name] = `${value}px`
    const svg = this.$('guide-svg'), group = this.$('guide-drawing'), w = image.naturalWidth, h = image.naturalHeight
    svg.setAttribute('viewBox', `0 0 ${w} ${h}`); group.replaceChildren()
    if (config.framing) {
      for (const [key, label, css] of [['subject_box', '主体（估计）', 'guide-subject-box'], ['target_box', '建议位置', 'guide-target-box']]) {
        const box = analysis.advice[key]; if (!box) continue
        group.append(svgElement('rect', { x: box.x * w, y: box.y * h, width: box.width * w, height: box.height * h, class: css, 'vector-effect': 'non-scaling-stroke' }))
        const text = svgElement('text', { x: box.x * w + 6, y: Math.max(20, box.y * h - 8), class: css, 'font-size': w / rect.width * 12 })
        text.textContent = label; group.append(text)
      }
    }
    const action = analysis.advice.actions[this.activeAction], geometry = action ? movementGeometry(action.type, w, h) : null
    if (config.arrows && geometry) {
      for (const [x1, y1, x2, y2] of geometry.lines) group.append(svgElement('line', { x1, y1, x2, y2, class: 'guide-movement-arrow', 'marker-end': 'url(#guide-arrowhead)', 'vector-effect': 'non-scaling-stroke' }))
      if (geometry.arc) group.append(svgElement('path', { d: geometry.arc, class: 'guide-movement-arrow', 'marker-end': 'url(#guide-arrowhead)', 'vector-effect': 'non-scaling-stroke' }))
    }
    this.$('guide-arrow-caption').classList.toggle('hidden', !config.arrows || !geometry)
    this.$('guide-arrow-caption').textContent = geometry ? `${geometry.label} · ${strengths[action.strength]}` : ''
  }
}
