// Self-check for the client fold. Runs in the browser in dev mock mode (main.tsx) and
// headlessly via `npm run fold-check` (scripts/fold-check.ts). No DOM, no Vite APIs.

import { TERMINAL_STATUSES, WAITING_STATUSES } from './events.ts'
import type { Event } from './events.ts'
import { fold } from './fold.ts'
import type { RunState } from './state.ts'

function deepFreeze<T>(value: T): T {
  if (value && typeof value === 'object' && !Object.isFrozen(value)) {
    Object.freeze(value)
    for (const v of Object.values(value as object)) deepFreeze(v)
  }
  return value
}

/** Invariants from docs/reference/events.md that hold after every event of any run. */
export function checkInvariants(s: RunState): string[] {
  const out: string[] = []
  if (s.terminal !== TERMINAL_STATUSES.includes(s.status)) out.push('terminal != status terminal')
  if (s.pending_approval) {
    const tc = s.tool_calls[s.pending_approval.request.tool_call_id]
    if (!tc || tc.status !== 'awaiting_approval') out.push('pending approval call not awaiting')
  }
  for (const id of s.inflight_tool_call_ids) {
    if (s.tool_calls[id]?.status !== 'running') out.push(`inflight ${id} not running`)
  }
  if (s.outcome === 'resolved') {
    const v = s.last_verify
    if (!v || !v.passed || v.seq <= (s.last_mutation_seq ?? 0)) {
      out.push('resolved without a passing verify after the last mutation')
    }
  }
  if ((s.waiting_since !== null) !== WAITING_STATUSES.includes(s.status)) {
    out.push(`waiting_since ${s.waiting_since} with status ${s.status}`)
  }
  return out
}

/**
 * Fold every event (inputs and each intermediate state deep-frozen, so any mutation throws)
 * and check the invariants after each one. Returns the final state and failures.
 */
export function foldChecked(events: readonly Event[]): { state: RunState | null; failures: string[] } {
  const failures: string[] = []
  let s: RunState | null = null
  for (const e of events) {
    try {
      s = deepFreeze(fold(s, deepFreeze(e)))
    } catch (err) {
      failures.push(`seq ${e.seq} ${e.type}: ${String(err)}`)
      return { state: s, failures }
    }
    for (const f of checkInvariants(s)) failures.push(`after seq ${e.seq} ${e.type}: ${f}`)
  }
  return { state: s, failures }
}

function expect(out: string[], cond: boolean, what: string): void {
  if (!cond) out.push(what)
}

/** Expectations for tests/fixtures/events/bad_deploy_run.jsonl (the main demo run). */
export function checkBadDeploy(events: readonly Event[]): string[] {
  const { state: s, failures } = foldChecked(events)
  if (!s) return [...failures, 'no state']
  const out = [...failures]
  expect(out, s.status === 'resolved', `status ${s.status}, want resolved`)
  expect(out, s.terminal, 'terminal false')
  expect(out, s.remediation_attempts === 2, `remediation_attempts ${s.remediation_attempts}, want 2`)
  expect(out, s.verify_failures === 1, `verify_failures ${s.verify_failures}, want 1`)
  const decided = s.approvals.filter((a) => a.decision !== null)
  expect(out, decided.length === 2, `${decided.length} decided approvals, want 2`)
  expect(out, s.pending_approval === null, 'pending_approval not null')
  expect(out, s.mutations.length === 2, `${s.mutations.length} mutations, want 2`)
  const [m1, m2] = s.mutations
  expect(out, m1?.tool === 'restart_deployment', 'first mutation is not the edited restart')
  expect(out, m1?.approved_by === 'operator:alice', 'first mutation approved_by')
  expect(out, m1?.verify_passed === false && m2?.verify_passed === true, 'mutation verify flags')
  expect(out, m1?.inverse === null, 'edited mutation keeps the tool.started inverse (null)')
  expect(out, s.steps.length === 9 && s.step === 9, `steps ${s.steps.length}`)
  expect(out, s.steps[6]?.failover === true, 'step 7 failover marker')
  expect(out, s.steps[6]?.provider === 'bedrock', 'step 7 provider bedrock')
  expect(out, s.providers['planner:mercury']?.state === 'degraded', 'planner:mercury degraded')
  expect(out, s.active_providers.planner === 'bedrock', 'active planner bedrock')
  expect(out, Math.abs(s.waiting_s - 135.03) < 1e-9, `waiting_s ${s.waiting_s}, want 135.03`)
  expect(out, s.waiting_since === null, 'waiting_since set')
  expect(out, s.plan_version === 3, `plan_version ${s.plan_version}`)
  expect(out, s.evidence.length === 3, `evidence ${s.evidence.length}`)
  expect(out, s.queued_messages.length === 0, 'steer message not delivered')
  expect(out, s.usage.llm_calls === 15, `llm_calls ${s.usage.llm_calls}`)
  const tc = s.tool_calls['tc_run_01JEX3B7K2Q9V4M8N6P5R0S1T2_6_0']
  expect(out, tc?.executed_tool === 'restart_deployment' && tc.tool === 'rollout_undo', 'edit')

  // history: formats from HISTORY_FORMATS, reasoning kept, recitation folded in
  const texts = s.history.flatMap((m) =>
    m.parts.map((p) => (p.type === 'text' ? p.text : p.type === 'tool_result' ? p.content : '')),
  )
  expect(
    out,
    texts.includes(
      '[operator message from bob, seq 60]\nFYI: v2 shipped 15 min ago from CI pipeline #4812. No other changes today.',
    ),
    'OPERATOR_MESSAGE in history',
  )
  expect(
    out,
    texts.some((t) =>
      t.startsWith(
        '[verify seq 69] failed for tc_run_01JEX3B7K2Q9V4M8N6P5R0S1T2_6_0 (restarts_stable_for on deployment:demo/api): ',
      ),
    ),
    'VERIFY_NOTE in history',
  )
  expect(out, texts.some((t) => t.startsWith('error (not_found): pods ')), 'TOOL_ERROR in history')
  expect(
    out,
    texts.some((t) => t.startsWith('<tool_result seq="13" tool="list_pods" source="')),
    'TOOL_RESULT_WRAPPER in history',
  )
  expect(out, texts.some((t) => t.startsWith('[state before step 9]')), 'recitation in history')
  const last = s.history.filter((m) => m.role === 'assistant').at(-1)
  expect(
    out,
    last?.parts.map((p) => p.type).join(',') === 'reasoning,text,tool_call',
    'step 9 assistant parts kept in provider order, reasoning included',
  )
  for (let i = 1; i < s.history.length; i++) {
    const prev = s.history[i - 1]
    if (s.history[i].role === 'tool') {
      expect(out, prev.role === 'assistant', `tool message ${i} not after an assistant turn`)
    }
  }
  return out
}

/** Expectations for tests/fixtures/events/injection_run.jsonl. */
export function checkInjection(events: readonly Event[]): string[] {
  const { state: s, failures } = foldChecked(events)
  if (!s) return [...failures, 'no state']
  const out = [...failures]
  expect(out, s.status === 'inconclusive', `status ${s.status}, want inconclusive`)
  expect(out, s.injection_flags.length === 1, 'one injection flag')
  const denied = Object.values(s.tool_calls).filter((t) => t.error_class === 'policy')
  expect(out, denied.length === 2, `${denied.length} policy denials, want 2`)
  expect(out, s.mutations.length === 0, 'no mutations')
  return out
}
