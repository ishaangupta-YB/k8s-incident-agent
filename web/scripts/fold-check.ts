// Headless fold self-check: `npm run fold-check` (node --experimental-strip-types).
// Folds the read-only fixtures in ../tests/fixtures/events and checks the expectations in
// src/lib/fold-check.ts. `--dump <name>` prints the folded RunState JSON instead, so it can be
// compared with the server fold: fold(all events).model_dump(mode="json").
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { parseJsonl } from '../src/lib/events.ts'
import { checkBadDeploy, checkInjection } from '../src/lib/fold-check.ts'
import { foldAll } from '../src/lib/fold.ts'

const dir = join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'tests', 'fixtures', 'events')
const load = (name: string) => parseJsonl(readFileSync(join(dir, `${name}.jsonl`), 'utf8'))

const dumpAt = process.argv.indexOf('--dump')
if (dumpAt >= 0) {
  const name = process.argv[dumpAt + 1] ?? 'bad_deploy_run'
  process.stdout.write(JSON.stringify(foldAll(load(name)), null, 2) + '\n')
} else {
  const checks: [string, (name: string) => string[]][] = [
    ['bad_deploy_run', (n) => checkBadDeploy(load(n))],
    ['injection_run', (n) => checkInjection(load(n))],
  ]
  let failed = 0
  for (const [name, check] of checks) {
    const failures = check(name)
    failed += failures.length
    console.log(`${failures.length === 0 ? 'ok  ' : 'FAIL'} ${name}`)
    for (const f of failures) console.log(`     - ${f}`)
  }
  process.exit(failed === 0 ? 0 : 1)
}
