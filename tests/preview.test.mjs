import test from 'node:test'
import assert from 'node:assert/strict'
import { MultipartJPEG } from '../sony_agent/static/preview.js'

const encoder = new TextEncoder()
function packet(sequence, data) {
  const header = encoder.encode(`--sonyframe\r\nContent-Type: image/jpeg\r\nContent-Length: ${data.length}\r\nX-Sequence: ${sequence}\r\nX-Captured-At: 1000\r\n\r\n`)
  return new Uint8Array([...header, ...data, 13, 10])
}

test('stream parsing survives split headers, binary markers, and multiple frames', () => {
  const parser = new MultipartJPEG()
  const jpeg = new Uint8Array([255, 216, 13, 10, 255, 217])
  const bytes = new Uint8Array([...packet(1, jpeg), ...packet(2, jpeg)])
  const frames = []
  for (let i = 0; i < bytes.length; i += 7) frames.push(...parser.push(bytes.slice(i, i + 7)))
  assert.deepEqual(frames.map(f => f.sequence), [1, 2])
  assert.deepEqual(frames[1].data, jpeg)
  assert.equal(frames[1].capturedAt, 1000)
})

test('malformed streams fail instead of growing an unbounded buffer', () => {
  const parser = new MultipartJPEG()
  assert.throws(() => parser.push(encoder.encode('--sonyframe\r\nContent-Length: -4\r\n\r\n')), /length/i)
  assert.throws(() => new MultipartJPEG().push(new Uint8Array(9 * 1024 * 1024)), /large|buffer/i)
})
