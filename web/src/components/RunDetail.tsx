// Run detail page (#/runs/<id>): left panel, step timeline, meter and controls, report card.
// The stream is folded client-side (lib/fold.ts), so the page works from events alone.

import { ApprovalCard } from '@/components/ApprovalCard'
import { Controls, ModeSelector } from '@/components/Controls'
import { LeftPanel } from '@/components/LeftPanel'
import { ConnectionIndicator, Meter, Providers } from '@/components/Meter'
import { ReportCard } from '@/components/ReportCard'
import { Timeline } from '@/components/Timeline'
import { MOCK } from '@/lib/api'
import { useRunClock, useRunStream } from '@/lib/hooks'

export function RunDetail({ runId, operator }: { runId: string; operator: string }) {
  const view = useRunStream(runId)
  const now = useRunClock(view)
  const s = view.state

  if (!s) {
    return (
      <div className="text-muted-foreground p-6 text-sm">
        {view.error ?? `connecting to ${runId}… (${view.conn.state})`}
      </div>
    )
  }
  return (
    <div className="grid grid-cols-[300px_minmax(0,1fr)_320px] items-start gap-3 p-3">
      <aside className="sticky top-3 max-h-[calc(100vh-1.5rem)] overflow-y-auto">
        <LeftPanel s={s} modeSelector={<ModeSelector s={s} operator={operator} />} />
      </aside>
      <main className="flex min-w-0 flex-col gap-3">
        {view.error && (
          <div className="rounded border border-red-300 bg-red-50 p-2 text-sm text-red-900">
            fold error: {view.error}
          </div>
        )}
        <Timeline
          s={s}
          events={view.events}
          renderApproval={(request, decided) => (
            <ApprovalCard s={s} request={request} decided={decided} operator={operator} now={now} />
          )}
        />
        <ReportCard s={s} operator={operator} />
      </main>
      <aside className="sticky top-3 flex max-h-[calc(100vh-1.5rem)] flex-col gap-3 overflow-y-auto">
        <ConnectionIndicator conn={{ ...view.conn, lastSeq: s.seq }} onDrop={view.drop} mock={MOCK} />
        <Meter s={s} now={now} />
        <Controls s={s} operator={operator} />
        <Providers s={s} />
      </aside>
    </div>
  )
}
