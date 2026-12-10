// Centre column: step timeline. Step cards are built from events (not chat bubbles, no token
// streaming). Tool events are grouped into one ToolCallView per call; everything else is
// rendered inline in seq order. Every rendered event has an `ev-<seq>` anchor.

import { useMemo } from 'react'
import type { ReactNode } from 'react'
import { ArrowRight, Brain, MessageSquare } from 'lucide-react'
import { Collapsible, JsonBlock, Pill, SeqLink, SeqLinks } from '@/components/bits'
import { JudgeLine, ToolCallView } from '@/components/ToolCallView'
import type { ApprovalRenderer } from '@/components/ToolCallView'
import type { Event, EventByType } from '@/lib/events'
import { targetKey } from '@/lib/events'
import { clock, eventsByToolCall, groupBySteps, pct, tokens, usd } from '@/lib/format'
import type { StepGroup } from '@/lib/format'
import type { RunState, StepRecord } from '@/lib/state'

function Line({ e, children, tone }: { e: Event; children: ReactNode; tone?: string }) {
  return (
    <div id={`ev-${e.seq}`} className={`flex flex-wrap items-center gap-1.5 text-xs ${tone ?? ''}`}>
      <span className="text-muted-foreground w-14 shrink-0 font-mono">{clock(e.ts)}</span>
      {children}
    </div>
  )
}

function Rationale({ e }: { e: EventByType<'llm.called'> }) {
  const p = e.payload
  const reasoning = p.parts.some((x) => x.type === 'reasoning')
  return (
    <div id={`ev-${e.seq}`} className="flex flex-col gap-1">
      {p.text && <p className="text-sm leading-relaxed">{p.text}</p>}
      <div className="text-muted-foreground flex flex-wrap items-center gap-1.5 text-xs">
        <span>
          planner {p.provider}/{p.model}
          {p.effort ? `@${p.effort}` : ''} · in {tokens(p.usage.input_tokens)} (cached{' '}
          {tokens(p.usage.cached_tokens)}) · out {tokens(p.usage.output_tokens)} · {p.latency_ms}{' '}
          ms · {usd(p.cost_usd)}
        </span>
        {reasoning && (
          <Pill tone="muted" title="provider reasoning block kept for the next turn, never shown">
            <Brain className="size-3" /> reasoning (hidden)
          </Pill>
        )}
        {p.delivered_message_seqs.length > 0 && (
          <span>
            delivered operator message <SeqLinks seqs={p.delivered_message_seqs} />
          </span>
        )}
      </div>
    </div>
  )
}

function VerifyResult({ e }: { e: EventByType<'verify.result'> }) {
  const p = e.payload
  return (
    <div
      id={`ev-${e.seq}`}
      className={`flex flex-col gap-1 rounded border p-2 text-xs ${
        p.passed ? 'border-emerald-200 bg-emerald-50' : 'border-red-200 bg-red-50'
      }`}
    >
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="font-medium">verify #{e.seq}</span>
        <Pill tone={p.passed ? 'good' : 'bad'}>{p.passed ? 'passed' : 'failed'}</Pill>
        <span>
          {p.criterion.kind} on {targetKey(p.target)} after {p.duration_s}s
        </span>
      </div>
      <div>{p.message}</div>
      <Collapsible summary="observed">
        <JsonBlock value={p.observed} />
      </Collapsible>
    </div>
  )
}

function InlineEvent({ e }: { e: Event }): ReactNode {
  switch (e.type) {
    case 'run.created':
      return (
        <Line e={e}>
          run created · mode {e.payload.mode} · budgets {e.payload.budgets.max_steps} steps,{' '}
          {usd(e.payload.budgets.max_cost_usd)}, {e.payload.budgets.max_wall_clock_s}s
        </Line>
      )
    case 'triage.decided':
      return (
        <Line e={e}>
          triage <Pill tone="info">{e.payload.category}</Pill>
          {pct(e.payload.category_probs[e.payload.category] ?? 0)} · {e.payload.severity} (
          {e.payload.severity_score.toFixed(2)})
        </Line>
      )
    case 'llm.called':
      return e.payload.role === 'planner' ? <Rationale e={e} /> : <JudgeLine e={e} />
    case 'llm.failover': {
      const p = e.payload
      return (
        <Line e={e} tone="text-amber-900">
          <Pill tone="warn">failover</Pill>
          {p.role}: {p.from_provider} <ArrowRight className="size-3" /> {p.to_provider ?? 'none'} (
          {p.reason}, attempt {p.attempt}
          {p.status_code ? `, HTTP ${p.status_code}` : ''}
          {p.message ? `: ${p.message}` : ''})
        </Line>
      )
    }
    case 'plan.updated':
      return (
        <Line e={e}>
          plan updated:
          {e.payload.hypotheses.map((h) => (
            <span key={h.id} className="inline-flex items-center gap-1">
              <span className="font-mono">{h.id}</span>
              <Pill>{h.status}</Pill>
              {h.confidence.toFixed(2)}
            </span>
          ))}
        </Line>
      )
    case 'run.phase_changed':
      return (
        <Line e={e} tone="text-muted-foreground">
          phase {e.payload.from_phase} <ArrowRight className="size-3" /> {e.payload.to_phase}
          {e.payload.reason ? ` (${e.payload.reason})` : ''}
        </Line>
      )
    case 'run.status_changed':
      return (
        <Line e={e}>
          status <Pill>{e.payload.to_status}</Pill>
          {e.payload.reason && <span className="text-muted-foreground">{e.payload.reason}</span>}
        </Line>
      )
    case 'run.mode_changed':
      return (
        <Line e={e}>
          mode {e.payload.from_mode} <ArrowRight className="size-3" /> {e.payload.to_mode} by{' '}
          {e.payload.operator}
          {e.payload.reason ? ` (${e.payload.reason})` : ''}
        </Line>
      )
    case 'run.control_requested':
      return (
        <Line e={e}>
          {e.payload.operator} requested <Pill tone="warn">{e.payload.action}</Pill>
          {e.payload.reason}
        </Line>
      )
    case 'operator.message':
      return (
        <Line e={e} tone="rounded bg-sky-50 p-1.5">
          <MessageSquare className="size-3.5 text-sky-700" />
          <span className="font-medium">{e.payload.operator}</span>
          <span className="text-muted-foreground">
            {e.payload.answers_tool_call_id ? 'answer (queued)' : 'steer (queued)'}
          </span>
          <span>{e.payload.text}</span>
        </Line>
      )
    case 'verify.started': {
      const p = e.payload
      return (
        <Line e={e}>
          verify started: {p.criterion.kind}
          {p.criterion.kind === 'restarts_stable_for' ? ` ${p.criterion.seconds}s` : ''} on{' '}
          {targetKey(p.target)} (timeout {p.timeout_s}s)
        </Line>
      )
    }
    case 'verify.result':
      return <VerifyResult e={e} />
    case 'budget.warning':
      return (
        <Line e={e} tone="text-amber-900">
          <Pill tone="warn">budget</Pill> {e.payload.budget} {e.payload.used} of {e.payload.limit}
        </Line>
      )
    case 'loop.detected':
      return (
        <Line e={e} tone="text-amber-900">
          <Pill tone="warn">loop</Pill> {e.payload.reason} · {e.payload.count}x{' '}
          {e.payload.tool ?? '-'} · {e.payload.action}
        </Line>
      )
    case 'context.compacted': {
      const quarantine = e.payload.cleared.some((c) => c.startsWith('quarantined'))
      return (
        <Line e={e} tone={quarantine ? 'text-amber-900' : undefined}>
          {quarantine ? <Pill tone="warn">quarantine</Pill> : 'context compacted'}{' '}
          {tokens(e.payload.tokens_before)} <ArrowRight className="size-3" />{' '}
          {tokens(e.payload.tokens_after)} tokens · {e.payload.cleared.join(', ')}
          {e.payload.summary && (
            <details className="text-muted-foreground mt-1 basis-full text-xs">
              <summary className="cursor-pointer">summary of {e.payload.summarized_messages} messages</summary>
              <pre className="whitespace-pre-wrap">{e.payload.summary}</pre>
            </details>
          )}
        </Line>
      )
    }
    case 'memory.recalled':
      return <Line e={e}>recalled {e.payload.memories.length} memories</Line>
    case 'memory.proposed':
      return (
        <Line e={e}>
          memory proposed ({e.payload.kind}): {e.payload.content}
        </Line>
      )
    case 'memory.promoted':
      return (
        <Line e={e}>
          memory {e.payload.memory_id} promoted by {e.payload.promoted_by}
        </Line>
      )
    case 'run.finished':
      return (
        <Line e={e}>
          run finished <Pill>{e.payload.outcome}</Pill>
          {e.payload.reason}
        </Line>
      )
    default:
      return null // step.started is the card header; tool events live in ToolCallView
  }
}

function StepHeader({ group, rec }: { group: StepGroup; rec: StepRecord | undefined }) {
  if (group.step === 0) return <div className="text-sm font-medium">Run start</div>
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      <span className="text-sm font-medium">Step {group.step}</span>
      {rec && <Pill tone="muted">{rec.phase}</Pill>}
      {rec?.provider && (
        <Pill tone={rec.provider === 'mercury' ? 'info' : 'muted'} title={rec.model ?? ''}>
          {rec.provider}
        </Pill>
      )}
      {rec?.failover && <Pill tone="warn">failover</Pill>}
      {rec && (
        <span className="text-muted-foreground ml-auto text-xs">
          {tokens(rec.usage.input_tokens)} in · {tokens(rec.usage.output_tokens)} out ·{' '}
          {rec.latency_ms} ms · {usd(rec.cost_usd)} · <SeqLink seq={rec.started_seq} />
        </span>
      )}
    </div>
  )
}

export function Timeline({
  s,
  events,
  renderApproval,
}: {
  s: RunState
  events: Event[]
  renderApproval?: ApprovalRenderer
}) {
  const groups = useMemo(() => groupBySteps(events), [events])
  const byCall = useMemo(() => eventsByToolCall(events), [events])
  const firstSeqOfCall = useMemo(() => {
    const m = new Map<number, string>()
    for (const [id, evs] of byCall) if (evs.length > 0) m.set(evs[0].seq, id)
    return m
  }, [byCall])
  const consumed = useMemo(() => {
    const set = new Set<number>()
    for (const evs of byCall.values()) for (const e of evs) set.add(e.seq)
    return set
  }, [byCall])

  return (
    <div className="flex flex-col gap-3">
      {groups.map((g) => (
        <section
          key={g.step}
          id={`step-${g.step}`}
          className="bg-card flex flex-col gap-2 rounded-xl p-3 ring-1 ring-foreground/10"
        >
          <StepHeader group={g} rec={s.steps.find((r) => r.step === g.step)} />
          {g.events.map((e) => {
            const callId = firstSeqOfCall.get(e.seq)
            if (callId) {
              return (
                <ToolCallView
                  key={e.seq}
                  s={s}
                  events={byCall.get(callId) ?? []}
                  renderApproval={renderApproval}
                />
              )
            }
            if (consumed.has(e.seq)) return null
            return <InlineEvent key={e.seq} e={e} />
          })}
        </section>
      ))}
    </div>
  )
}
