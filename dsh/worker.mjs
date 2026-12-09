import { DeepSeekHarness } from '@deepseek-ai/dsh-sdk-client'
import { createInterface } from 'node:readline'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { homedir } from 'node:os'
import { resultState, toolResults } from './events.mjs'

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const emit = (value) => process.stdout.write(`${JSON.stringify(value)}\n`)
const model = process.env.SONY_AGENT_MODEL || 'deepseek-flash'
const isGuide = process.env.SONY_AGENT_ROLE === 'guide'
const dataRoot = resolve(process.env.SONY_AGENT_DATA || resolve(root, 'data'))
const credentialsPath = process.env.SONY_AGENT_CREDENTIALS || resolve(process.env.DSH_HOME || resolve(homedir(), '.dsh'), '.credentials.yaml')
const harness = new DeepSeekHarness({
  profile: 'sdk-minimal', patches: [resolve(root, 'dsh/sony.cordis.patch.yml'),
    ...(isGuide ? [resolve(root, 'dsh/guide.cordis.patch.yml')] : [])],
  cwd: root, processCwd: root, model, dshHome: resolve(dataRoot, isGuide ? 'dsh-guide' : 'dsh'),
  provider: process.env.SONY_AGENT_PROVIDER || (process.env.DEEPSEEK_API_KEY ? 'deepseek-official' : 'deepseek-account'),
  reasoningEffort: 'low',
  maxTokens: isGuide ? 8192 : 4096, initializeTimeoutMs: 30_000,
  env: { ...process.env, SONY_AGENT_PLUGIN: resolve(root, 'dsh/sony-plugin.mjs'),
    SONY_AGENT_CREDENTIALS: credentialsPath, DSH_TELEMETRY_DISABLED: '1' },
})
let busy = false
let sessionId
let closing = false

async function close() {
  if (closing) return
  closing = true
  await harness.close().catch(() => {})
  process.exit(0)
}
process.on('SIGTERM', close)
process.on('SIGINT', close)
const input = createInterface({ input: process.stdin })
input.on('close', close)
input.on('line', async line => {
  let request
  try { request = JSON.parse(line) } catch { return }
  const id = request.id
  if (busy) { emit({ id, type: 'done', ok: false, error: 'DSH 正在处理上一条消息。' }); return }
  busy = true
  try {
    if (request.action === 'smoke') {
      await harness.start()
      emit({ id, type: 'done', ok: true, runtime: 'DeepSeek Harness', model })
      return
    }
    const content = [{ type: 'text', text: request.prompt },
      ...(request.images || []).map(data => ({ type: 'image', data, mimeType: 'image/jpeg' }))]
    const result = await harness.run(content, { sessionId: request.fresh ? undefined : sessionId, onNotification(notification) {
      if (notification.method !== 'session.event') return
      const event = notification.params.event
      if (!event) return
      if (event.type === 'tool/call') {
        emit({ id, type: 'event', event: 'tool', name: event.data?.name || event.data?.toolName || '相机工具' })
      } else if (event.type === 'tool/result') {
        for (const result of toolResults(event)) emit({ id, type: 'event', event: 'tool_result', ...result })
      } else if (event.type === 'turn/end') {
        emit({ id, type: 'event', event: 'turn', reason: event.data?.reason?.kind })
      }
    } })
    sessionId = result.sessionId
    const state = resultState(result.events)
    const tools = result.events.filter(e => e.type === 'tool/call')
      .map(e => e.data?.name || e.data?.toolName || '')
    emit({ id, type: 'done', ...state, sessionId, model, response: result.finalResponse,
      tools, ...(state.ok ? {} : { error: state.error || `本轮结束状态：${state.reason}` }) })
  } catch (error) {
    if (process.env.SONY_AGENT_DEBUG === '1') console.error(error.stack)
    const safe = String(error.message || error).replace(/sk-[\w-]+/g, '[redacted]')
    emit({ id, type: 'done', ok: false, error: safe.slice(0, 1800), model })
  } finally { busy = false }
})
