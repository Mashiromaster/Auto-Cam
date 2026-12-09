import { spawn } from 'node:child_process'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
const data = resolve(process.env.SONY_AGENT_DATA || 'data')
const token = await readFile(resolve(data, '.token'), 'utf8')
const child = spawn(process.execPath, ['dsh/worker.mjs'], {
  env: { ...process.env, SONY_AGENT_TOKEN: token.trim(), SONY_AGENT_ENDPOINT: process.env.SONY_AGENT_ENDPOINT || 'http://127.0.0.1:8765' },
  stdio: ['pipe', 'pipe', 'inherit'],
})
const timer = setTimeout(() => { child.kill(); process.exitCode = 1 }, 40_000)
let succeeded = false
child.stdout.on('data', async bytes => {
  process.stdout.write(bytes)
  if (bytes.toString().includes('"ok":true')) succeeded = true
  if (bytes.toString().includes('"type":"done"')) child.kill('SIGTERM')
})
child.stdin.write(JSON.stringify({ id: 'smoke', action: 'smoke' }) + '\n')
child.on('exit', code => { clearTimeout(timer); if (code || !succeeded) process.exitCode = code || 1 })
