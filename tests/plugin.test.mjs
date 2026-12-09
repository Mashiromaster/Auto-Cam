import { test } from 'node:test'
import assert from 'node:assert/strict'
import { apply, inject } from '../dsh/sony-plugin.mjs'

test('registers native photography tools and renders durable image attachments', async () => {
  const oldFetch = globalThis.fetch
  const oldToken = process.env.SONY_AGENT_TOKEN
  process.env.SONY_AGENT_TOKEN = 'test-only'
  const tools = new Map()
  const attachment = { id: 'image1', mimeType: 'image/jpeg' }
  const ctx = {
    tools: { register: tool => tools.set(tool.name, tool) },
    systemPrompt: { section: section => assert.match(section.text, /最多三次曝光/) },
    attachments: { saveImage: async input => {
      assert.ok(Buffer.isBuffer(input.data)); return attachment
    } },
  }
  try {
    assert.ok(inject.includes('attachments'))
    await apply(ctx)
    assert.equal(tools.size, 13)
    assert.ok(tools.has('sony_capture'))
    globalThis.fetch = async () => new Response(JSON.stringify({ image: { data: 'eA==', mimeType: 'image/jpeg' }, analysis: {} }))
    const tool = tools.get('sony_preview')
    const value = await tool.execute({}, { signal: new AbortController().signal })
    assert.equal(value.status, 'success')
    assert.ok(!value.data.image)
    assert.deepEqual(tool.output.render({}, value)[1], { type: 'image', attachment })
    globalThis.fetch = async () => new Response(JSON.stringify({ error: 'disconnected', uncertain: true }), { status: 503 })
    await assert.rejects(tools.get('sony_capture').execute({}, { signal: new AbortController().signal }),
      error => JSON.parse(error.message).data.uncertain === true)
  } finally {
    globalThis.fetch = oldFetch
    if (oldToken === undefined) delete process.env.SONY_AGENT_TOKEN
    else process.env.SONY_AGENT_TOKEN = oldToken
  }
})
