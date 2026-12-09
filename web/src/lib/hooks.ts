// React hooks: run stream + client fold, clock, operator name, hash route.

import { useCallback, useEffect, useReducer, useRef, useState } from 'react'
import type { Event } from './events.ts'
import { fold, tsMicros } from './fold.ts'
import type { RunState } from './state.ts'
import { openRunStream } from './stream.ts'
import type { RunStreamLike, StreamStatus } from './stream.ts'
import { MOCK } from './api.ts'

export interface RunView {
  events: Event[]
  state: RunState | null
  conn: StreamStatus
  /** Wall time (ms) when the latest event arrived, for the mock clock. */
  lastArrival: number
  error: string | null
}

type Action = { type: 'event'; e: Event; at: number } | { type: 'status'; s: StreamStatus }

function reducer(v: RunView, a: Action): RunView {
  if (a.type === 'status') return { ...v, conn: a.s }
  const head = v.state?.seq ?? 0
  if (a.e.seq !== head + 1) return v // duplicate (StrictMode re-subscribe) or out of order
  try {
    return { ...v, events: [...v.events, a.e], state: fold(v.state, a.e), lastArrival: a.at }
  } catch (err) {
    return { ...v, error: String(err) }
  }
}

const INITIAL: RunView = {
  events: [],
  state: null,
  conn: { state: 'connecting', note: null, lastSeq: 0 },
  lastArrival: 0,
  error: null,
}

/** Subscribe to one run's events and fold them client-side. */
export function useRunStream(runId: string): RunView & { drop: () => void } {
  const [view, dispatch] = useReducer(reducer, INITIAL)
  const stream = useRef<RunStreamLike | null>(null)
  useEffect(() => {
    const s = openRunStream(runId, {
      onEvent: (e) => dispatch({ type: 'event', e, at: Date.now() }),
      onStatus: (st) => dispatch({ type: 'status', s: st }),
    })
    stream.current = s
    return () => s.close()
  }, [runId])
  const drop = useCallback(() => stream.current?.dropConnection(), [])
  return { ...view, drop }
}

/** Ticks every `ms`. Returns wall-clock ms. */
export function useTick(ms = 1000): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), ms)
    return () => clearInterval(t)
  }, [ms])
  return now
}

/**
 * "Now" for countdowns and the wall-clock meter, in ms since the epoch. Live: the browser
 * clock. Mock: the latest event's ts plus the time since it arrived, so a replayed fixture
 * from the past still shows a sensible approval countdown.
 */
export function useRunClock(view: RunView): number {
  const tick = useTick(1000)
  const last = view.events[view.events.length - 1]
  if (!MOCK || !last) return tick
  return tsMicros(last.ts) / 1000 + Math.max(0, tick - view.lastArrival)
}

const OPERATOR_KEY = 'k8s-incident-agent.operator'

export function useOperator(): [string, (name: string) => void] {
  const [name, setName] = useState(() => localStorage.getItem(OPERATOR_KEY) ?? 'alice')
  const set = useCallback((n: string) => {
    setName(n)
    localStorage.setItem(OPERATOR_KEY, n)
  }, [])
  return [name, set]
}

export type Route = { page: 'runs' } | { page: 'run'; runId: string }

function parseHash(hash: string): Route {
  const m = /^#\/runs\/([^/?]+)/.exec(hash)
  return m ? { page: 'run', runId: decodeURIComponent(m[1]) } : { page: 'runs' }
}

export function useHashRoute(): Route {
  const [route, setRoute] = useState(() => parseHash(location.hash))
  useEffect(() => {
    const on = () => setRoute(parseHash(location.hash))
    window.addEventListener('hashchange', on)
    return () => window.removeEventListener('hashchange', on)
  }, [])
  return route
}

export function runHref(runId: string): string {
  return `#/runs/${encodeURIComponent(runId)}`
}
