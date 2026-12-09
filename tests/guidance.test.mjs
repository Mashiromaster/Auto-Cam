import test from 'node:test'
import assert from 'node:assert/strict'
import { fitImageRect, movementGeometry, overlayIsFresh, ShotGuide } from '../sony_agent/static/guidance.js'

test('overlay fits image content and excludes letterboxing', () => {
  assert.deepEqual(fitImageRect(600, 400, 1920, 1080), { left: 0, top: 31.25, width: 600, height: 337.5 })
  const portrait = fitImageRect(600, 400, 400, 600)
  assert.equal(portrait.top, 0)
  assert.ok(Math.abs(portrait.left - 166.6667) < .001)
  assert.equal(fitImageRect(0, 0, 0, 0), null)
})

test('arrows describe camera direction and distinguish translation from pan', () => {
  const move = movementGeometry('translate_right', 1000, 600)
  assert.deepEqual(move.lines, [[350, 300, 650, 300]])
  assert.equal(move.label, '机位向右移动')
  assert.equal(movementGeometry('pan_right', 1000, 600).label, '镜头向右转')
  assert.equal(movementGeometry('hold', 1000, 600).lines.length, 0)
  assert.equal(movementGeometry('unsupported', 1000, 600), null)
})

test('old, mismatched, and uncertain advice cannot leave active arrows', () => {
  const result = { reference_id: 'r1', completed_at: 100, frame_captured_at: 95, advice: { confidence: .8 } }
  assert.equal(overlayIsFresh(result, 'r1', 110), true)
  assert.equal(overlayIsFresh(result, 'r2', 110), false)
  assert.equal(overlayIsFresh(result, 'r1', 131), false)
  assert.equal(overlayIsFresh({ ...result, advice: { confidence: .2 } }, 'r1', 110), false)
})

test('automatic refresh waits after the newly completed response instead of immediately queuing another', async () => {
  const oldDocument = globalThis.document
  globalThis.document = { hidden: false }
  let calls = 0
  const guide = {
    data: { config: { enabled: true, auto: true, interval_s: 20, reference_id: 'r1' }, analysis: {}, busy: true },
    lastPoll: 0, retryUntil: 0,
    async poll() { this.data = { ...this.data, busy: false, vision_supported: true, analysis: { completed_at: Date.now() / 1000 } } },
    renderControls() {}, updateAge() {}, drawOverlay() {}, visibleLive: () => true, context: () => ({}),
    analyze() { calls++ },
  }
  try {
    await ShotGuide.prototype.tick.call(guide)
    assert.equal(calls, 0)
    guide.data.analysis.completed_at -= 21
    guide.lastPoll = Date.now()
    await ShotGuide.prototype.tick.call(guide)
    assert.equal(calls, 1)
  } finally { globalThis.document = oldDocument }
})

test('polling cannot overwrite an optimistic off switch while the server is cancelling', async () => {
  let calls = 0
  const guide = { changing: 1, polling: false, revision: 1, async api() { calls++; return {} }, consume() {}, render() {} }
  await ShotGuide.prototype.poll.call(guide)
  assert.equal(calls, 0)
})

test('a successful guidance refresh clears a stale request error', () => {
  const guide = { error: 'Load failed', render() {} }
  ShotGuide.prototype.consume.call(guide, { config: {}, analysis: {}, retry_after_s: 0 })
  assert.equal(guide.error, '')
})
