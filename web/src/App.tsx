// Placeholder console. P1 lane D replaces this with the operator console (SCOPE section 13).
import { Button } from '@/components/ui/button'

export default function App() {
  return (
    <main className="mx-auto max-w-3xl p-8">
      <h1 className="text-2xl font-semibold">k8s-incident-agent</h1>
      <p className="text-muted-foreground mt-2">Operator console scaffold. Built in P1 lane D.</p>
      <Button className="mt-4" variant="outline" disabled>
        No runs yet
      </Button>
    </main>
  )
}
