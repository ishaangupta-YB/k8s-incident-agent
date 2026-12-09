// Inline approval card (SCOPE section 3 step 5, lane D brief task 5). Approve, Edit and
// approve (JSON editor, the tool can change too), Reject with reason. Buttons disable on
// click; a 409 shows "already decided by <operator>".

import { useState } from 'react'
import { DiffView, JsonBlock, KV, Pill, SeqLink, SeqLinks } from '@/components/bits'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { ApiError, api, errorText } from '@/lib/api'
import type { ApprovalDecisionRequest } from '@/lib/api-types'
import { MUTATING_TOOLS, targetKey } from '@/lib/events'
import type { EventByType, VerifyCriterion } from '@/lib/events'
import { tsMicros } from '@/lib/fold'
import { argsInline, countdown } from '@/lib/format'
import type { RunState } from '@/lib/state'

type JsonObject = Record<string, unknown>

/** Client-side shape check for edited actions; the server re-runs schema and policy (E25). */
const REQUIRED: Record<string, string[]> = {
  rollout_undo: ['ns', 'name'],
  restart_deployment: ['ns', 'name'],
  set_memory_limit: ['ns', 'name', 'container', 'value'],
  scale: ['ns', 'name', 'replicas'],
}

export function validateEdit(text: string): { tool: string; args: JsonObject } | string {
  let v: unknown
  try {
    v = JSON.parse(text)
  } catch (e) {
    return `invalid JSON: ${(e as Error).message}`
  }
  if (typeof v !== 'object' || v === null || Array.isArray(v)) return 'expected {"tool", "args"}'
  const o = v as Record<string, unknown>
  const extra = Object.keys(o).filter((k) => k !== 'tool' && k !== 'args')
  if (extra.length) return `unknown keys: ${extra.join(', ')}`
  if (typeof o.tool !== 'string' || !(MUTATING_TOOLS as readonly string[]).includes(o.tool)) {
    return `tool must be one of ${MUTATING_TOOLS.join(', ')}`
  }
  if (typeof o.args !== 'object' || o.args === null || Array.isArray(o.args)) {
    return 'args must be an object'
  }
  const args = o.args as JsonObject
  const missing = REQUIRED[o.tool].filter((k) => !(k in args))
  if (missing.length) return `missing args: ${missing.join(', ')}`
  if (o.tool === 'set_memory_limit' && !/^[1-9][0-9]{0,5}(Mi|Gi)$/.test(String(args.value))) {
    return 'value must look like 256Mi or 1Gi'
  }
  if (o.tool === 'scale' && !(Number.isInteger(args.replicas) && Number(args.replicas) >= 0)) {
    return 'replicas must be an integer >= 0'
  }
  if (o.tool === 'rollout_undo' && args.to_revision !== undefined && args.to_revision !== null) {
    if (!(Number.isInteger(args.to_revision) && Number(args.to_revision) >= 1)) {
      return 'to_revision must be an integer >= 1'
    }
  }
  return { tool: o.tool, args }
}

function CriterionSelect({
  value,
  onChange,
  disabled,
}: {
  value: VerifyCriterion
  onChange: (c: VerifyCriterion) => void
  disabled: boolean
}) {
  const num = (s: string, fallback: number) => (s === '' || Number.isNaN(Number(s)) ? fallback : Number(s))
  return (
    <div className="flex flex-wrap items-center gap-1.5 text-xs">
      <select
        className="h-7 rounded-md border px-1.5"
        disabled={disabled}
        value={value.kind}
        onChange={(e) => {
          const k = e.target.value
          if (k === 'pods_ready') onChange({ kind: 'pods_ready', min_ready: null })
          if (k === 'restarts_stable_for') onChange({ kind: 'restarts_stable_for', seconds: 60 })
          if (k === 'error_rate_below') onChange({ kind: 'error_rate_below', threshold: 0.05, window_s: 60 })
        }}
        aria-label="verify criterion"
      >
        <option value="pods_ready">pods_ready</option>
        <option value="restarts_stable_for">restarts_stable_for</option>
        <option value="error_rate_below">error_rate_below</option>
      </select>
      {value.kind === 'pods_ready' && (
        <Input
          className="h-7 w-28"
          placeholder="min_ready (all)"
          disabled={disabled}
          value={value.min_ready ?? ''}
          onChange={(e) =>
            onChange({ kind: 'pods_ready', min_ready: e.target.value === '' ? null : num(e.target.value, 1) })
          }
        />
      )}
      {value.kind === 'restarts_stable_for' && (
        <label className="flex items-center gap-1">
          seconds
          <Input
            className="h-7 w-20"
            type="number"
            min={10}
            max={600}
            disabled={disabled}
            value={value.seconds}
            onChange={(e) => onChange({ kind: 'restarts_stable_for', seconds: num(e.target.value, 60) })}
          />
        </label>
      )}
      {value.kind === 'error_rate_below' && (
        <>
          <label className="flex items-center gap-1">
            threshold
            <Input
              className="h-7 w-20"
              type="number"
              step={0.01}
              disabled={disabled}
              value={value.threshold}
              onChange={(e) => onChange({ ...value, threshold: num(e.target.value, 0.05) })}
            />
          </label>
          <label className="flex items-center gap-1">
            window_s
            <Input
              className="h-7 w-20"
              type="number"
              disabled={disabled}
              value={value.window_s}
              onChange={(e) => onChange({ ...value, window_s: num(e.target.value, 60) })}
            />
          </label>
        </>
      )}
    </div>
  )
}

function criterionError(c: VerifyCriterion): string | null {
  if (c.kind === 'restarts_stable_for' && !(c.seconds >= 10 && c.seconds <= 600)) return 'seconds must be 10..600'
  if (c.kind === 'error_rate_below') {
    if (!(c.threshold > 0 && c.threshold <= 1)) return 'threshold must be in (0, 1]'
    if (!(c.window_s >= 10 && c.window_s <= 600)) return 'window_s must be 10..600'
  }
  if (c.kind === 'pods_ready' && c.min_ready !== null && !(Number.isInteger(c.min_ready) && c.min_ready >= 1)) {
    return 'min_ready must be an integer >= 1'
  }
  return null
}

function Decided({ e }: { e: EventByType<'approval.decided'> }) {
  const d = e.payload
  const label = d.expired ? 'expired' : d.decision === 'approve' ? 'approved' : d.decision === 'edit' ? 'edited' : 'rejected'
  return (
    <div id={`ev-${e.seq}`} className="flex flex-col gap-1 rounded border p-2 text-xs">
      <div className="flex flex-wrap items-center gap-1.5">
        <Pill tone={d.decision === 'reject' ? 'bad' : d.decision === 'edit' ? 'warn' : 'good'}>{label}</Pill>
        <span>by {d.operator}</span>
        <SeqLink seq={e.seq} />
        {d.reason && <span className="text-muted-foreground">“{d.reason}”</span>}
      </div>
      {d.decision === 'edit' && (
        <div>
          edited to{' '}
          <span className="font-mono">
            {d.edited_tool ?? '(same tool)'} {argsInline(d.edited_args ?? {})}
          </span>
        </div>
      )}
      {d.verify_criterion && <div>verify override: {JSON.stringify(d.verify_criterion)}</div>}
    </div>
  )
}

export function ApprovalCard({
  s,
  request,
  decided,
  operator,
  now,
}: {
  s: RunState
  request: EventByType<'approval.requested'>
  decided: EventByType<'approval.decided'> | null
  operator: string
  now: number
}) {
  const r = request.payload
  const pending = !decided && s.pending_approval?.approval_id === r.approval_id && !s.terminal
  const [mode, setMode] = useState<'idle' | 'edit' | 'reject'>('idle')
  const [criterion, setCriterion] = useState<VerifyCriterion>(r.verify_criterion)
  const [editText, setEditText] = useState(() =>
    JSON.stringify({ tool: r.action.tool, args: r.dry_run.resolved_args }, null, 2),
  )
  const [reason, setReason] = useState('')
  const [submitted, setSubmitted] = useState(false)
  const [msg, setMsg] = useState<string | null>(null)

  const msLeft = tsMicros(r.expires_at) / 1000 - now
  const expired = msLeft <= 0
  const edit = mode === 'edit' ? validateEdit(editText) : null
  const critErr = criterionError(criterion)
  const locked = submitted || !pending || expired

  const send = (body: Omit<ApprovalDecisionRequest, 'operator' | 'verify_criterion'>) => {
    setSubmitted(true)
    setMsg(null)
    const changed = JSON.stringify(criterion) !== JSON.stringify(r.verify_criterion)
    api
      .decide(s.run_id, r.approval_id, { ...body, operator, verify_criterion: changed ? criterion : null })
      .then((res) => setMsg(`sent: ${res.decision}${res.policy ? ` (policy ${res.policy.kind})` : ''}`))
      .catch((e: unknown) => {
        if (e instanceof ApiError && e.status === 409) {
          const who =
            s.approvals.find((a) => a.approval_id === r.approval_id)?.decision?.operator ??
            /decided by (\S+)/.exec(e.message)?.[1] ??
            'another operator'
          setMsg(`already decided by ${who}`)
        } else {
          setMsg(errorText(e))
          setSubmitted(false) // network or validation error: allow a retry
        }
      })
  }

  return (
    <div
      id={`ev-${request.seq}`}
      className={`flex flex-col gap-2 rounded-lg border-2 p-3 ${pending ? 'border-amber-400 bg-amber-50/40' : 'border-border'}`}
    >
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="text-sm font-medium">Approval</span>
        <span className="font-mono text-sm">
          {r.action.tool} {argsInline(r.action.args)}
        </span>
        <Pill tone="muted">{r.tier}</Pill>
        <span className="ml-auto text-xs">
          {pending ? (
            expired ? (
              <Pill tone="bad">expired, awaiting server</Pill>
            ) : (
              <Pill tone="warn">expires in {countdown(msLeft)}</Pill>
            )
          ) : (
            <Pill tone="muted">closed</Pill>
          )}
        </span>
      </div>
      <KV k="will run">
        <span className="font-mono">
          {r.action.tool} {argsInline(r.dry_run.resolved_args)}
        </span>
      </KV>
      <KV k="target">
        {targetKey(r.target)}
        {r.target_snapshot &&
          ` · gen ${r.target_snapshot.generation ?? '-'} rev ${r.target_snapshot.revision ?? '-'} · ${r.target_snapshot.ready_replicas ?? '?'}/${r.target_snapshot.replicas ?? '?'} ready · ${r.target_snapshot.image ?? ''}`}
      </KV>
      <KV k="policy">{r.policy_reasons.join('; ') || 'none'}</KV>
      <KV k="blast radius">
        {r.dry_run.blast_radius} ({r.dry_run.pods_affected} pods; targets{' '}
        {r.dry_run.targets.map(targetKey).join(', ')})
      </KV>
      <DiffView diff={r.dry_run.diff} />
      {r.dry_run.warnings.map((w) => (
        <div key={w} className="text-xs text-amber-800">
          warning: {w}
        </div>
      ))}
      <KV k="inverse">
        {r.inverse ? (
          <span>
            <span className="font-mono">
              {r.inverse.tool} {argsInline(r.inverse.args)}
            </span>{' '}
            {r.inverse.description}
          </span>
        ) : (
          <Pill tone="warn">no inverse</Pill>
        )}
      </KV>
      <KV k="rationale">
        <span>{r.rationale}</span>
      </KV>
      <KV k="evidence">
        <SeqLinks seqs={r.evidence_seqs} />
        {r.hypothesis_id && <span className="text-muted-foreground"> · supports {r.hypothesis_id}</span>}
      </KV>
      <KV k="support">
        {r.support_probability !== null ? r.support_probability.toFixed(2) : 'n/a'}{' '}
        <Pill tone={r.calibrated ? 'muted' : 'warn'}>{r.calibrated ? 'calibrated' : 'uncalibrated'}</Pill>
      </KV>
      <KV k="verify">
        <CriterionSelect value={criterion} onChange={setCriterion} disabled={locked} />
      </KV>
      {critErr && <div className="text-xs text-red-700">{critErr}</div>}

      {mode === 'edit' && (
        <div className="flex flex-col gap-1">
          <div className="text-muted-foreground text-xs">
            Edit the action as JSON. The tool can change too; the server re-checks schema and policy.
          </div>
          <Textarea
            className="min-h-32 font-mono text-xs"
            value={editText}
            disabled={locked}
            onChange={(e) => setEditText(e.target.value)}
            aria-label="edited action JSON"
          />
          {typeof edit === 'string' && <div className="text-xs text-red-700">{edit}</div>}
        </div>
      )}
      {(mode === 'reject' || mode === 'edit') && (
        <Textarea
          className="min-h-14 text-xs"
          placeholder={mode === 'reject' ? 'Reason for rejecting (required)' : 'Reason (optional)'}
          value={reason}
          disabled={locked}
          onChange={(e) => setReason(e.target.value)}
          aria-label="reason"
        />
      )}

      {decided ? (
        <Decided e={decided} />
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          {mode === 'idle' && (
            <>
              <Button size="sm" disabled={locked || critErr !== null} onClick={() => send({ decision: 'approve' })}>
                Approve
              </Button>
              <Button size="sm" variant="outline" disabled={locked} onClick={() => setMode('edit')}>
                Edit and approve
              </Button>
              <Button size="sm" variant="destructive" disabled={locked} onClick={() => setMode('reject')}>
                Reject
              </Button>
            </>
          )}
          {mode === 'edit' && (
            <Button
              size="sm"
              disabled={locked || typeof edit === 'string' || edit === null || critErr !== null}
              onClick={() => {
                if (edit && typeof edit !== 'string') {
                  send({ decision: 'edit', edited_tool: edit.tool, edited_args: edit.args, reason: reason.trim() || null })
                }
              }}
            >
              Approve edited action
            </Button>
          )}
          {mode === 'reject' && (
            <Button
              size="sm"
              variant="destructive"
              disabled={locked || reason.trim() === ''}
              onClick={() => send({ decision: 'reject', reason: reason.trim() })}
            >
              Reject with reason
            </Button>
          )}
          {mode !== 'idle' && !submitted && (
            <Button size="sm" variant="ghost" onClick={() => setMode('idle')}>
              Back
            </Button>
          )}
          {msg && <span className="text-xs">{msg}</span>}
        </div>
      )}
      {decided && msg && <div className="text-xs">{msg}</div>}
      <details>
        <summary className="text-muted-foreground cursor-pointer text-xs">raw request</summary>
        <JsonBlock value={r} />
      </details>
    </div>
  )
}
