// Private stdio adapter. Never fall back to headless execution or raw list/status.
import { homedir } from 'node:os'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
import fs from 'node:fs'
const { hostCall } = await import(pathToFileURL(join(homedir(),'.dsh-baton','app','src','core.mjs')))
const { op, params } = JSON.parse(fs.readFileSync(0, 'utf8'))
try {
  if (!['probe','send','lookup','wait','cancel','busy','answer'].includes(op)) throw Error()
  const result = await hostCall('cop_' + op, params, {timeoutMs: op === 'probe' ? 3500 : 45000})
  console.log(JSON.stringify(result))
} catch (e) {
  console.log(JSON.stringify({ fault: e.hostDown ? 'offline' :
    /Unknown method/.test(e.message) ? 'missing_extension' :
    /COP_STALE_QUESTION/.test(e.message) ? 'stale_question' : 'uncertain' }))
}
