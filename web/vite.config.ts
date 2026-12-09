import fs from 'node:fs'
import path from 'node:path'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig, type Plugin } from 'vite'

// The read-only event fixtures (../tests/fixtures/events/*.jsonl) as a virtual module, so the
// mock backend (VITE_MOCK=1) can replay them without copying files into web/.
function eventFixtures(): Plugin {
  const dir = path.resolve(__dirname, '../tests/fixtures/events')
  const id = 'virtual:fixtures'
  const resolved = '\0' + id
  return {
    name: 'event-fixtures',
    resolveId: (source) => (source === id ? resolved : undefined),
    load(loadId) {
      if (loadId !== resolved) return undefined
      const out: Record<string, string> = {}
      for (const file of fs.readdirSync(dir).filter((f) => f.endsWith('.jsonl')).sort()) {
        const full = path.join(dir, file)
        this.addWatchFile(full)
        out[file.replace(/\.jsonl$/, '')] = fs.readFileSync(full, 'utf8')
      }
      return `export default ${JSON.stringify(out)}`
    },
  }
}

// The API runs on :8000 in `make dev`; in `make sim` FastAPI serves web/dist itself.
export default defineConfig({
  plugins: [react(), tailwindcss(), eventFixtures()],
  resolve: {
    alias: { '@': path.resolve(__dirname, './src') },
  },
  server: {
    proxy: { '/api': 'http://127.0.0.1:8000', '/healthz': 'http://127.0.0.1:8000' },
  },
})
