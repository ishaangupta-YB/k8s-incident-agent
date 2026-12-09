// A tool result (`tool.completed.content`) with evidence highlights from `evidence.extracted`
// offsets and an injection badge from `injection.flagged.source_seq`. Content is untrusted:
// rendered as text only, never as HTML.

import { useState } from 'react'
import type { ReactNode } from 'react'
import { AlertTriangle } from 'lucide-react'
import { Pill } from '@/components/bits'
import { Button } from '@/components/ui/button'
import { api, errorText } from '@/lib/api'
import type { EventByType } from '@/lib/events'
import { pct } from '@/lib/format'
import type { EvidenceSpan, InjectionFlag } from '@/lib/state'

interface Mark {
  start: number
  end: number
  id?: string
  kind: 'evidence' | 'injection'
  title: string
}

/** Offsets are Python string indexes (code points), so slice by code point, not UTF-16. */
function highlight(content: string, marks: Mark[]): ReactNode[] {
  const cps = Array.from(content)
  const sorted = [...marks].sort((a, b) => a.start - b.start || b.end - a.end)
  const out: ReactNode[] = []
  let pos = 0
  for (const m of sorted) {
    if (m.start < pos || m.end > cps.length || m.end <= m.start) continue // overlap or bad span
    if (m.start > pos) out.push(cps.slice(pos, m.start).join(''))
    out.push(
      <mark
        key={`${m.kind}-${m.start}`}
        id={m.id}
        title={m.title}
        className={
          m.kind === 'evidence'
            ? 'rounded-sm bg-amber-200 px-0.5 text-inherit'
            : 'rounded-sm bg-red-200 px-0.5 text-inherit'
        }
      >
        {cps.slice(m.start, m.end).join('')}
      </mark>,
    )
    pos = m.end
  }
  if (pos < cps.length) out.push(cps.slice(pos).join(''))
  return out
}

export function ToolResult({
  runId,
  event,
  evidence,
  flags,
}: {
  runId: string
  event: EventByType<'tool.completed'>
  evidence: EvidenceSpan[]
  flags: InjectionFlag[]
}) {
  const p = event.payload
  const cps = Array.from(p.content)
  const marks: Mark[] = []
  const misaligned: EvidenceSpan[] = []
  for (const ev of evidence) {
    if (cps.slice(ev.start, ev.end).join('') === ev.text) {
      marks.push({
        start: ev.start,
        end: ev.end,
        id: `ev-${ev.seq}`,
        kind: 'evidence',
        title: `${ev.field} (confidence ${ev.confidence.toFixed(2)}, event #${ev.seq})`,
      })
    } else misaligned.push(ev)
  }
  for (const f of flags) {
    const at = p.content.indexOf(f.excerpt)
    if (at >= 0) {
      const start = Array.from(p.content.slice(0, at)).length
      marks.push({
        start,
        end: start + Array.from(f.excerpt).length,
        kind: 'injection',
        title: `possible prompt injection (p=${f.probability.toFixed(2)})`,
      })
    }
  }
  return (
    <div id={`ev-${event.seq}`} className="flex flex-col gap-1">
      <div className="text-muted-foreground flex flex-wrap items-center gap-1.5 text-xs">
        <span>result #{event.seq}</span>
        <span className="font-mono">{p.source}</span>
        <Pill tone={p.trust === 'untrusted' ? 'warn' : 'muted'}>{p.trust}</Pill>
        {p.reconciled && <Pill tone="info">reconciled</Pill>}
        {p.truncated && (
          <span>
            {p.shown_lines}/{p.total_lines} lines
          </span>
        )}
        {p.duration_ms !== null && <span>{p.duration_ms} ms</span>}
        {p.attempts > 1 && <span>{p.attempts} attempts</span>}
      </div>
      {flags.map((f) => (
        <div
          key={f.seq}
          id={`ev-${f.seq}`}
          className="flex items-start gap-2 rounded border border-red-300 bg-red-50 p-2 text-xs text-red-900"
        >
          <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
          <div>
            <div className="font-medium">
              Injection flag: p={f.probability.toFixed(2)} ({f.provider},{' '}
              {f.calibrated ? 'calibrated' : 'uncalibrated'}). Display only, permissions unchanged.
            </div>
            <div className="font-mono">“{f.excerpt}”</div>
          </div>
        </div>
      ))}
      <pre className="bg-muted/60 max-h-80 overflow-auto rounded p-2 font-mono text-xs whitespace-pre-wrap">
        {highlight(p.content, marks)}
      </pre>
      {evidence.length > 0 && (
        <div className="flex flex-wrap gap-1 text-xs">
          {evidence.map((ev) => (
            <Pill key={ev.seq} tone="warn" title={ev.text}>
              {ev.field} {pct(ev.confidence)}
            </Pill>
          ))}
        </div>
      )}
      {misaligned.length > 0 && (
        <div className="text-xs text-red-700">
          {misaligned.length} evidence span(s) do not match the content offsets and are not shown.
        </div>
      )}
      {p.blob_id && <BlobLoader runId={runId} blobId={p.blob_id} />}
    </div>
  )
}

function BlobLoader({ runId, blobId }: { runId: string; blobId: string }) {
  const [text, setText] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  if (text !== null) {
    return (
      <pre className="bg-muted/60 max-h-96 overflow-auto rounded p-2 font-mono text-xs whitespace-pre-wrap">
        {text}
      </pre>
    )
  }
  return (
    <div className="flex items-center gap-2 text-xs">
      <Button
        size="xs"
        variant="outline"
        disabled={busy}
        onClick={() => {
          setBusy(true)
          api
            .blob(runId, blobId)
            .then((b) => setText(b.content))
            .catch((e: unknown) => setErr(errorText(e)))
            .finally(() => setBusy(false))
        }}
      >
        Load full output
      </Button>
      <span className="text-muted-foreground font-mono">{blobId}</span>
      {err && <span className="text-red-700">{err}</span>}
    </div>
  )
}
