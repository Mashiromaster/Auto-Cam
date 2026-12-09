import { spawn } from 'node:child_process'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
const token = (await readFile(resolve(process.env.SONY_AGENT_DATA || 'data', '.token'), 'utf8')).trim()
const child = spawn(resolve('node_modules/.bin/dsh'), ['web', '--patch', resolve('dsh/web.cordis.patch.yml')], {
  stdio: 'inherit', env: { ...process.env, SONY_AGENT_TOKEN: token,
    SONY_AGENT_PLUGIN: resolve('dsh/sony-plugin.mjs'), SONY_AGENT_ENDPOINT: process.env.SONY_AGENT_ENDPOINT || 'http://127.0.0.1:8765' },
})
for (const signal of ['SIGINT', 'SIGTERM']) process.on(signal, () => child.kill(signal))
child.on('exit', code => { process.exitCode = code || 0 })
