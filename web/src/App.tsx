// Operator console shell: header with operator name, hash routing between the runs list and
// a run's detail page. No router dependency.

import { FaultInjector } from '@/components/Controls'
import { RunDetail } from '@/components/RunDetail'
import { RunsList } from '@/components/RunsList'
import { Input } from '@/components/ui/input'
import { Pill } from '@/components/bits'
import { MOCK } from '@/lib/api'
import { useHashRoute, useOperator } from '@/lib/hooks'

export default function App({ foldCheck }: { foldCheck: string[] | null }) {
  const route = useHashRoute()
  const [operator, setOperator] = useOperator()
  return (
    <div className="bg-muted/30 min-h-screen">
      <header className="bg-background flex items-center gap-3 border-b px-4 py-2">
        <a href="#/" className="font-semibold">
          k8s-incident-agent
        </a>
        <a href="#/" className="text-muted-foreground text-sm hover:underline">
          runs
        </a>
        {MOCK && <Pill tone="warn">mock: replaying fixtures</Pill>}
        {foldCheck && (
          <Pill tone={foldCheck.length === 0 ? 'good' : 'bad'} title={foldCheck.join('\n')}>
            fold self-check {foldCheck.length === 0 ? 'ok' : `${foldCheck.length} failures`}
          </Pill>
        )}
        <label className="ml-auto flex items-center gap-2 text-sm">
          <span className="text-muted-foreground">operator</span>
          <Input
            className="h-7 w-32"
            value={operator}
            onChange={(e) => setOperator(e.target.value)}
            aria-label="operator name"
          />
        </label>
      </header>
      {route.page === 'runs' ? (
        <RunsList
          toolbar={
            <div className="flex items-center gap-2">
              <span className="text-muted-foreground text-xs">demo (sim only)</span>
              <div className="w-72">
                <FaultInjector operator={operator.trim() || 'operator'} />
              </div>
            </div>
          }
        />
      ) : (
        <RunDetail key={route.runId} runId={route.runId} operator={operator.trim() || 'operator'} />
      )}
    </div>
  )
}
