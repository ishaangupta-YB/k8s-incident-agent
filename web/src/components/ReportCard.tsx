// End of the run: outcome, root cause, confidence, evidence, actions with approvers,
// "Promote to memory" and "Download audit log" (SCOPE section 13).

import { useState } from 'react'
import type { ReactNode } from 'react'
import { Download } from 'lucide-react'
import { JsonBlock, KV, Panel, Pill, SeqLink, SeqLinks } from '@/components/bits'
import { Button } from '@/components/ui/button'
import { api, errorText } from '@/lib/api'
import { argsInline, pct } from '@/lib/format'
import type { RunState } from '@/lib/state'

/** Tiny, safe markdown subset for the report summary: headings, lists, **bold**, `code`, #seq. */
function inline(text: string): ReactNode[] {
  return text.split(/(\*\*[^*]+\*\*|`[^`]+`|#\d+)/g).map((part, i) => {
    if (part.startsWith('**') && part.endsWith('**')) return <strong key={i}>{part.slice(2, -2)}</strong>
    if (part.startsWith('`') && part.endsWith('`')) {
      return (
        <code key={i} className="bg-muted rounded px-1 font-mono text-xs">
          {part.slice(1, -1)}
        </code>
      )
    }
    if (/^#\d+$/.test(part)) return <SeqLink key={i} seq={Number(part.slice(1))} />
    return part
  })
}

function Summary({ md }: { md: string }) {
  return (
    <div className="flex flex-col gap-1.5 text-sm">
      {md.split('\n').map((line, i) => {
        if (line.trim() === '') return null
        const h = /^(#{1,6})\s+(.*)$/.exec(line)
        if (h) return <div key={i} className="font-medium">{inline(h[2])}</div>
        return <p key={i}>{inline(line)}</p>
      })}
    </div>
  )
}

async function downloadAudit(runId: string): Promise<void> {
  const audit = await api.audit(runId)
  const blob = new Blob([JSON.stringify(audit, null, 2)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `audit-${runId}.json`
  a.click()
  URL.revokeObjectURL(url)
}

export function ReportCard({ s, operator }: { s: RunState; operator: string }) {
  const [note, setNote] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const r = s.report
  if (!s.terminal || !r) return null

  const promote = (proposalId: string) => {
    setBusy(proposalId)
    api
      .promoteMemory(s.run_id, { proposal_id: proposalId, operator })
      .then((res) => setNote(`promoted as ${res.memory_id}`))
      .catch((e: unknown) => setNote(errorText(e)))
      .finally(() => setBusy(null))
  }

  return (
    <Panel
      title="Report"
      action={<Pill>{s.outcome ?? s.status}</Pill>}
      className="ring-2 ring-foreground/20"
    >
      {r.root_cause && (
        <KV k="root cause">
          <span className="text-sm">{r.root_cause}</span>
        </KV>
      )}
      <KV k="category">{r.category ?? 'n/a'}</KV>
      <KV k="confidence">
        {r.confidence !== null ? `${pct(r.confidence)} (model-stated)` : 'n/a'}
      </KV>
      {r.reason && <KV k="why it ended">{r.reason}</KV>}
      <KV k="evidence">
        <SeqLinks seqs={r.evidence_seqs} />
      </KV>
      <div className="flex flex-col gap-1">
        <div className="text-muted-foreground text-xs">actions</div>
        {r.actions.length === 0 && <div className="text-xs">no mutations</div>}
        {r.actions.map((a, i) => (
          <div key={a.tool_call_id} className="flex flex-wrap items-center gap-1.5 rounded border p-1.5 text-xs">
            <span>{i + 1}.</span>
            <span className="font-mono">
              {a.tool} {argsInline(a.args)}
            </span>
            <Pill tone={a.applied ? 'good' : 'bad'}>{a.applied ? 'applied' : 'not applied'}</Pill>
            {a.reverted && <Pill tone="warn">reverted</Pill>}
            {a.verify_passed !== null && (
              <Pill tone={a.verify_passed ? 'good' : 'bad'}>
                verify {a.verify_passed ? 'passed' : 'failed'}
              </Pill>
            )}
            <span className="text-muted-foreground ml-auto">
              {a.approved_by ? `approved by ${a.approved_by}` : 'no approval'}
            </span>
          </div>
        ))}
      </div>
      <Summary md={r.summary} />
      <div className="flex flex-col gap-1">
        <div className="text-muted-foreground text-xs">memory proposals</div>
        {s.memory_proposals.length === 0 && (
          <div className="flex items-center gap-2 text-xs">
            <Button size="xs" variant="outline" disabled title="this run proposed no memory">
              Promote to memory
            </Button>
            <span className="text-muted-foreground">none proposed</span>
          </div>
        )}
        {s.memory_proposals.map((m) => (
          <div key={m.proposal_id} className="flex flex-col gap-1 rounded border p-1.5 text-xs">
            <span>
              <Pill tone="muted">{m.kind}</Pill> {m.content}
            </span>
            <Button
              size="xs"
              variant="outline"
              className="self-start"
              disabled={busy !== null || m.promoted_memory_id !== null}
              onClick={() => promote(m.proposal_id)}
            >
              {m.promoted_memory_id ? `Promoted (${m.promoted_memory_id})` : 'Promote to memory'}
            </Button>
          </div>
        ))}
      </div>
      <div className="flex items-center gap-2">
        <Button
          size="sm"
          variant="outline"
          onClick={() => downloadAudit(s.run_id).catch((e: unknown) => setNote(errorText(e)))}
        >
          <Download /> Download audit log
        </Button>
        {note && <span className="text-xs">{note}</span>}
      </div>
      {s.mutations.length > 0 && (
        <details>
          <summary className="text-muted-foreground cursor-pointer text-xs">mutation records</summary>
          <JsonBlock value={s.mutations} />
        </details>
      )}
    </Panel>
  )
}
