// TypeScript mirror of RunState and its component models (app/contracts/events.py,
// docs/reference/run-state.md). One shape for the snapshot, GET /api/runs/{id} and the UI.

import type {
  ActionTaken,
  Alert,
  ApprovalDecidedPayload,
  ApprovalRequestedPayload,
  BudgetName,
  Budgets,
  Hypothesis,
  IncidentCategory,
  Inverse,
  MemoryKind,
  MemoryRef,
  Message,
  ModelRole,
  Outcome,
  PolicyDecision,
  ProviderChains,
  ProviderState,
  RunMode,
  RunPhase,
  RunStatus,
  Severity,
  TargetRef,
  Tier,
  ToolErrorClass,
  Usage,
  UtcTimestamp,
  VerifyCriterion,
} from './events.ts'

type JsonObject = Record<string, unknown>

export interface TriageResult {
  category: IncidentCategory
  category_probs: Partial<Record<IncidentCategory, number>>
  severity: Severity
  severity_score: number
  severity_probs: Partial<Record<Severity, number>>
  provider: string
  model: string
  calibrated: boolean
  seq: number
}

export interface StepRecord {
  step: number
  phase: RunPhase
  started_seq: number
  provider: string | null
  model: string | null
  usage: Usage
  cost_usd: number
  latency_ms: number
  failover: boolean
  tool_call_ids: string[]
}

export type ToolCallStatus =
  | 'requested'
  | 'awaiting_approval'
  | 'approved'
  | 'running'
  | 'completed'
  | 'failed'

export interface ToolCallRecord {
  id: string
  step: number
  tool: string
  args: JsonObject
  tier: Tier | null
  mutating: boolean
  status: ToolCallStatus
  requested_seq: number
  policy: PolicyDecision | null
  approval_id: string | null
  executed_tool: string | null
  executed_args: JsonObject | null
  idem_key: string | null
  attempts: number
  result_seq: number | null
  error_class: ToolErrorClass | null
  message: string | null
  blob_id: string | null
  truncated: boolean
  reconciled: boolean
}

export interface ApprovalRecord {
  approval_id: string
  requested_seq: number
  request: ApprovalRequestedPayload
  decided_seq: number | null
  decision: ApprovalDecidedPayload | null
}

export type MutationStatus = 'started' | 'applied' | 'failed'

export interface MutationRecord {
  tool_call_id: string
  tool: string
  args: JsonObject
  idem_key: string
  target: TargetRef | null
  approval_id: string | null
  approved_by: string | null
  status: MutationStatus
  started_seq: number
  finished_seq: number | null
  reconciled: boolean
  inverse: Inverse | null
  verify_criterion: VerifyCriterion | null
  verify_passed: boolean | null
}

export interface VerifyRecord {
  criterion: VerifyCriterion
  target: TargetRef
  mutation_call_id: string
  passed: boolean
  observed: JsonObject
  message: string
  seq: number
}

export interface EvidenceSpan {
  seq: number
  source_seq: number
  tool_call_id: string
  field: string
  text: string
  start: number
  end: number
  confidence: number
  hypothesis_id: string | null
}

export interface InjectionFlag {
  seq: number
  source_seq: number
  tool_call_id: string
  probability: number
  excerpt: string
  provider: string
  calibrated: boolean
}

export interface QueuedMessage {
  seq: number
  text: string
  operator: string
  ts: UtcTimestamp
  answers_tool_call_id: string | null
}

export interface PendingQuestion {
  tool_call_id: string
  question: string
  asked_seq: number
}

export interface ProviderUsage {
  calls: number
  input_tokens: number
  output_tokens: number
  cached_tokens: number
  reasoning_tokens: number
  cost_usd: number
  latency_ms: number
}

export interface UsageTotals {
  llm_calls: number
  input_tokens: number
  output_tokens: number
  cached_tokens: number
  reasoning_tokens: number
  cache_write_tokens: number
  cost_usd: number
  by_provider: Record<string, ProviderUsage>
  by_role: Record<string, ProviderUsage>
}

export interface ProviderStatus {
  role: ModelRole
  provider: string
  model: string | null
  state: ProviderState
  last_error: string | null
  last_seq: number | null
}

export interface ContextStats {
  compactions: number
  last_tokens_before: number | null
  last_tokens_after: number | null
  last_layers: Record<string, number>
}

export interface MemoryProposal {
  proposal_id: string
  kind: MemoryKind
  scope: string
  content: string
  ttl_days: number
  seq: number
  promoted_memory_id: string | null
}

export interface RunReport {
  root_cause: string | null
  category: IncidentCategory | null
  confidence: number | null
  summary: string
  evidence_seqs: number[]
  actions: ActionTaken[]
  reason: string | null
}

export interface RunState {
  schema_version: 1
  // identity
  run_id: string
  seq: number
  created_at: UtcTimestamp
  updated_at: UtcTimestamp
  agent_version: string
  backend: string
  // control
  status: RunStatus
  phase: RunPhase
  mode: RunMode
  terminal: boolean
  status_reason: string | null
  retryable: boolean
  pause_requested: boolean
  cancel_requested: boolean
  waiting_since: UtcTimestamp | null
  waiting_s: number
  // incident
  alert: Alert
  alert_fingerprint: string
  triage: TriageResult | null
  // config
  budgets: Budgets
  provider_chains: ProviderChains
  // progress
  step: number
  steps: StepRecord[]
  // reasoning
  hypotheses: Hypothesis[]
  plan_version: number
  history: Message[]
  queued_messages: QueuedMessage[]
  // tools
  tool_calls: Record<string, ToolCallRecord>
  inflight_tool_call_ids: string[]
  // approvals
  pending_approval: ApprovalRecord | null
  approvals: ApprovalRecord[]
  // mutations and verify
  mutations: MutationRecord[]
  last_mutation_seq: number | null
  last_verify: VerifyRecord | null
  remediation_attempts: number
  verify_failures: number
  // evidence
  evidence: EvidenceSpan[]
  injection_flags: InjectionFlag[]
  // meter
  usage: UsageTotals
  budget_warnings: BudgetName[]
  providers: Record<string, ProviderStatus>
  active_providers: Record<string, string>
  // guards
  loop_trips: number
  context: ContextStats
  // waiting for the operator
  pending_question: PendingQuestion | null
  // memory (extra)
  recalled_memories: MemoryRef[]
  memory_proposals: MemoryProposal[]
  promoted_memory_ids: string[]
  // result
  outcome: Outcome | null
  report: RunReport | null
  started_at: UtcTimestamp
  finished_at: UtcTimestamp | null
}
