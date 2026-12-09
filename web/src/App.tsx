// Placeholder console. The timeline, panels and routing land in the next lane D commits.
import { MOCK } from '@/lib/api'

export default function App({ foldCheck }: { foldCheck: string[] | null }) {
  return (
    <main className="mx-auto max-w-3xl p-8">
      <h1 className="text-2xl font-semibold">k8s-incident-agent</h1>
      <p className="text-muted-foreground mt-2">
        Event types, client fold and SSE stream are in place{MOCK ? ' (mock mode)' : ''}.
      </p>
      {foldCheck && (
        <p className="mt-2 text-sm">
          fold self-check: {foldCheck.length === 0 ? 'ok' : foldCheck.join('; ')}
        </p>
      )}
    </main>
  )
}
