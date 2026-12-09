// Event streams for one run. RunStream wraps EventSource (GET /api/runs/{id}/events);
// MockStream replays a local source (lib/mock.ts) under VITE_MOCK=1. Both deliver events in
// seq order exactly once and report "reconnected, replayed N events" after a reconnect.
//
// SSE frames are `id: <seq>`, `event: <type>`, `data: <Event JSON>`. Named events do not fire
// `onmessage`, so RunStream listens to every type in EVENT_TYPES. The browser reconnects by
// itself and sends `Last-Event-ID`; when the connection is closed for good we open a new one,
// which replays from seq 1, and duplicates are dropped by seq.

import { EVENT_TYPES, parseEvent } from './events.ts'
import type { Event } from './events.ts'

export type ConnState = 'connecting' | 'live' | 'reconnecting' | 'closed'

export interface StreamStatus {
  state: ConnState
  /** e.g. "reconnected, replayed 7 events". */
  note: string | null
  lastSeq: number
}

export interface StreamHandlers {
  onEvent(e: Event): void
  onStatus(s: StreamStatus): void
}

export interface RunStreamLike {
  close(): void
  /** Drop the connection on purpose to demo reconnect and replay. */
  dropConnection(): void
}

export type StreamFactory = (runId: string, h: StreamHandlers) => RunStreamLike

/** Base: seq bookkeeping shared by the real and the mock stream. */
abstract class SeqStream implements RunStreamLike {
  protected lastSeq = 0
  protected state: ConnState = 'connecting'
  protected note: string | null = null
  protected disconnectedAtSeq: number | null = null
  protected closed = false
  protected readonly runId: string
  protected readonly h: StreamHandlers

  constructor(runId: string, h: StreamHandlers) {
    this.runId = runId
    this.h = h
  }

  abstract close(): void
  abstract dropConnection(): void

  protected setState(state: ConnState, note: string | null = this.note): void {
    this.state = state
    this.note = note
    this.h.onStatus({ state, note, lastSeq: this.lastSeq })
  }

  /** Returns false on a gap (the caller must resync). Duplicates are dropped silently. */
  protected deliver(e: Event): boolean {
    if (e.run_id !== this.runId || e.seq <= this.lastSeq) return true
    if (e.seq !== this.lastSeq + 1) return false
    this.lastSeq = e.seq
    this.h.onEvent(e)
    return true
  }

  protected markDisconnected(): void {
    if (this.disconnectedAtSeq === null) this.disconnectedAtSeq = this.lastSeq
    this.setState('reconnecting', null)
  }

  protected replayNote(headSeq: number): string {
    const from = this.disconnectedAtSeq ?? this.lastSeq
    this.disconnectedAtSeq = null
    const n = Math.max(0, headSeq - from)
    return `reconnected, replayed ${n} event${n === 1 ? '' : 's'}`
  }
}

export interface RunStreamOptions {
  url?: string
  /** Server head seq, used to count replayed events after a reconnect. */
  fetchHeadSeq: (runId: string) => Promise<number>
}

export class RunStream extends SeqStream {
  private es: EventSource | null = null
  private retryMs = 1000
  private retryTimer: ReturnType<typeof setTimeout> | null = null
  private readonly opts: RunStreamOptions

  constructor(runId: string, h: StreamHandlers, opts: RunStreamOptions) {
    super(runId, h)
    this.opts = opts
    this.open()
  }

  private readonly onFrame = (m: MessageEvent<string>): void => {
    let e: Event
    try {
      e = parseEvent(m.data)
    } catch (err) {
      console.warn('stream: bad frame', err)
      return
    }
    if (!this.deliver(e)) {
      console.warn(`stream: gap, got seq ${e.seq} after ${this.lastSeq}; resyncing`)
      this.reopen(0)
    }
  }

  private open(): void {
    if (this.closed) return
    const es = new EventSource(this.opts.url ?? `/api/runs/${encodeURIComponent(this.runId)}/events`)
    this.es = es
    for (const t of EVENT_TYPES) es.addEventListener(t, this.onFrame as EventListener)
    es.onopen = () => {
      this.retryMs = 1000
      if (this.disconnectedAtSeq === null) {
        this.setState('live')
        return
      }
      this.setState('live', 'reconnected, replaying…')
      this.opts
        .fetchHeadSeq(this.runId)
        .then((head) => this.setState('live', this.replayNote(head)))
        .catch(() => this.setState('live', this.replayNote(this.lastSeq)))
    }
    es.onerror = () => {
      if (this.closed) return
      this.markDisconnected()
      // CONNECTING: the browser retries with Last-Event-ID. CLOSED: we must open a new one.
      if (es.readyState === EventSource.CLOSED) this.reopen(this.retryMs)
    }
  }

  private reopen(delayMs: number): void {
    this.es?.close()
    this.es = null
    if (this.disconnectedAtSeq === null) this.markDisconnected()
    if (this.retryTimer) clearTimeout(this.retryTimer)
    this.retryTimer = setTimeout(() => this.open(), delayMs)
    this.retryMs = Math.min(this.retryMs * 2, 15_000)
  }

  dropConnection(): void {
    this.reopen(1000)
  }

  close(): void {
    this.closed = true
    if (this.retryTimer) clearTimeout(this.retryTimer)
    this.es?.close()
    this.es = null
    this.setState('closed')
  }
}

/** What MockStream reads from: the mock server's emitted events per run. */
export interface MockSource {
  eventsAfter(runId: string, seq: number): Event[]
  headSeq(runId: string): number
  subscribe(runId: string, fn: (e: Event) => void): () => void
}

export class MockStream extends SeqStream {
  private unsubscribe: (() => void) | null = null
  private timer: ReturnType<typeof setTimeout> | null = null
  private readonly src: MockSource

  constructor(runId: string, h: StreamHandlers, src: MockSource) {
    super(runId, h)
    this.src = src
    this.timer = setTimeout(() => this.connect(), 150)
  }

  private connect(): void {
    if (this.closed) return
    const reconnect = this.disconnectedAtSeq !== null
    const missed = this.src.eventsAfter(this.runId, this.lastSeq)
    for (const e of missed) this.deliver(e)
    this.setState('live', reconnect ? this.replayNote(this.lastSeq) : null)
    this.unsubscribe = this.src.subscribe(this.runId, (e) => this.deliver(e))
  }

  dropConnection(): void {
    if (this.closed) return
    this.unsubscribe?.()
    this.unsubscribe = null
    this.markDisconnected()
    if (this.timer) clearTimeout(this.timer)
    this.timer = setTimeout(() => this.connect(), 2000)
  }

  close(): void {
    this.closed = true
    this.unsubscribe?.()
    if (this.timer) clearTimeout(this.timer)
    this.setState('closed')
  }
}

let factory: StreamFactory = (runId, h) =>
  new RunStream(runId, h, {
    fetchHeadSeq: async (id) => {
      const res = await fetch(`/api/runs/${encodeURIComponent(id)}`)
      if (!res.ok) throw new Error(String(res.status))
      const body = (await res.json()) as { state: { seq: number } }
      return body.state.seq
    },
  })

export function installStreamFactory(f: StreamFactory): void {
  factory = f
}

export function openRunStream(runId: string, h: StreamHandlers): RunStreamLike {
  return factory(runId, h)
}
