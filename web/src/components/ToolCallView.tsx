// One tool call inside a step card, built from all of its events: request, policy, approval,
// write-ahead start (what actually ran), result or failure, and the judge calls about it.

import type { ReactNode } from 'react'
import { Collapsible, DiffView, JsonBlock, KV, Pill } from '@/components/bits'
import { ToolResult } from '@/components/ToolResult'
import type { Event, EventByType } from '@/lib/events'
import { targetKey } from '@/lib/events'
import { argsInline, usd } from '@/lib/format'
import type { RunState } from '@/lib/state'

export type ApprovalRenderer = (
  request: EventByType<'approval.requested'>,
  decided: EventByType<'approval.decided'> | null,
) => ReactNode

function pick<T extends Event['type']>(events: Event[], t: T): EventByType<T>[] {
  return events.filter((e) => e.type === t) as unknown as EventByType<T>[]
}

export function JudgeLine({ e }: { e: EventByType<'llm.called'> }) {
  const p = e.payload
  return (
    <div id={`ev-${e.seq}`} className="text-muted-foreground text-xs">
      judge · {p.purpose ?? 'decide'} · {p.provider}/{p.model} · {p.latency_ms} ms ·{' '}
      {usd(p.cost_usd)}
    </div>
  )
}

function PolicyLine({ e }: { e: EventByType<'policy.decided'> }) {
  const p = e.payload
  return (
    <div id={`ev-${e.seq}`} className="flex flex-wrap items-center gap-1.5 text-xs">
      <span className="text-muted-foreground">policy{p.edited ? ' (edited re-check)' : ''}</span>
      <Pill>{p.decision.kind}</Pill>
      {p.decision.tier && <Pill tone="muted">{p.decision.tier}</Pill>}
      <span>{p.decision.reasons.join('; ')}</span>
      {p.judge_confidence !== null && (
        <span className="text-muted-foreground">
          support {p.judge_confidence.toFixed(2)}
          {p.calibrated === false ? ' (uncalibrated)' : ''}
        </span>
      )}
    </div>
  )
}

function DefaultApproval({ e }: { e: EventByType<'approval.requested'> }) {
  return (
    <div id={`ev-${e.seq}`} className="text-xs">
      approval requested <span className="font-mono">{e.payload.approval_id}</span>
    </div>
  )
}

/** What ran, from `tool.started` (ADR-015): after an edit it differs from the approval card. */
function WhatRan({ e }: { e: EventByType<'tool.started'> }) {
  const p = e.payload
  if (!p.mutating) return null
  return (
    <Collapsible summary={`what ran (tool.started #${e.seq}): ${p.tool} ${argsInline(p.args)}`}>
      <div className="flex flex-col gap-1.5 rounded border p-2">
        <KV k="idem key">
          <span className="font-mono">{p.idem_key}</span>
        </KV>
        {p.target_before && (
          <KV k="target before">
            {targetKey(p.target_before.target)} gen {p.target_before.generation ?? '-'} rev{' '}
            {p.target_before.revision ?? '-'} · {p.target_before.image ?? ''}
          </KV>
        )}
        {p.dry_run && (
          <>
            <KV k="blast radius">{p.dry_run.blast_radius}</KV>
            <DiffView diff={p.dry_run.diff} />
            {p.dry_run.warnings.map((w) => (
              <div key={w} className="text-xs text-amber-800">
                warning: {w}
              </div>
            ))}
          </>
        )}
        <KV k="inverse">
          {p.inverse ? `${p.inverse.tool} ${argsInline(p.inverse.args)}` : 'none recorded'}
        </KV>
        <KV k="verify">{p.verify_criterion ? JSON.stringify(p.verify_criterion) : 'default'}</KV>
      </div>
    </Collapsible>
  )
}

export function ToolCallView({
  s,
  events,
  renderApproval,
}: {
  s: RunState
  events: Event[]
  renderApproval?: ApprovalRenderer
}) {
  const requested = pick(events, 'tool.requested')[0]
  const id = requested?.payload.tool_call_id ?? ''
  const rec = s.tool_calls[id]
  const policies = pick(events, 'policy.decided')
  const approvalReq = pick(events, 'approval.requested')[0]
  const approvalDec = pick(events, 'approval.decided')[0] ?? null
  const starts = pick(events, 'tool.started')
  const completed = pick(events, 'tool.completed')[0]
  const failed = pick(events, 'tool.failed')[0]
  const judges = pick(events, 'llm.called')
  const tool = requested?.payload.tool ?? rec?.tool ?? '?'
  const args = requested?.payload.args ?? {}
  const edited =
    rec?.executed_tool !== null &&
    rec?.executed_tool !== undefined &&
    (rec.executed_tool !== tool || JSON.stringify(rec.executed_args) !== JSON.stringify(args))

  return (
    <div
      id={requested ? `ev-${requested.seq}` : undefined}
      className="flex flex-col gap-1.5 rounded-lg border p-2.5"
    >
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="font-mono text-sm font-medium">{tool}</span>
        <span className="text-muted-foreground min-w-0 truncate font-mono text-xs">
          {tool === 'update_plan' ? '' : argsInline(args)}
        </span>
        <span className="ml-auto flex gap-1">
          {requested?.payload.tier && <Pill tone="muted">{requested.payload.tier}</Pill>}
          {rec && <Pill>{rec.status}</Pill>}
        </span>
      </div>
      {edited && rec && (
        <div className="text-xs">
          <Pill tone="warn">edited</Pill> ran as{' '}
          <span className="font-mono">
            {rec.executed_tool} {argsInline(rec.executed_args ?? {})}
          </span>
        </div>
      )}
      <Collapsible summary="args">
        <JsonBlock value={args} />
      </Collapsible>
      {policies.map((p) => (
        <PolicyLine key={p.seq} e={p} />
      ))}
      {approvalReq &&
        (renderApproval ? (
          renderApproval(approvalReq, approvalDec)
        ) : (
          <DefaultApproval e={approvalReq} />
        ))}
      {starts.length > 1 && (
        <div className="text-muted-foreground text-xs">{starts.length} attempts started</div>
      )}
      {starts.length > 0 && <WhatRan e={starts[starts.length - 1]} />}
      {completed && (
        <ToolResult
          runId={s.run_id}
          event={completed}
          evidence={s.evidence.filter((ev) => ev.source_seq === completed.seq)}
          flags={s.injection_flags.filter((f) => f.source_seq === completed.seq)}
        />
      )}
      {failed && (
        <div
          id={`ev-${failed.seq}`}
          className="flex flex-wrap items-center gap-1.5 rounded border border-red-200 bg-red-50 p-2 text-xs text-red-900"
        >
          <span>failed #{failed.seq}</span>
          <Pill tone="bad">{failed.payload.error_class}</Pill>
          <span>{failed.payload.message}</span>
          {failed.payload.retryable && <Pill tone="muted">retryable</Pill>}
        </div>
      )}
      {judges.map((j) => (
        <JudgeLine key={j.seq} e={j} />
      ))}
    </div>
  )
}
