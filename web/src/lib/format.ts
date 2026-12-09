// Display helpers. No state, no I/O.

import type { Event, RunStatus } from './events.ts'
import { tsMicros } from './fold.ts'
import type { RunState } from './state.ts'

export function usd(n: number): string {
  if (n === 0) return '$0'
  if (n < 0.01) return `$${n.toFixed(5)}`
  return `$${n.toFixed(4)}`
}

export function tokens(n: number): string {
  return n >= 10_000 ? `${(n / 1000).toFixed(1)}k` : n.toLocaleString('en-US')
}

export function pct(p: number, digits = 0): string {
  return `${(p * 100).toFixed(digits)}%`
}

export function duration(seconds: number): string {
  const s = Math.max(0, Math.round(seconds))
  const m = Math.floor(s / 60)
  return m > 0 ? `${m}m ${String(s % 60).padStart(2, '0')}s` : `${s}s`
}

export function countdown(ms: number): string {
  const s = Math.max(0, Math.ceil(ms / 1000))
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

export function clock(ts: string): string {
  return ts.slice(11, 19)
}

export function json(v: unknown): string {
  return JSON.stringify(v, null, 2)
}

/** Compact `k=v` list for args, e.g. `ns=demo name=api`. */
export function argsInline(args: Record<string, unknown>): string {
  return Object.entries(args)
    .map(([k, v]) => `${k}=${typeof v === 'string' ? v : JSON.stringify(v)}`)
    .join(' ')
}

export function shortId(id: string, keep = 8): string {
  return id.length > keep + 4 ? `…${id.slice(-keep)}` : id
}

/** Agent wall clock used, excluding operator waits (run-state.md "Derived values"). */
export function wallClockUsed(s: RunState, nowMs: number): number {
  const endMs = s.finished_at ? tsMicros(s.finished_at) / 1000 : nowMs
  const startMs = tsMicros(s.started_at) / 1000
  const openWaitMs = s.waiting_since ? Math.max(0, endMs - tsMicros(s.waiting_since) / 1000) : 0
  return Math.max(0, (endMs - startMs - openWaitMs) / 1000 - s.waiting_s)
}

export type Tone = 'good' | 'bad' | 'warn' | 'info' | 'muted'

export function statusTone(status: RunStatus | string): Tone {
  switch (status) {
    case 'resolved':
    case 'completed':
    case 'supported':
    case 'allow':
    case 'healthy':
    case 'approve':
    case 'live':
      return 'good'
    case 'failed':
    case 'escalated':
    case 'budget_exceeded':
    case 'cancelled':
    case 'refuted':
    case 'deny':
    case 'dead':
    case 'reject':
    case 'closed':
      return 'bad'
    case 'waiting_approval':
    case 'waiting_input':
    case 'paused':
    case 'awaiting_approval':
    case 'degraded':
    case 'circuit_open':
    case 'simulated_outage':
    case 'inconclusive':
    case 'reconnecting':
    case 'edit':
      return 'warn'
    case 'running':
    case 'connecting':
      return 'info'
    default:
      return 'muted'
  }
}

export const TONE_CLASS: Record<Tone, string> = {
  good: 'bg-emerald-100 text-emerald-900 border-emerald-200',
  bad: 'bg-red-100 text-red-900 border-red-200',
  warn: 'bg-amber-100 text-amber-900 border-amber-200',
  info: 'bg-sky-100 text-sky-900 border-sky-200',
  muted: 'bg-muted text-muted-foreground border-border',
}

/** Scroll to the element for `seq`, or the closest earlier anchored event, and flash it. */
export function scrollToSeq(seq: number): void {
  for (let s = seq; s > 0; s--) {
    const el = document.getElementById(`ev-${s}`)
    if (!el) continue
    el.scrollIntoView({ behavior: 'smooth', block: 'center' })
    el.classList.add('seq-flash')
    setTimeout(() => el.classList.remove('seq-flash'), 1600)
    return
  }
}

/** Events grouped by step: group 0 holds everything before the first `step.started`. */
export interface StepGroup {
  step: number
  events: Event[]
}

export function groupBySteps(events: readonly Event[]): StepGroup[] {
  const groups: StepGroup[] = [{ step: 0, events: [] }]
  for (const e of events) {
    if (e.type === 'step.started') groups.push({ step: e.payload.step, events: [] })
    groups[groups.length - 1].events.push(e)
  }
  return groups[0].events.length === 0 ? groups.slice(1) : groups
}

/** Every event that belongs to one tool call, keyed by tool_call_id. Judge calls attach to
 *  the tool call whose events precede them (log spans, injection, evidence support). */
export function eventsByToolCall(events: readonly Event[]): Map<string, Event[]> {
  const out = new Map<string, Event[]>()
  let lastCall: string | null = null
  for (const e of events) {
    let id: string | null = null
    if ('tool_call_id' in e.payload && typeof e.payload.tool_call_id === 'string') {
      id = e.payload.tool_call_id
    }
    if (e.type === 'plan.updated') id = null // shown inline, not inside the call
    if (e.type === 'step.started') lastCall = null
    if (id === null && e.type === 'llm.called' && e.payload.role === 'judge' && lastCall) {
      id = lastCall
    }
    if (id === null) continue
    if (e.type !== 'llm.called') lastCall = id
    out.set(id, [...(out.get(id) ?? []), e])
  }
  return out
}
