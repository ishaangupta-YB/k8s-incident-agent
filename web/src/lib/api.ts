// API client (fetch only). Every route in SCOPE section 9 that the console uses.
// Under VITE_MOCK=1, main.tsx installs the local mock backend (lib/mock.ts) before rendering.

import type {
  ApprovalDecisionRequest,
  ApprovalDecisionResponse,
  AuditResponse,
  BlobResponse,
  ControlRequest,
  ControlResponse,
  ErrorCode,
  ErrorResponse,
  FaultInjectRequest,
  FaultInjectResponse,
  MemoryListResponse,
  MemoryPromoteRequest,
  MemoryPromoteResponse,
  MessageRequest,
  MessageResponse,
  ModeChangeRequest,
  ModeChangeResponse,
  ProvidersResponse,
  RunDetailResponse,
  RunListResponse,
  SimulateOutageRequest,
  SimulateOutageResponse,
} from './api-types.ts'

export const MOCK = import.meta.env.VITE_MOCK === '1'

export class ApiError extends Error {
  readonly status: number
  readonly code: ErrorCode | 'network'
  constructor(status: number, code: ErrorCode | 'network', message: string) {
    super(message)
    this.status = status
    this.code = code
  }
}

export type ControlAction = 'pause' | 'resume' | 'cancel'

export interface Backend {
  listRuns(): Promise<RunListResponse>
  getRun(runId: string): Promise<RunDetailResponse>
  control(runId: string, action: ControlAction, body: ControlRequest): Promise<ControlResponse>
  decide(
    runId: string,
    approvalId: string,
    body: ApprovalDecisionRequest,
  ): Promise<ApprovalDecisionResponse>
  message(runId: string, body: MessageRequest): Promise<MessageResponse>
  setMode(runId: string, body: ModeChangeRequest): Promise<ModeChangeResponse>
  audit(runId: string): Promise<AuditResponse>
  blob(runId: string, blobId: string): Promise<BlobResponse>
  providers(): Promise<ProvidersResponse>
  simulateOutage(provider: string, body: SimulateOutageRequest): Promise<SimulateOutageResponse>
  injectFault(body: FaultInjectRequest): Promise<FaultInjectResponse>
  promoteMemory(runId: string, body: MemoryPromoteRequest): Promise<MemoryPromoteResponse>
  listMemory(): Promise<MemoryListResponse>
}

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  let res: Response
  try {
    res = await fetch(path, {
      method,
      headers: body === undefined ? undefined : { 'content-type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch (err) {
    throw new ApiError(0, 'network', String(err))
  }
  if (!res.ok) {
    let code: ErrorCode = 'internal'
    let message = `${res.status} ${res.statusText}`
    try {
      const err = (await res.json()) as ErrorResponse
      if (err?.error?.code) code = err.error.code
      if (err?.error?.message) message = err.error.message
    } catch {
      // body was not ErrorResponse JSON
    }
    throw new ApiError(res.status, code, message)
  }
  return (await res.json()) as T
}

const enc = encodeURIComponent

export const httpBackend: Backend = {
  listRuns: () => call('GET', '/api/runs'),
  getRun: (id) => call('GET', `/api/runs/${enc(id)}`),
  control: (id, action, body) => call('POST', `/api/runs/${enc(id)}/${action}`, body),
  decide: (id, ap, body) => call('POST', `/api/runs/${enc(id)}/approvals/${enc(ap)}`, body),
  message: (id, body) => call('POST', `/api/runs/${enc(id)}/messages`, body),
  setMode: (id, body) => call('PUT', `/api/runs/${enc(id)}/mode`, body),
  audit: (id) => call('GET', `/api/runs/${enc(id)}/audit`),
  blob: (id, blobId) => call('GET', blobUrl(id, blobId)),
  providers: () => call('GET', '/api/providers'),
  simulateOutage: (p, body) => call('POST', `/api/providers/${enc(p)}/simulate_outage`, body),
  injectFault: (body) => call('POST', '/api/sim/faults', body),
  promoteMemory: (id, body) => call('POST', `/api/runs/${enc(id)}/memory/promote`, body),
  listMemory: () => call('GET', '/api/memory'),
}

/** Run-scoped blob route (ADR-012). */
export function blobUrl(runId: string, blobId: string): string {
  return `/api/runs/${enc(runId)}/blobs/${enc(blobId)}`
}

let backend: Backend = httpBackend

export function installBackend(b: Backend): void {
  backend = b
}

/** The active backend: HTTP, or the local mock under VITE_MOCK=1. */
export const api: Backend = {
  listRuns: () => backend.listRuns(),
  getRun: (id) => backend.getRun(id),
  control: (id, a, b) => backend.control(id, a, b),
  decide: (id, ap, b) => backend.decide(id, ap, b),
  message: (id, b) => backend.message(id, b),
  setMode: (id, b) => backend.setMode(id, b),
  audit: (id) => backend.audit(id),
  blob: (id, blobId) => backend.blob(id, blobId),
  providers: () => backend.providers(),
  simulateOutage: (p, b) => backend.simulateOutage(p, b),
  injectFault: (b) => backend.injectFault(b),
  promoteMemory: (id, b) => backend.promoteMemory(id, b),
  listMemory: () => backend.listMemory(),
}

export function errorText(err: unknown): string {
  if (err instanceof ApiError) return `${err.status || 'network'} ${err.code}: ${err.message}`
  return String(err)
}
