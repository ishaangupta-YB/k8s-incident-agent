// TypeScript mirror of app/contracts/api.py (request and response bodies, SCOPE section 9).

import type {
  Alert,
  ApprovalDecision,
  Budgets,
  Event,
  FaultName,
  MemoryKind,
  Outcome,
  PolicyDecision,
  ProviderHealth,
  RunMode,
  RunPhase,
  RunStatus,
  UtcTimestamp,
  VerifyCriterion,
} from './events.ts'
import type { RunState } from './state.ts'

type JsonObject = Record<string, unknown>

export const SSE_HEARTBEAT_S = 15
export const APPROVAL_TTL_S = 600

export type ErrorCode =
  | 'invalid_request'
  | 'not_found'
  | 'conflict'
  | 'invalid_state'
  | 'disabled'
  | 'rate_limited'
  | 'internal'

export interface ErrorBody {
  code: ErrorCode
  message: string
}
export interface ErrorResponse {
  error: ErrorBody
}

export interface CreateRunRequest {
  alert: Alert
  mode?: RunMode
  budgets?: Budgets | null
  operator?: string | null
}
export interface CreateRunResponse {
  result: 'created' | 'existing' | 'debouncing'
  run_id: string | null
  alert_fingerprint: string
  debounce_until: UtcTimestamp | null
}

export interface RunSummary {
  run_id: string
  status: RunStatus
  phase: RunPhase
  mode: RunMode
  alert_name: string
  target: string | null
  created_at: UtcTimestamp
  updated_at: UtcTimestamp
  outcome: Outcome | null
  step: number
  cost_usd: number
  pending_approval_id: string | null
}
export interface RunListResponse {
  runs: RunSummary[]
}
export interface RunDetailResponse {
  state: RunState
}

export interface ControlRequest {
  operator: string
  reason?: string | null
}
export interface ControlResponse {
  run_id: string
  status: RunStatus
  pause_requested: boolean
  cancel_requested: boolean
  changed: boolean
}

export interface ApprovalDecisionRequest {
  decision: ApprovalDecision
  operator: string
  edited_tool?: string | null
  edited_args?: JsonObject | null
  verify_criterion?: VerifyCriterion | null
  reason?: string | null
}
export interface ApprovalDecisionResponse {
  approval_id: string
  decision: ApprovalDecision
  status: RunStatus
  policy: PolicyDecision | null
}

export interface MessageRequest {
  text: string
  operator: string
  answers_tool_call_id?: string | null
}
export interface MessageResponse {
  seq: number
  queued: boolean
}

export interface ModeChangeRequest {
  mode: RunMode
  operator: string
  reason?: string | null
}
export interface ModeChangeResponse {
  run_id: string
  mode: RunMode
  changed: boolean
}

export interface AuditResponse {
  run_id: string
  agent_version: string
  exported_at: UtcTimestamp
  events: Event[]
}

export interface ProvidersResponse {
  chains: Record<string, ProviderHealth[]>
}
export interface SimulateOutageRequest {
  operator: string
  enabled?: boolean
}
export interface SimulateOutageResponse {
  provider: string
  enabled: boolean
  affected_roles: string[]
}

export interface FaultInjectRequest {
  fault: FaultName
  operator: string
  start_run?: boolean
  mode?: RunMode
}
export interface FaultInjectResponse {
  fault: FaultName
  alert: Alert | null
  run: CreateRunResponse | null
}

export interface BlobResponse {
  id: string
  run_id: string
  content: string
  total_lines: number
}

export interface MemoryPromoteRequest {
  proposal_id: string
  operator: string
}
export interface MemoryPromoteResponse {
  memory_id: string
  proposal_id: string
}

export interface MemoryItem {
  id: string
  kind: MemoryKind
  scope: string
  content: string
  source_run_id: string | null
  created_at: UtcTimestamp
  last_validated_at: UtcTimestamp
  ttl_days: number
  promoted_by: string
  stale: boolean
}

export interface MemoryListResponse {
  memories: MemoryItem[]
}
