// Left column (SCOPE section 13): alert header, triage, mode, hypotheses, recalled memories.

import type { ReactNode } from 'react'
import { KV, Panel, Pill, SeqLink, SeqLinks } from '@/components/bits'
import { clock, pct } from '@/lib/format'
import type { RunState } from '@/lib/state'
import { targetKey } from '@/lib/events'

export function AlertHeader({ s }: { s: RunState }) {
  const a = s.alert
  return (
    <Panel title={a.name} action={<Pill>{s.status}</Pill>}>
      <p className="text-sm">{a.summary}</p>
      {a.description && <p className="text-muted-foreground text-xs">{a.description}</p>}
      <div className="flex flex-wrap gap-1">
        <Pill tone={a.severity === 'critical' ? 'bad' : 'warn'}>{a.severity}</Pill>
        {a.target && <Pill tone="muted">{targetKey(a.target)}</Pill>}
        <Pill tone="info">phase {s.phase}</Pill>
        <Pill tone="muted">{s.backend}</Pill>
      </div>
      <KV k="run">
        <span className="font-mono">{s.run_id}</span>
      </KV>
      <KV k="started">{clock(s.started_at)} UTC</KV>
      {a.starts_at && <KV k="alert since">{clock(a.starts_at)} UTC</KV>}
      <KV k="agent version">
        <span className="font-mono">{s.agent_version}</span>
      </KV>
      {s.status_reason && <KV k="status reason">{s.status_reason}</KV>}
    </Panel>
  )
}

function ProbRows({ probs, pick }: { probs: Record<string, number | undefined>; pick: string }) {
  const rows = Object.entries(probs)
    .filter((x): x is [string, number] => typeof x[1] === 'number')
    .sort((a, b) => b[1] - a[1])
  return (
    <div className="flex flex-col gap-0.5">
      {rows.map(([k, p]) => (
        <div key={k} className="grid grid-cols-[8.5rem_1fr_2.5rem] items-center gap-2 text-xs">
          <span className={k === pick ? 'font-medium' : 'text-muted-foreground'}>{k}</span>
          <div className="bg-muted h-1.5 rounded">
            <div
              className={k === pick ? 'h-full rounded bg-sky-600' : 'h-full rounded bg-sky-300'}
              style={{ width: pct(p) }}
            />
          </div>
          <span className="text-right tabular-nums">{pct(p)}</span>
        </div>
      ))}
    </div>
  )
}

export function TriageCard({ s }: { s: RunState }) {
  const t = s.triage
  if (!t) return <Panel title="Triage">pending</Panel>
  return (
    <Panel
      title="Triage"
      action={<Pill tone={t.calibrated ? 'muted' : 'warn'}>{t.calibrated ? 'calibrated' : 'uncalibrated'}</Pill>}
    >
      <div id={`ev-${t.seq}`} className="text-xs">
        <span className="font-medium">{t.category}</span>, severity{' '}
        <span className="font-medium">{t.severity}</span> (score {t.severity_score.toFixed(2)} of 2)
      </div>
      <ProbRows probs={t.category_probs} pick={t.category} />
      {Object.keys(t.severity_probs).length > 0 && (
        <ProbRows probs={t.severity_probs} pick={t.severity} />
      )}
      <div className="text-muted-foreground text-xs">
        {t.provider} · {t.model} · <SeqLink seq={t.seq} />
      </div>
    </Panel>
  )
}

export function Hypotheses({ s }: { s: RunState }) {
  return (
    <Panel title={`Hypotheses (plan v${s.plan_version})`}>
      {s.hypotheses.length === 0 && <span className="text-muted-foreground text-xs">none yet</span>}
      {s.hypotheses.map((h) => (
        <div key={h.id} className="flex flex-col gap-1 border-b pb-2 last:border-0 last:pb-0">
          <div className="flex items-center gap-2">
            <span className="font-mono text-xs">{h.id}</span>
            <Pill>{h.status}</Pill>
            <span className="text-muted-foreground ml-auto text-xs" title="model-stated, not calibrated">
              conf {h.confidence.toFixed(2)}
            </span>
          </div>
          <p className="text-xs">{h.text}</p>
          {h.evidence_seqs.length > 0 && (
            <div className="text-xs">
              <span className="text-muted-foreground">evidence </span>
              <SeqLinks seqs={h.evidence_seqs} />
            </div>
          )}
        </div>
      ))}
    </Panel>
  )
}

export function Memories({ s }: { s: RunState }) {
  if (s.recalled_memories.length === 0) return null
  return (
    <Panel title="Recalled memories">
      {s.recalled_memories.map((m) => (
        <div key={m.id} className="text-xs">
          <div className="flex gap-1">
            <Pill tone="muted">{m.kind}</Pill>
            {m.stale && <Pill tone="warn">stale</Pill>}
            <span className="text-muted-foreground">{m.age_days.toFixed(0)}d old</span>
          </div>
          <p className="mt-1">{m.content}</p>
        </div>
      ))}
    </Panel>
  )
}

export function PendingQuestion({ s }: { s: RunState }) {
  const q = s.pending_question
  if (!q) return null
  return (
    <Panel title="Agent asks" className="ring-amber-400">
      <p className="text-sm">{q.question}</p>
      <p className="text-muted-foreground text-xs">
        Answer in the steer box; it is sent as the answer to {q.tool_call_id}.
      </p>
    </Panel>
  )
}

export function LeftPanel({ s, modeSelector }: { s: RunState; modeSelector?: ReactNode }) {
  return (
    <div className="flex flex-col gap-3">
      <AlertHeader s={s} />
      <TriageCard s={s} />
      {modeSelector}
      <PendingQuestion s={s} />
      <Hypotheses s={s} />
      <Memories s={s} />
    </div>
  )
}
