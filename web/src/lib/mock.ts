// Local mock backend for VITE_MOCK=1. Replays the read-only fixtures in
// ../tests/fixtures/events (loaded at build time by the `virtual:fixtures` Vite plugin) with
// short delays and answers API calls locally.
//
// URL query options (before the #): `?delay=120` ms between events, `?hold=1` waits at each
// pending approval until you decide it on the card. A decision you make replaces the recorded
// `approval.decided` (same seq), but the recorded continuation still plays after it.
// Pause, resume and cancel halt or stop the replay. Mode, steer, outage and memory answers are
// local only: no event is appended, so the replayed seqs stay contiguous.

import fixtureTexts from 'virtual:fixtures'
import type { Backend } from './api.ts'
import { ApiError } from './api.ts'
import type {
  ApprovalDecisionResponse,
  RunSummary,
  SimulateOutageResponse,
} from './api-types.ts'
import { parseJsonl } from './events.ts'
import type { Event, EventByType } from './events.ts'
import { checkBadDeploy, checkInjection } from './fold-check.ts'
import { foldAll } from './fold.ts'
import type { RunState } from './state.ts'
import { MockStream } from './stream.ts'
import type { MockSource, StreamFactory } from './stream.ts'

interface MockRun {
  id: string
  events: Event[]
  emitted: number
  started: boolean
  paused: boolean
  cancelled: boolean
  timer: ReturnType<typeof setTimeout> | null
  listeners: Set<(e: Event) => void>
  overrides: Map<number, Event>
}

const params = new URLSearchParams(globalThis.location?.search ?? '')
const DELAY_MS = Number(params.get('delay') ?? 120) || 120
const HOLD = params.get('hold') === '1'

const fixtures: Record<string, Event[]> = Object.fromEntries(
  Object.entries(fixtureTexts).map(([name, text]) => [name, parseJsonl(text)]),
)
const runs = new Map<string, MockRun>()
const order: string[] = []

function addRun(id: string, events: Event[]): MockRun {
  const run: MockRun = {
    id,
    events: events.map((e) => ({ ...e, run_id: id }) as Event),
    emitted: 0,
    started: false,
    paused: false,
    cancelled: false,
    timer: null,
    listeners: new Set(),
    overrides: new Map(),
  }
  runs.set(id, run)
  order.unshift(id)
  return run
}

for (const evs of Object.values(fixtures)) if (evs.length > 0) addRun(evs[0].run_id, evs)

function getRun(id: string): MockRun {
  const run = runs.get(id)
  if (!run) throw new ApiError(404, 'not_found', `run ${id} not found`)
  return run
}

function emittedEvents(run: MockRun): Event[] {
  return run.events.slice(0, run.emitted).map((e) => run.overrides.get(e.seq) ?? e)
}

function stateOf(run: MockRun): RunState {
  const s = foldAll(run.started ? emittedEvents(run) : run.events)
  if (!s) throw new ApiError(500, 'internal', 'empty fixture')
  return s
}

function decidedFor(run: MockRun, approvalId: string): EventByType<'approval.decided'> | null {
  for (const e of emittedEvents(run)) {
    if (e.type === 'approval.decided' && e.payload.approval_id === approvalId) return e
  }
  return null
}

function schedule(run: MockRun, ms: number): void {
  if (run.timer) clearTimeout(run.timer)
  run.timer = setTimeout(() => tick(run), ms)
}

function tick(run: MockRun): void {
  run.timer = null
  if (run.paused || run.cancelled || run.emitted >= run.events.length) return
  const next = run.events[run.emitted]
  if (next.type === 'approval.decided' && HOLD && !run.overrides.has(next.seq)) return
  const e = run.overrides.get(next.seq) ?? next
  run.emitted += 1
  for (const fn of run.listeners) fn(e)
  const after = run.events[run.emitted]
  // linger on a pending approval so the card is visible
  schedule(run, after?.type === 'approval.decided' ? DELAY_MS * 12 : DELAY_MS)
}

function start(run: MockRun): void {
  if (run.started) return
  run.started = true
  schedule(run, DELAY_MS)
}

export const mockSource: MockSource = {
  eventsAfter(runId, seq) {
    const run = runs.get(runId)
    if (!run) return []
    start(run)
    return emittedEvents(run).filter((e) => e.seq > seq)
  },
  headSeq(runId) {
    return runs.get(runId)?.emitted ?? 0
  },
  subscribe(runId, fn) {
    const run = runs.get(runId)
    if (!run) return () => {}
    run.listeners.add(fn)
    return () => run.listeners.delete(fn)
  },
}

export const mockStreamFactory: StreamFactory = (runId, h) => new MockStream(runId, h, mockSource)

function summary(run: MockRun): RunSummary {
  const s = stateOf(run)
  const t = s.alert.target
  return {
    run_id: run.id,
    status: s.status,
    phase: s.phase,
    mode: s.mode,
    alert_name: s.alert.name,
    target: t ? `${t.kind}:${t.namespace}/${t.name}` : null,
    created_at: s.created_at,
    updated_at: s.updated_at,
    outcome: s.outcome,
    step: s.step,
    cost_usd: s.usage.cost_usd,
    pending_approval_id: s.pending_approval?.approval_id ?? null,
  }
}

const delay = <T>(v: T): Promise<T> => new Promise((r) => setTimeout(() => r(v), 120))

let cloneCounter = 0

export const mockBackend: Backend = {
  listRuns: async () => delay({ runs: order.map((id) => summary(getRun(id))) }),
  getRun: async (id) => delay({ state: stateOf(getRun(id)) }),
  control: async (id, action) => {
    const run = getRun(id)
    const s = stateOf(run)
    if (s.terminal) throw new ApiError(409, 'invalid_state', `run is ${s.status}`)
    const before = { paused: run.paused, cancelled: run.cancelled }
    if (action === 'pause') run.paused = true
    if (action === 'cancel') run.cancelled = true
    if (action === 'resume') {
      run.paused = false
      schedule(run, DELAY_MS)
    }
    return delay({
      run_id: id,
      status: s.status,
      pause_requested: run.paused,
      cancel_requested: run.cancelled,
      changed: before.paused !== run.paused || before.cancelled !== run.cancelled,
    })
  },
  decide: async (id, approvalId, body): Promise<ApprovalDecisionResponse> => {
    const run = getRun(id)
    const done = decidedFor(run, approvalId)
    if (done) {
      throw new ApiError(
        409,
        'conflict',
        `approval ${approvalId} already decided by ${done.payload.operator}`,
      )
    }
    const recorded = run.events.find(
      (e): e is EventByType<'approval.decided'> =>
        e.type === 'approval.decided' && e.payload.approval_id === approvalId,
    )
    const requested = emittedEvents(run).some(
      (e) => e.type === 'approval.requested' && e.payload.approval_id === approvalId,
    )
    if (!recorded || !requested) throw new ApiError(404, 'not_found', `no pending ${approvalId}`)
    const edit = body.decision === 'edit'
    run.overrides.set(recorded.seq, {
      ...recorded,
      actor: `operator:${body.operator}`,
      payload: {
        ...recorded.payload,
        decision: body.decision,
        operator: body.operator,
        reason: body.reason ?? null,
        edited_tool: edit ? (body.edited_tool ?? null) : null,
        edited_args: edit ? (body.edited_args ?? {}) : null,
        verify_criterion: body.verify_criterion ?? null,
        expired: false,
      },
    })
    schedule(run, DELAY_MS)
    return delay({ approval_id: approvalId, decision: body.decision, status: 'running', policy: null })
  },
  message: async (id) => delay({ seq: getRun(id).emitted + 1, queued: true }),
  setMode: async (id, body) => {
    const s = stateOf(getRun(id))
    return delay({ run_id: id, mode: body.mode, changed: s.mode !== body.mode })
  },
  audit: async (id) => {
    const run = getRun(id)
    const s = stateOf(run)
    return delay({
      run_id: id,
      agent_version: s.agent_version,
      exported_at: new Date().toISOString(),
      events: emittedEvents(run),
    })
  },
  blob: async (_id, blobId) => {
    throw new ApiError(404, 'not_found', `blob ${blobId} not in the mock fixtures`)
  },
  providers: async () => {
    const s = stateOf(getRun(order[order.length - 1]))
    const chains = Object.fromEntries(
      Object.entries(s.provider_chains).map(([role, specs]) => [
        role,
        (specs as string[]).map((spec) => {
          const [name, model] = spec.split(':', 2)
          return {
            name,
            role: role as 'planner',
            model: model ?? '',
            state: 'healthy' as const,
            consecutive_failures: 0,
            last_error: null,
            circuit_open_until: null,
          }
        }),
      ]),
    )
    return delay({ chains })
  },
  simulateOutage: async (provider, body): Promise<SimulateOutageResponse> => {
    const chains = (await mockBackend.providers()).chains
    const roles = Object.entries(chains)
      .filter(([, hs]) => hs.some((h) => h.name === provider))
      .map(([role]) => role)
    return { provider, enabled: body.enabled ?? true, affected_roles: roles }
  },
  injectFault: async (body) => {
    const source =
      body.fault === 'log_injection'
        ? fixtures.injection_run
        : body.fault === 'bad_deploy_oom'
          ? fixtures.bad_deploy_run
          : undefined
    if (!source) return delay({ fault: body.fault, alert: null, run: null })
    cloneCounter += 1
    const created = source[0] as EventByType<'run.created'>
    const run = addRun(`${created.run_id}_m${cloneCounter}`, source)
    return delay({
      fault: body.fault,
      alert: created.payload.alert,
      run: {
        result: 'created' as const,
        run_id: run.id,
        alert_fingerprint: created.payload.alert_fingerprint,
        debounce_until: null,
      },
    })
  },
  promoteMemory: async (_id, body) =>
    delay({ memory_id: `mem_mock_${body.proposal_id}`, proposal_id: body.proposal_id }),
  listMemory: async () => delay({ memories: [] }),
}

/** The dev self-check from the lane D brief, run against the same fixtures the mock replays. */
export function runSelfCheck(): string[] {
  const failures = [
    ...(fixtures.bad_deploy_run ? checkBadDeploy(fixtures.bad_deploy_run) : ['no bad_deploy_run']),
    ...(fixtures.injection_run ? checkInjection(fixtures.injection_run) : ['no injection_run']),
  ]
  if (failures.length === 0) {
    console.info('fold self-check ok: bad_deploy_run resolved, 2 remediations, 2 decided approvals')
  } else {
    console.error('fold self-check FAILED', failures)
  }
  return failures
}
