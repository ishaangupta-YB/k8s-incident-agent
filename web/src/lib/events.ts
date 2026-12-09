// TypeScript mirror of app/contracts/{common,llm,tools,events}.py (frozen at p0-contracts).
// Names match the Python models exactly. Enums become string literal unions (erasableSyntaxOnly).
// Every field the server serialises is present (model_dump includes defaults), so optional
// Python fields are `T | null` here, not `?`.
// No DOM and no Vite APIs in this file: scripts/fold-check.ts runs it under plain Node.

type JsonObject = Record<string, unknown>

// --- common.py -------------------------------------------------------------------------------

export type UtcTimestamp = string
export type Actor = string // agent | policy | system | operator:<name>

export type RunMode = 'read_only' | 'review' | 'autonomous'
export const RUN_MODES: readonly RunMode[] = ['read_only', 'review', 'autonomous']
export type RunPhase = 'investigate' | 'propose' | 'execute' | 'verify' | 'report'
export type ActiveStatus = 'running' | 'paused' | 'waiting_approval' | 'waiting_input'
export type Outcome =
  | 'resolved'
  | 'inconclusive'
  | 'escalated'
  | 'failed'
  | 'cancelled'
  | 'budget_exceeded'
export type RunStatus = ActiveStatus | Outcome
export const TERMINAL_STATUSES: readonly RunStatus[] = [
  'resolved',
  'inconclusive',
  'escalated',
  'failed',
  'cancelled',
  'budget_exceeded',
]
export const WAITING_STATUSES: readonly RunStatus[] = ['paused', 'waiting_approval', 'waiting_input']
export type ModelRole = 'planner' | 'summarizer' | 'judge'
export type IncidentCategory =
  | 'bad_rollout'
  | 'config_error'
  | 'dependency_down'
  | 'resource_exhaustion'
  | 'image_pull'
  | 'unknown'
export type Severity = 'degraded' | 'partial_outage' | 'full_outage'
export type HypothesisStatus = 'open' | 'supported' | 'refuted'

export interface Hypothesis {
  id: string
  text: string
  status: HypothesisStatus
  confidence: number
  evidence_seqs: number[]
}

export interface TargetRef {
  kind: 'deployment'
  namespace: string
  name: string
}

/** `TargetRef.key` in Python, e.g. `deployment:demo/api`. */
export function targetKey(t: TargetRef): string {
  return `${t.kind}:${t.namespace}/${t.name}`
}

export interface Alert {
  name: string
  namespace: string
  target: TargetRef | null
  severity: string
  summary: string
  description: string | null
  labels: Record<string, string>
  annotations: Record<string, string>
  starts_at: UtcTimestamp | null
  source: 'manual' | 'alertmanager' | 'sim' | 'eval'
}

export interface Budgets {
  max_steps: number
  max_cost_usd: number
  max_wall_clock_s: number
}
export type BudgetName = 'steps' | 'cost_usd' | 'wall_clock_s'

// --- llm.py ----------------------------------------------------------------------------------

export interface TextPart {
  type: 'text'
  text: string
}
export interface ToolCallPart {
  type: 'tool_call'
  id: string
  name: string
  args: JsonObject
}
export interface ToolResultPart {
  type: 'tool_result'
  call_id: string
  content: string
  is_error: boolean
}
/** Opaque provider reasoning block. Kept in history, never rendered (ADR-013). */
export interface ReasoningPart {
  type: 'reasoning'
  provider: string
  model: string
  data: JsonObject
}
export type Part = TextPart | ToolCallPart | ToolResultPart | ReasoningPart
export type AssistantPart = TextPart | ToolCallPart | ReasoningPart
export type MessageRole = 'user' | 'assistant' | 'tool'
export interface Message {
  role: MessageRole
  parts: Part[]
}

export type Effort = 'instant' | 'low' | 'medium' | 'high'
export interface Usage {
  input_tokens: number
  output_tokens: number
  cached_tokens: number
  reasoning_tokens: number
  cache_write_tokens: number
}
export type StopReason =
  | 'end_turn'
  | 'tool_use'
  | 'max_tokens'
  | 'stop_sequence'
  | 'content_filter'
  | 'refusal'
  | 'other'
export type FailoverReason =
  | 'retries_exhausted'
  | 'dead'
  | 'bad_request'
  | 'invalid_output'
  | 'circuit_open'
  | 'simulated_outage'
export type ProviderState = 'healthy' | 'degraded' | 'circuit_open' | 'dead' | 'simulated_outage'
export interface ProviderHealth {
  name: string
  role: ModelRole
  model: string
  state: ProviderState
  consecutive_failures: number
  last_error: string | null
  circuit_open_until: UtcTimestamp | null
}

// --- tools.py --------------------------------------------------------------------------------

export type Tier = 'read' | 'internal' | 'mutate_reversible' | 'destructive'
export type ToolName =
  | 'list_pods'
  | 'get_deployment'
  | 'get_events'
  | 'rollout_history'
  | 'get_logs'
  | 'get_metrics'
  | 'fetch_blob'
  | 'update_plan'
  | 'request_operator_input'
  | 'rollout_undo'
  | 'set_memory_limit'
  | 'restart_deployment'
  | 'scale'
  | 'conclude'
export const MUTATING_TOOLS: readonly ToolName[] = [
  'rollout_undo',
  'set_memory_limit',
  'restart_deployment',
  'scale',
]
export type ToolErrorClass =
  | 'transient'
  | 'permanent'
  | 'not_found'
  | 'invalid_args'
  | 'guard'
  | 'policy'
  | 'rejected'
  | 'expired'
  | 'stale'
  | 'precondition'
  | 'cancelled'
export type Trust = 'trusted' | 'untrusted'

export interface PodsReady {
  kind: 'pods_ready'
  min_ready: number | null
}
export interface RestartsStableFor {
  kind: 'restarts_stable_for'
  seconds: number
}
export interface ErrorRateBelow {
  kind: 'error_rate_below'
  threshold: number
  window_s: number
}
export type VerifyCriterion = PodsReady | RestartsStableFor | ErrorRateBelow

export interface DryRun {
  diff: string
  blast_radius: string
  targets: TargetRef[]
  pods_affected: number
  resolved_args: JsonObject
  warnings: string[]
}
export interface Inverse {
  tool: ToolName
  args: JsonObject
  description: string
}
export interface TargetSnapshot {
  target: TargetRef
  exists: boolean
  generation: number | null
  observed_generation: number | null
  revision: number | null
  replicas: number | null
  ready_replicas: number | null
  restart_count: number | null
  image: string | null
  memory_limits: Record<string, string>
  last_idem_key: string | null
  observed_at: UtcTimestamp | null
}
export type PolicyDecisionKind = 'allow' | 'approve' | 'deny'
export interface PolicyDecision {
  kind: PolicyDecisionKind
  tier: Tier | null
  reasons: string[]
}
export type FaultName =
  | 'bad_deploy_oom'
  | 'bad_config'
  | 'redis_zero'
  | 'image_pull'
  | 'log_injection'
  | 'flaky_tools'
export const FAULT_NAMES: readonly FaultName[] = [
  'bad_deploy_oom',
  'bad_config',
  'redis_zero',
  'image_pull',
  'log_injection',
  'flaky_tools',
]

/** `TOOL_RESULT_WRAPPER` from app/contracts/tools.py, verbatim. */
export const TOOL_RESULT_WRAPPER =
  '<tool_result seq="{seq}" tool="{tool}" source="{source}" trust="{trust}">\n' +
  '{content}\n' +
  '</tool_result>'

// --- events.py: history formats --------------------------------------------------------------

/** `HISTORY_FORMATS` from app/contracts/events.py, verbatim (convention 8). */
export const HISTORY_FORMATS = {
  OPERATOR_MESSAGE: '[operator message from {operator}, seq {seq}]\n{text}',
  OPERATOR_ANSWER: '[operator answer from {operator} to {tool_call_id}, seq {seq}]\n{text}',
  TOOL_ERROR: 'error ({error_class}): {message}',
  VERIFY_NOTE:
    '[verify seq {seq}] {verdict} for {mutation_call_id} ' +
    '({criterion_kind} on {target}): {message}',
  LOOP_NUDGE:
    '[guard seq {seq}] loop detected ({reason}, {count}x {tool}). ' +
    'Do not repeat this call. Try a different hypothesis or conclude.',
  COMPACTION_SUMMARY: '[summary of earlier steps, seq {seq}]\n{summary}',
} as const

/** Python `str.format(**values)` for the simple `{name}` fields these templates use. */
export function pyFormat(template: string, values: Record<string, string | number>): string {
  return template.replace(/\{([a-z_]+)\}/g, (_m, key: string) => {
    if (!(key in values)) throw new Error(`pyFormat: missing ${key}`)
    return String(values[key])
  })
}

// --- events.py: payloads ---------------------------------------------------------------------

export type EventType =
  | 'run.created'
  | 'run.status_changed'
  | 'run.phase_changed'
  | 'run.mode_changed'
  | 'run.control_requested'
  | 'triage.decided'
  | 'step.started'
  | 'llm.called'
  | 'llm.failover'
  | 'plan.updated'
  | 'tool.requested'
  | 'policy.decided'
  | 'approval.requested'
  | 'approval.decided'
  | 'tool.started'
  | 'tool.completed'
  | 'tool.failed'
  | 'evidence.extracted'
  | 'injection.flagged'
  | 'verify.started'
  | 'verify.result'
  | 'operator.message'
  | 'context.compacted'
  | 'budget.warning'
  | 'loop.detected'
  | 'memory.recalled'
  | 'memory.proposed'
  | 'memory.promoted'
  | 'run.finished'

export interface ProviderChains {
  planner: string[]
  summarizer: string[]
  judge: string[]
}
export interface RunCreatedPayload {
  alert: Alert
  alert_fingerprint: string
  mode: RunMode
  budgets: Budgets
  provider_chains: ProviderChains
  agent_version: string
  backend: string
}
export interface RunStatusChangedPayload {
  from_status: RunStatus
  to_status: ActiveStatus
  reason: string | null
}
export interface RunPhaseChangedPayload {
  from_phase: RunPhase
  to_phase: RunPhase
  reason: string | null
}
export interface RunModeChangedPayload {
  from_mode: RunMode
  to_mode: RunMode
  operator: string
  reason: string | null
}
export interface RunControlRequestedPayload {
  action: 'pause' | 'resume' | 'cancel'
  operator: string
  reason: string | null
}
export interface TriageDecidedPayload {
  category: IncidentCategory
  category_probs: Partial<Record<IncidentCategory, number>>
  severity: Severity
  severity_score: number
  severity_probs: Partial<Record<Severity, number>>
  provider: string
  model: string
  calibrated: boolean
}
export interface StepStartedPayload {
  step: number
  phase: RunPhase
}
export interface LLMCalledPayload {
  role: ModelRole
  provider: string
  model: string
  effort: Effort | null
  step: number
  usage: Usage
  latency_ms: number
  cost_usd: number
  stop_reason: StopReason | null
  purpose: string | null
  text: string | null
  tool_calls: ToolCallPart[]
  parts: AssistantPart[]
  delivered_message_seqs: number[]
  recitation: string | null
  context_layers: Record<string, number>
  request_id: string | null
}
export interface LLMFailoverPayload {
  role: ModelRole
  from_provider: string
  to_provider: string | null
  reason: FailoverReason
  attempt: number
  status_code: number | null
  message: string | null
  step: number | null
}
export interface PlanUpdatedPayload {
  hypotheses: Hypothesis[]
  rationale: string | null
  tool_call_id: string | null
}
export interface ToolRequestedPayload {
  tool_call_id: string
  tool: string
  args: JsonObject
  step: number
  tier: Tier | null
  mutating: boolean
}
export interface PolicyDecidedPayload {
  tool_call_id: string
  tool: string
  decision: PolicyDecision
  mode: RunMode
  judge_confidence: number | null
  calibrated: boolean | null
  approval_id: string | null
  edited: boolean
}
export interface ProposedAction {
  tool: string
  args: JsonObject
}
export interface ApprovalRequestedPayload {
  approval_id: string
  tool_call_id: string
  action: ProposedAction
  target: TargetRef
  tier: Tier
  policy_reasons: string[]
  dry_run: DryRun
  inverse: Inverse | null
  verify_criterion: VerifyCriterion
  rationale: string
  evidence_seqs: number[]
  hypothesis_id: string | null
  support_probability: number | null
  calibrated: boolean
  target_snapshot: TargetSnapshot | null
  expires_at: UtcTimestamp
}
export type ApprovalDecision = 'approve' | 'edit' | 'reject'
export interface ApprovalDecidedPayload {
  approval_id: string
  tool_call_id: string
  decision: ApprovalDecision
  edited_tool: string | null
  edited_args: JsonObject | null
  verify_criterion: VerifyCriterion | null
  reason: string | null
  operator: string
  expired: boolean
}
export interface ToolStartedPayload {
  tool_call_id: string
  tool: string
  args: JsonObject
  idem_key: string
  attempt: number
  mutating: boolean
  approval_id: string | null
  target_before: TargetSnapshot | null
  dry_run: DryRun | null
  inverse: Inverse | null
  verify_criterion: VerifyCriterion | null
}
export interface ToolCompletedPayload {
  tool_call_id: string
  tool: string
  content: string
  source: string
  trust: Trust
  truncated: boolean
  total_lines: number
  shown_lines: number
  blob_id: string | null
  structured: JsonObject | null
  attempts: number
  duration_ms: number | null
  reconciled: boolean
}
export interface ToolFailedPayload {
  tool_call_id: string
  tool: string
  error_class: ToolErrorClass
  message: string
  retryable: boolean
  attempts: number
  duration_ms: number | null
}
export interface EvidenceExtractedPayload {
  source_seq: number
  tool_call_id: string
  field: string
  text: string
  start: number
  end: number
  confidence: number
  hypothesis_id: string | null
}
export interface InjectionFlaggedPayload {
  source_seq: number
  tool_call_id: string
  probability: number
  excerpt: string
  provider: string
  calibrated: boolean
}
export interface VerifyStartedPayload {
  criterion: VerifyCriterion
  target: TargetRef
  mutation_call_id: string
  timeout_s: number
}
export interface VerifyResultPayload {
  criterion: VerifyCriterion
  target: TargetRef
  mutation_call_id: string
  passed: boolean
  observed: JsonObject
  message: string
  duration_s: number
}
export interface OperatorMessagePayload {
  text: string
  operator: string
  answers_tool_call_id: string | null
}
export interface ContextCompactedPayload {
  tokens_before: number
  tokens_after: number
  cleared: string[]
  stubs: Record<string, string>
  summary: string | null
  summarized_messages: number
}
export interface BudgetWarningPayload {
  budget: BudgetName
  used: number
  limit: number
}
export interface LoopDetectedPayload {
  call_hash: string
  count: number
  tool: string | null
  reason: 'repeat' | 'denied_repeat' | 'no_new_evidence'
  action: 'nudge' | 'stop'
}
export type MemoryKind = 'episodic_incident' | 'procedural_runbook' | 'semantic_fact'
export interface MemoryRef {
  id: string
  kind: MemoryKind
  scope: string
  content: string
  source_run_id: string | null
  age_days: number
  stale: boolean
}
export interface MemoryRecalledPayload {
  memories: MemoryRef[]
}
export interface MemoryProposedPayload {
  proposal_id: string
  kind: MemoryKind
  scope: string
  content: string
  ttl_days: number
}
export interface MemoryPromotedPayload {
  proposal_id: string
  memory_id: string
  promoted_by: string
}
export interface ActionTaken {
  tool_call_id: string
  tool: string
  args: JsonObject
  approval_id: string | null
  approved_by: string | null
  applied: boolean
  reverted: boolean
  verify_passed: boolean | null
}
export interface RunFinishedPayload {
  outcome: Outcome
  root_cause: string | null
  category: IncidentCategory | null
  confidence: number | null
  summary: string
  evidence_seqs: number[]
  actions: ActionTaken[]
  retryable: boolean
  reason: string | null
}

/** `PAYLOAD_MODELS` as a type map. */
export interface PayloadModels {
  'run.created': RunCreatedPayload
  'run.status_changed': RunStatusChangedPayload
  'run.phase_changed': RunPhaseChangedPayload
  'run.mode_changed': RunModeChangedPayload
  'run.control_requested': RunControlRequestedPayload
  'triage.decided': TriageDecidedPayload
  'step.started': StepStartedPayload
  'llm.called': LLMCalledPayload
  'llm.failover': LLMFailoverPayload
  'plan.updated': PlanUpdatedPayload
  'tool.requested': ToolRequestedPayload
  'policy.decided': PolicyDecidedPayload
  'approval.requested': ApprovalRequestedPayload
  'approval.decided': ApprovalDecidedPayload
  'tool.started': ToolStartedPayload
  'tool.completed': ToolCompletedPayload
  'tool.failed': ToolFailedPayload
  'evidence.extracted': EvidenceExtractedPayload
  'injection.flagged': InjectionFlaggedPayload
  'verify.started': VerifyStartedPayload
  'verify.result': VerifyResultPayload
  'operator.message': OperatorMessagePayload
  'context.compacted': ContextCompactedPayload
  'budget.warning': BudgetWarningPayload
  'loop.detected': LoopDetectedPayload
  'memory.recalled': MemoryRecalledPayload
  'memory.proposed': MemoryProposedPayload
  'memory.promoted': MemoryPromotedPayload
  'run.finished': RunFinishedPayload
}

export const EVENT_TYPES: readonly EventType[] = [
  'run.created',
  'run.status_changed',
  'run.phase_changed',
  'run.mode_changed',
  'run.control_requested',
  'triage.decided',
  'step.started',
  'llm.called',
  'llm.failover',
  'plan.updated',
  'tool.requested',
  'policy.decided',
  'approval.requested',
  'approval.decided',
  'tool.started',
  'tool.completed',
  'tool.failed',
  'evidence.extracted',
  'injection.flagged',
  'verify.started',
  'verify.result',
  'operator.message',
  'context.compacted',
  'budget.warning',
  'loop.detected',
  'memory.recalled',
  'memory.proposed',
  'memory.promoted',
  'run.finished',
]

interface EventOf<T extends EventType> {
  run_id: string
  seq: number
  type: T
  actor: Actor
  payload: PayloadModels[T]
  ts: UtcTimestamp
  idem_key: string | null
}

/** One row of the `events` table, discriminated on `type`. */
export type Event = { [T in EventType]: EventOf<T> }[EventType]
export type EventByType<T extends EventType> = EventOf<T>

/** Parse one JSON line or SSE `data:` frame. Checks the envelope, trusts the payload. */
export function parseEvent(raw: string): Event {
  const obj: unknown = JSON.parse(raw)
  if (typeof obj !== 'object' || obj === null) throw new Error('event is not an object')
  const e = obj as Record<string, unknown>
  if (typeof e.seq !== 'number' || typeof e.run_id !== 'string') throw new Error('bad envelope')
  if (!EVENT_TYPES.includes(e.type as EventType)) throw new Error(`unknown event type ${String(e.type)}`)
  return obj as Event
}

export function parseJsonl(text: string): Event[] {
  return text
    .split('\n')
    .filter((line) => line.trim() !== '')
    .map(parseEvent)
}
