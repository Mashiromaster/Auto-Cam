import { test } from 'node:test'
import assert from 'node:assert/strict'
import { resultState, toolResults } from '../dsh/events.mjs'

test('model errors, missing endings, and token limits never become successful turns', () => {
  for (const kind of ['error', 'blocked', 'max-tokens', 'aborted']) {
    assert.equal(resultState([{ type: 'turn/end', data: { reason: { kind } } }]).ok, false)
  }
  assert.match(resultState([{ type: 'turn/end', data: { reason: { kind: 'max-tokens' } } }]).error,
    /模型输出达到 token 上限/)
  assert.equal(resultState([]).ok, false)
  assert.equal(resultState([{ type: 'turn/end', data: { reason: { kind: 'completed' } } }]).ok, true)
})

test('preserves error identity from the installed SDK tool message format', () => {
  assert.deepEqual(toolResults({ data: { message: { role: 'tool', toolCallId: 'call-1', isError: true,
    content: [{ type: 'text', text: 'camera disconnected' }] } } }), [{ toolCallId: 'call-1', isError: true }])
  assert.deepEqual(toolResults({ data: { message: { content: [{ type: 'tool-result', toolCallId: 'legacy', isError: true }] } } }),
    [{ toolCallId: 'legacy', isError: true }])
  assert.deepEqual(toolResults({ data: {} }), [])
})
