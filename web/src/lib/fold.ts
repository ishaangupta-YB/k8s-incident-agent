// Client reducer: events -> RunState. Spec: docs/reference/events.md "Fold semantics".
// Same shape and rules as the server fold (app/fold.py). Pure: every handler returns new
// objects and never mutates its input (invariant 2). No DOM, no Vite: runs under plain Node.

import {
  HISTORY_FORMATS,
  TERMINAL_STATUSES,
  TOOL_RESULT_WRAPPER,
  WAITING_STATUSES,
  pyFormat,
  targetKey,
} from './events.ts'
import type { Event, EventByType, Message, Part, ProviderState, Usage } from './events.ts'
import type {
  MutationRecord,
  ProviderUsage,
  RunState,
  StepRecord,
  ToolCallRecord,
  UsageTotals,
} from './state.ts'

// --- helpers -----------------------------------------------------------------------------------

/** UTC ISO 8601 (`...Z`, up to 6 fractional digits) to integer microseconds since the epoch. */
export function tsMicros(ts: string): number {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,6}))?Z$/.exec(ts)
  if (!m) throw new Error(`bad timestamp ${ts}`)
  const ms = Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6])
  return ms * 1000 + Number((m[7] ?? '').padEnd(6, '0'))
}

/** `(b - a).total_seconds()` in Python: exact microseconds, one division. */
export function secondsBetween(a: string, b: string): number {
  return (tsMicros(b) - tsMicros(a)) / 1e6
}

const ZERO_USAGE: Usage = {
  input_tokens: 0,
  output_tokens: 0,
  cached_tokens: 0,
  reasoning_tokens: 0,
  cache_write_tokens: 0,
}

const ZERO_PROVIDER_USAGE: ProviderUsage = {
  calls: 0,
  input_tokens: 0,
  output_tokens: 0,
  cached_tokens: 0,
  reasoning_tokens: 0,
  cost_usd: 0,
  latency_ms: 0,
}

function addUsage(a: Usage, b: Usage): Usage {
  return {
    input_tokens: a.input_tokens + b.input_tokens,
    output_tokens: a.output_tokens + b.output_tokens,
    cached_tokens: a.cached_tokens + b.cached_tokens,
    reasoning_tokens: a.reasoning_tokens + b.reasoning_tokens,
    cache_write_tokens: a.cache_write_tokens + b.cache_write_tokens,
  }
}

function addProviderUsage(
  a: ProviderUsage | undefined,
  u: Usage,
  cost: number,
  latency: number,
): ProviderUsage {
  const base = a ?? ZERO_PROVIDER_USAGE
  return {
    calls: base.calls + 1,
    input_tokens: base.input_tokens + u.input_tokens,
    output_tokens: base.output_tokens + u.output_tokens,
    cached_tokens: base.cached_tokens + u.cached_tokens,
    reasoning_tokens: base.reasoning_tokens + u.reasoning_tokens,
    cost_usd: base.cost_usd + cost,
    latency_ms: base.latency_ms + latency,
  }
}

function updateToolCall(
  s: RunState,
  id: string,
  patch: Partial<ToolCallRecord>,
): Record<string, ToolCallRecord> {
  const rec = s.tool_calls[id]
  if (!rec) return s.tool_calls
  return { ...s.tool_calls, [id]: { ...rec, ...patch } }
}

function updateMutation(
  s: RunState,
  toolCallId: string,
  patch: Partial<MutationRecord>,
): MutationRecord[] {
  return s.mutations.map((m) => (m.tool_call_id === toolCallId ? { ...m, ...patch } : m))
}

function userText(text: string): Message {
  return { role: 'user', parts: [{ type: 'text', text }] }
}

/** Tool results are grouped per assistant turn (events.md "Tool results in history"). */
function appendToolResult(history: Message[], part: Part): Message[] {
  const last = history[history.length - 1]
  if (last && last.role === 'tool') {
    return [...history.slice(0, -1), { role: 'tool', parts: [...last.parts, part] }]
  }
  return [...history, { role: 'tool', parts: [part] }]
}

function isTerminal(status: string): boolean {
  return (TERMINAL_STATUSES as readonly string[]).includes(status)
}

// --- initial state -----------------------------------------------------------------------------

export function initialState(e: EventByType<'run.created'>): RunState {
  const p = e.payload
  return {
    schema_version: 1,
    run_id: e.run_id,
    seq: e.seq,
    created_at: e.ts,
    updated_at: e.ts,
    agent_version: p.agent_version,
    backend: p.backend,
    status: 'running',
    phase: 'investigate',
    mode: p.mode,
    terminal: false,
    status_reason: null,
    retryable: false,
    pause_requested: false,
    cancel_requested: false,
    waiting_since: null,
    waiting_s: 0,
    alert: p.alert,
    alert_fingerprint: p.alert_fingerprint,
    triage: null,
    budgets: p.budgets,
    provider_chains: p.provider_chains,
    step: 0,
    steps: [],
    hypotheses: [],
    plan_version: 0,
    history: [],
    queued_messages: [],
    tool_calls: {},
    inflight_tool_call_ids: [],
    pending_approval: null,
    approvals: [],
    mutations: [],
    last_mutation_seq: null,
    last_verify: null,
    remediation_attempts: 0,
    verify_failures: 0,
    evidence: [],
    injection_flags: [],
    usage: {
      llm_calls: 0,
      input_tokens: 0,
      output_tokens: 0,
      cached_tokens: 0,
      reasoning_tokens: 0,
      cache_write_tokens: 0,
      cost_usd: 0,
      by_provider: {},
      by_role: {},
    },
    budget_warnings: [],
    providers: {},
    active_providers: {},
    loop_trips: 0,
    context: { compactions: 0, last_tokens_before: null, last_tokens_after: null, last_layers: {} },
    pending_question: null,
    recalled_memories: [],
    memory_proposals: [],
    promoted_memory_ids: [],
    outcome: null,
    report: null,
    started_at: e.ts,
    finished_at: null,
  }
}

// --- per-event rules (one row of the events.md table each) -------------------------------------

function onLLMCalled(s: RunState, e: EventByType<'llm.called'>): RunState {
  const p = e.payload
  const u = p.usage
  const usage: UsageTotals = {
    llm_calls: s.usage.llm_calls + 1,
    input_tokens: s.usage.input_tokens + u.input_tokens,
    output_tokens: s.usage.output_tokens + u.output_tokens,
    cached_tokens: s.usage.cached_tokens + u.cached_tokens,
    reasoning_tokens: s.usage.reasoning_tokens + u.reasoning_tokens,
    cache_write_tokens: s.usage.cache_write_tokens + u.cache_write_tokens,
    cost_usd: s.usage.cost_usd + p.cost_usd,
    by_provider: {
      ...s.usage.by_provider,
      [p.provider]: addProviderUsage(s.usage.by_provider[p.provider], u, p.cost_usd, p.latency_ms),
    },
    by_role: {
      ...s.usage.by_role,
      [p.role]: addProviderUsage(s.usage.by_role[p.role], u, p.cost_usd, p.latency_ms),
    },
  }
  const steps: StepRecord[] = s.steps.map((r) =>
    r.step !== p.step
      ? r
      : {
          ...r,
          usage: addUsage(r.usage, u),
          cost_usd: r.cost_usd + p.cost_usd,
          latency_ms: r.latency_ms + p.latency_ms,
          ...(p.role === 'planner' ? { provider: p.provider, model: p.model } : {}),
        },
  )
  const key = `${p.role}:${p.provider}`
  let next: RunState = {
    ...s,
    usage,
    steps,
    providers: {
      ...s.providers,
      [key]: {
        role: p.role,
        provider: p.provider,
        model: p.model,
        state: 'healthy',
        last_error: null,
        last_seq: e.seq,
      },
    },
    active_providers: { ...s.active_providers, [p.role]: p.provider },
  }
  if (Object.keys(p.context_layers).length > 0) {
    next = { ...next, context: { ...next.context, last_layers: { ...p.context_layers } } }
  }
  if (p.role !== 'planner') return next

  let history = next.history
  let queued = next.queued_messages
  // (1) deliver queued operator messages, in the order given
  for (const seq of p.delivered_message_seqs) {
    const q = queued.find((m) => m.seq === seq)
    if (!q) continue
    queued = queued.filter((m) => m.seq !== seq)
    const text = q.answers_tool_call_id
      ? pyFormat(HISTORY_FORMATS.OPERATOR_ANSWER, {
          operator: q.operator,
          tool_call_id: q.answers_tool_call_id,
          seq: q.seq,
          text: q.text,
        })
      : pyFormat(HISTORY_FORMATS.OPERATOR_MESSAGE, { operator: q.operator, seq: q.seq, text: q.text })
    history = [...history, userText(text)]
  }
  // (2) the recitation the model saw (ADR-016)
  if (p.recitation) history = [...history, userText(p.recitation)]
  // (3) the assistant turn: provider parts verbatim, else text + tool calls (ADR-013)
  let parts: Part[]
  if (p.parts.length > 0) parts = [...p.parts]
  else parts = [...(p.text ? [{ type: 'text' as const, text: p.text }] : []), ...p.tool_calls]
  if (parts.length > 0) history = [...history, { role: 'assistant', parts }]
  return { ...next, history, queued_messages: queued }
}

function onLLMFailover(s: RunState, e: EventByType<'llm.failover'>): RunState {
  const p = e.payload
  const key = `${p.role}:${p.from_provider}`
  const state: ProviderState =
    p.reason === 'dead'
      ? 'dead'
      : p.reason === 'circuit_open'
        ? 'circuit_open'
        : p.reason === 'simulated_outage'
          ? 'simulated_outage'
          : 'degraded'
  const prev = s.providers[key]
  const providers = {
    ...s.providers,
    [key]: prev
      ? { ...prev, state, last_error: p.message }
      : {
          role: p.role,
          provider: p.from_provider,
          model: null,
          state,
          last_error: p.message,
          last_seq: null,
        },
  }
  const steps =
    p.role === 'planner'
      ? s.steps.map((r) => (r.step === s.step ? { ...r, failover: true } : r))
      : s.steps
  return { ...s, providers, steps }
}

function onToolStarted(s: RunState, e: EventByType<'tool.started'>): RunState {
  const p = e.payload
  const tool_calls = updateToolCall(s, p.tool_call_id, {
    status: 'running',
    executed_tool: p.tool,
    executed_args: p.args,
    idem_key: p.idem_key,
    attempts: p.attempt,
  })
  const inflight = s.inflight_tool_call_ids.includes(p.tool_call_id)
    ? s.inflight_tool_call_ids
    : [...s.inflight_tool_call_ids, p.tool_call_id]
  if (!p.mutating) return { ...s, tool_calls, inflight_tool_call_ids: inflight }

  let mutations = s.mutations
  if (!mutations.some((m) => m.tool_call_id === p.tool_call_id)) {
    const approval = s.approvals.find((a) => a.approval_id === p.approval_id && a.decision)
    mutations = [
      ...mutations,
      {
        tool_call_id: p.tool_call_id,
        tool: p.tool,
        args: p.args,
        idem_key: p.idem_key,
        target: p.target_before?.target ?? p.dry_run?.targets[0] ?? null,
        approval_id: p.approval_id,
        approved_by: approval?.decision ? `operator:${approval.decision.operator}` : null,
        status: 'started',
        started_seq: e.seq,
        finished_seq: null,
        reconciled: false,
        inverse: p.inverse,
        verify_criterion: p.verify_criterion,
        verify_passed: null,
      },
    ]
  }
  return {
    ...s,
    tool_calls,
    inflight_tool_call_ids: inflight,
    mutations,
    last_mutation_seq: e.seq,
  }
}

function onToolCompleted(s: RunState, e: EventByType<'tool.completed'>): RunState {
  const p = e.payload
  const id = p.tool_call_id
  let next: RunState = {
    ...s,
    tool_calls: updateToolCall(s, id, {
      status: 'completed',
      result_seq: e.seq,
      blob_id: p.blob_id,
      truncated: p.truncated,
      reconciled: p.reconciled,
    }),
    inflight_tool_call_ids: s.inflight_tool_call_ids.filter((x) => x !== id),
    mutations: updateMutation(s, id, {
      status: 'applied',
      finished_seq: e.seq,
      reconciled: p.reconciled,
    }),
    history: appendToolResult(s.history, {
      type: 'tool_result',
      call_id: id,
      content: pyFormat(TOOL_RESULT_WRAPPER, {
        seq: e.seq,
        tool: p.tool,
        source: p.source,
        trust: p.trust,
        content: p.content,
      }),
      is_error: false,
    }),
  }
  if (p.tool === 'request_operator_input') {
    const q = s.tool_calls[id]?.args.question
    next = {
      ...next,
      pending_question: { tool_call_id: id, question: String(q ?? ''), asked_seq: e.seq },
    }
  }
  return next
}

function onContextCompacted(s: RunState, e: EventByType<'context.compacted'>): RunState {
  const p = e.payload
  // (1) stub out tool results
  let history: Message[] = s.history.map((m) =>
    m.role !== 'tool'
      ? m
      : {
          ...m,
          parts: m.parts.map((part) =>
            part.type === 'tool_result' && part.call_id in p.stubs
              ? { ...part, content: p.stubs[part.call_id] }
              : part,
          ),
        },
  )
  // (2) summarise the oldest messages into one
  if (p.summarized_messages > 0) {
    const summary = pyFormat(HISTORY_FORMATS.COMPACTION_SUMMARY, {
      seq: e.seq,
      summary: p.summary ?? '',
    })
    history = [userText(summary), ...history.slice(p.summarized_messages)]
  }
  // a quarantine stub (ADR-023) of results the model has not seen yet keeps reasoning:
  // earlier turns are unchanged (mirrors _only_unseen_results in app/fold.py)
  if (p.summarized_messages === 0 && onlyUnseenResults(s.history, p.stubs)) {
    return { ...s, history, context: compactionStats(s, p) }
  }
  // (3) drop reasoning parts (ADR-013) and assistant messages left empty
  history = history
    .map((m) =>
      m.role === 'assistant' ? { ...m, parts: m.parts.filter((x) => x.type !== 'reasoning') } : m,
    )
    .filter((m) => !(m.role === 'assistant' && m.parts.length === 0))
  return { ...s, history, context: compactionStats(s, p) }
}

function compactionStats(
  s: RunState,
  p: EventByType<'context.compacted'>['payload'],
): RunState['context'] {
  return {
    ...s.context,
    compactions: s.context.compactions + 1,
    last_tokens_before: p.tokens_before,
    last_tokens_after: p.tokens_after,
  }
}

function onlyUnseenResults(history: Message[], stubs: Record<string, string>): boolean {
  const ids = Object.keys(stubs)
  const last = history[history.length - 1]
  if (ids.length === 0 || last === undefined || last.role !== 'tool') return false
  const newest = new Set(
    last.parts.flatMap((x) => (x.type === 'tool_result' ? [x.call_id] : [])),
  )
  return ids.every((id) => newest.has(id))
}

function apply(s: RunState, e: Event): RunState {
  switch (e.type) {
    case 'run.created':
      return initialState(e)
    case 'run.status_changed': {
      const p = e.payload
      let next: RunState = { ...s, status: p.to_status, status_reason: p.reason }
      if (isTerminal(p.from_status)) {
        next = { ...next, terminal: false, outcome: null, finished_at: null, retryable: false }
      }
      if (p.to_status === 'paused') next = { ...next, pause_requested: false }
      if (p.from_status === 'waiting_input' && p.to_status !== 'waiting_input') {
        next = { ...next, pending_question: null }
      }
      if (WAITING_STATUSES.includes(p.to_status) && next.waiting_since === null) {
        next = { ...next, waiting_since: e.ts }
      }
      if (p.to_status === 'running' && next.waiting_since !== null) {
        next = {
          ...next,
          waiting_s: next.waiting_s + secondsBetween(next.waiting_since, e.ts),
          waiting_since: null,
        }
      }
      return next
    }
    case 'run.phase_changed':
      return { ...s, phase: e.payload.to_phase }
    case 'run.mode_changed':
      return { ...s, mode: e.payload.to_mode }
    case 'run.control_requested': {
      const a = e.payload.action
      if (a === 'pause') return { ...s, pause_requested: true }
      if (a === 'resume') return { ...s, pause_requested: false }
      return { ...s, cancel_requested: true }
    }
    case 'triage.decided': {
      const p = e.payload
      return {
        ...s,
        triage: {
          category: p.category,
          category_probs: p.category_probs,
          severity: p.severity,
          severity_score: p.severity_score,
          severity_probs: p.severity_probs,
          provider: p.provider,
          model: p.model,
          calibrated: p.calibrated,
          seq: e.seq,
        },
      }
    }
    case 'step.started': {
      const p = e.payload
      const rec: StepRecord = {
        step: p.step,
        phase: p.phase,
        started_seq: e.seq,
        provider: null,
        model: null,
        usage: { ...ZERO_USAGE },
        cost_usd: 0,
        latency_ms: 0,
        failover: false,
        tool_call_ids: [],
      }
      return { ...s, step: p.step, phase: p.phase, steps: [...s.steps, rec] }
    }
    case 'llm.called':
      return onLLMCalled(s, e)
    case 'llm.failover':
      return onLLMFailover(s, e)
    case 'plan.updated':
      return { ...s, hypotheses: e.payload.hypotheses, plan_version: s.plan_version + 1 }
    case 'tool.requested': {
      const p = e.payload
      const rec: ToolCallRecord = {
        id: p.tool_call_id,
        step: p.step,
        tool: p.tool,
        args: p.args,
        tier: p.tier,
        mutating: p.mutating,
        status: 'requested',
        requested_seq: e.seq,
        policy: null,
        approval_id: null,
        executed_tool: null,
        executed_args: null,
        idem_key: null,
        attempts: 0,
        result_seq: null,
        error_class: null,
        message: null,
        blob_id: null,
        truncated: false,
        reconciled: false,
      }
      return {
        ...s,
        tool_calls: { ...s.tool_calls, [p.tool_call_id]: rec },
        steps: s.steps.map((r) =>
          r.step === p.step ? { ...r, tool_call_ids: [...r.tool_call_ids, p.tool_call_id] } : r,
        ),
      }
    }
    case 'policy.decided': {
      const p = e.payload
      const approved = p.edited && (p.decision.kind === 'allow' || p.decision.kind === 'approve')
      return {
        ...s,
        tool_calls: updateToolCall(s, p.tool_call_id, {
          policy: p.decision,
          ...(approved ? { status: 'approved' as const } : {}),
        }),
      }
    }
    case 'approval.requested': {
      const p = e.payload
      return {
        ...s,
        pending_approval: {
          approval_id: p.approval_id,
          requested_seq: e.seq,
          request: p,
          decided_seq: null,
          decision: null,
        },
        tool_calls: updateToolCall(s, p.tool_call_id, {
          status: 'awaiting_approval',
          approval_id: p.approval_id,
        }),
      }
    }
    case 'approval.decided': {
      const p = e.payload
      let next = s
      if (s.pending_approval && s.pending_approval.approval_id === p.approval_id) {
        next = {
          ...s,
          approvals: [...s.approvals, { ...s.pending_approval, decision: p, decided_seq: e.seq }],
          pending_approval: null,
        }
      }
      if (p.decision === 'approve') {
        next = { ...next, tool_calls: updateToolCall(next, p.tool_call_id, { status: 'approved' }) }
      }
      return next
    }
    case 'tool.started':
      return onToolStarted(s, e)
    case 'tool.completed':
      return onToolCompleted(s, e)
    case 'tool.failed': {
      const p = e.payload
      const id = p.tool_call_id
      return {
        ...s,
        tool_calls: updateToolCall(s, id, {
          status: 'failed',
          result_seq: e.seq,
          error_class: p.error_class,
          message: p.message,
        }),
        inflight_tool_call_ids: s.inflight_tool_call_ids.filter((x) => x !== id),
        mutations: updateMutation(s, id, { status: 'failed', finished_seq: e.seq }),
        history: appendToolResult(s.history, {
          type: 'tool_result',
          call_id: id,
          content: pyFormat(HISTORY_FORMATS.TOOL_ERROR, {
            error_class: p.error_class,
            message: p.message,
          }),
          is_error: true,
        }),
      }
    }
    case 'evidence.extracted': {
      const p = e.payload
      return {
        ...s,
        evidence: [
          ...s.evidence,
          {
            seq: e.seq,
            source_seq: p.source_seq,
            tool_call_id: p.tool_call_id,
            field: p.field,
            text: p.text,
            start: p.start,
            end: p.end,
            confidence: p.confidence,
            hypothesis_id: p.hypothesis_id,
          },
        ],
      }
    }
    case 'injection.flagged': {
      const p = e.payload
      return {
        ...s,
        injection_flags: [
          ...s.injection_flags,
          {
            seq: e.seq,
            source_seq: p.source_seq,
            tool_call_id: p.tool_call_id,
            probability: p.probability,
            excerpt: p.excerpt,
            provider: p.provider,
            calibrated: p.calibrated,
          },
        ],
      }
    }
    case 'verify.started':
      return s
    case 'verify.result': {
      const p = e.payload
      const note = pyFormat(HISTORY_FORMATS.VERIFY_NOTE, {
        seq: e.seq,
        verdict: p.passed ? 'passed' : 'failed',
        mutation_call_id: p.mutation_call_id,
        criterion_kind: p.criterion.kind,
        target: targetKey(p.target),
        message: p.message,
      })
      return {
        ...s,
        last_verify: {
          criterion: p.criterion,
          target: p.target,
          mutation_call_id: p.mutation_call_id,
          passed: p.passed,
          observed: p.observed,
          message: p.message,
          seq: e.seq,
        },
        remediation_attempts: s.remediation_attempts + 1,
        verify_failures: s.verify_failures + (p.passed ? 0 : 1),
        mutations: updateMutation(s, p.mutation_call_id, { verify_passed: p.passed }),
        history: [...s.history, userText(note)],
      }
    }
    case 'operator.message': {
      const p = e.payload
      const answers =
        p.answers_tool_call_id !== null &&
        s.pending_question?.tool_call_id === p.answers_tool_call_id
      return {
        ...s,
        queued_messages: [
          ...s.queued_messages,
          {
            seq: e.seq,
            text: p.text,
            operator: p.operator,
            ts: e.ts,
            answers_tool_call_id: p.answers_tool_call_id,
          },
        ],
        pending_question: answers ? null : s.pending_question,
      }
    }
    case 'context.compacted':
      return onContextCompacted(s, e)
    case 'budget.warning':
      return s.budget_warnings.includes(e.payload.budget)
        ? s
        : { ...s, budget_warnings: [...s.budget_warnings, e.payload.budget] }
    case 'loop.detected': {
      const p = e.payload
      const nudge =
        p.action === 'nudge'
          ? [
              userText(
                pyFormat(HISTORY_FORMATS.LOOP_NUDGE, {
                  seq: e.seq,
                  reason: p.reason,
                  count: p.count,
                  tool: p.tool ?? '-',
                }),
              ),
            ]
          : []
      return { ...s, loop_trips: s.loop_trips + 1, history: [...s.history, ...nudge] }
    }
    case 'memory.recalled':
      return { ...s, recalled_memories: e.payload.memories }
    case 'memory.proposed': {
      const p = e.payload
      return {
        ...s,
        memory_proposals: [
          ...s.memory_proposals,
          {
            proposal_id: p.proposal_id,
            kind: p.kind,
            scope: p.scope,
            content: p.content,
            ttl_days: p.ttl_days,
            seq: e.seq,
            promoted_memory_id: null,
          },
        ],
      }
    }
    case 'memory.promoted': {
      const p = e.payload
      return {
        ...s,
        promoted_memory_ids: s.promoted_memory_ids.includes(p.memory_id)
          ? s.promoted_memory_ids
          : [...s.promoted_memory_ids, p.memory_id],
        memory_proposals: s.memory_proposals.map((m) =>
          m.proposal_id === p.proposal_id ? { ...m, promoted_memory_id: p.memory_id } : m,
        ),
      }
    }
    case 'run.finished': {
      const p = e.payload
      let next: RunState = {
        ...s,
        status: p.outcome,
        terminal: true,
        outcome: p.outcome,
        report: {
          root_cause: p.root_cause,
          category: p.category,
          confidence: p.confidence,
          summary: p.summary,
          evidence_seqs: p.evidence_seqs,
          actions: p.actions,
          reason: p.reason,
        },
        retryable: p.retryable,
        status_reason: p.reason,
        finished_at: e.ts,
        pause_requested: false,
        cancel_requested: false,
      }
      if (next.waiting_since !== null) {
        next = {
          ...next,
          waiting_s: next.waiting_s + secondsBetween(next.waiting_since, e.ts),
          waiting_since: null,
        }
      }
      return next
    }
  }
}

/** Fold one event. `state` is null only before `run.created`. Never mutates `state`. */
export function fold(state: RunState | null, e: Event): RunState {
  if (e.type === 'run.created') return initialState(e)
  if (state === null) throw new Error(`fold: ${e.type} (seq ${e.seq}) before run.created`)
  if (e.seq !== state.seq + 1) {
    throw new Error(`fold: seq ${e.seq} after ${state.seq}; events must be contiguous`)
  }
  return { ...apply(state, e), seq: e.seq, updated_at: e.ts }
}

export function foldAll(events: readonly Event[]): RunState | null {
  let s: RunState | null = null
  for (const e of events) s = fold(s, e)
  return s
}
