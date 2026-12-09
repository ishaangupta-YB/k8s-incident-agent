import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'
import { installBackend } from './lib/api.ts'
import { installStreamFactory } from './lib/stream.ts'

async function boot(): Promise<void> {
  let foldCheck: string[] | null = null
  if (import.meta.env.VITE_MOCK === '1') {
    // VITE_MOCK=1: local backend replaying tests/fixtures/events, plus the fold self-check.
    const mock = await import('./lib/mock.ts')
    installBackend(mock.mockBackend)
    installStreamFactory(mock.mockStreamFactory)
    foldCheck = mock.runSelfCheck()
  }
  createRoot(document.getElementById('root')!).render(
    <StrictMode>
      <App foldCheck={foldCheck} />
    </StrictMode>,
  )
}

void boot()
