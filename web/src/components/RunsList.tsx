// Runs list page (#/). Polls GET /api/runs.

import { useEffect, useState } from 'react'
import { Pill } from '@/components/bits'
import { api, errorText } from '@/lib/api'
import type { MemoryItem, RunSummary } from '@/lib/api-types'
import { clock, usd } from '@/lib/format'
import { runHref } from '@/lib/hooks'
import type { ReactNode } from 'react'

export function RunsList({ toolbar }: { toolbar?: ReactNode }) {
  const [runs, setRuns] = useState<RunSummary[] | null>(null)
  const [err, setErr] = useState<string | null>(null)
  useEffect(() => {
    let alive = true
    const load = () =>
      api
        .listRuns()
        .then((r) => alive && (setRuns(r.runs), setErr(null)))
        .catch((e: unknown) => alive && setErr(errorText(e)))
    void load()
    const t = setInterval(load, 3000)
    return () => {
      alive = false
      clearInterval(t)
    }
  }, [])

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-3 p-4">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-lg font-medium">Runs</h2>
        {toolbar}
      </div>
      {err && <div className="text-sm text-red-700">{err}</div>}
      {runs === null && !err && <div className="text-muted-foreground text-sm">loading…</div>}
      {runs && runs.length === 0 && <div className="text-muted-foreground text-sm">no runs yet</div>}
      {runs && runs.length > 0 && (
        <table className="w-full text-sm">
          <thead className="text-muted-foreground text-left text-xs">
            <tr className="border-b">
              <th className="py-1.5 pr-2 font-normal">created</th>
              <th className="pr-2 font-normal">alert</th>
              <th className="pr-2 font-normal">target</th>
              <th className="pr-2 font-normal">status</th>
              <th className="pr-2 font-normal">phase</th>
              <th className="pr-2 font-normal">mode</th>
              <th className="pr-2 text-right font-normal">step</th>
              <th className="pr-2 text-right font-normal">cost</th>
              <th className="font-normal">run</th>
            </tr>
          </thead>
          <tbody>
            {runs.map((r) => (
              <tr key={r.run_id} className="hover:bg-muted/50 border-b">
                <td className="py-1.5 pr-2 font-mono text-xs">{clock(r.created_at)}</td>
                <td className="pr-2">
                  <a className="font-medium hover:underline" href={runHref(r.run_id)}>
                    {r.alert_name}
                  </a>
                </td>
                <td className="pr-2 font-mono text-xs">{r.target ?? '-'}</td>
                <td className="pr-2">
                  <span className="inline-flex gap-1">
                    <Pill>{r.status}</Pill>
                    {r.pending_approval_id && <Pill tone="warn">approval pending</Pill>}
                  </span>
                </td>
                <td className="pr-2 text-xs">{r.phase}</td>
                <td className="pr-2 text-xs">{r.mode}</td>
                <td className="pr-2 text-right tabular-nums">{r.step}</td>
                <td className="pr-2 text-right tabular-nums">{usd(r.cost_usd)}</td>
                <td>
                  <a className="font-mono text-xs text-sky-700 hover:underline" href={runHref(r.run_id)}>
                    {r.run_id}
                  </a>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <MemoryPanel />
    </div>
  )
}

/** Long-term memory (SCOPE section 12): promoted episodes, newest first. */
function MemoryPanel() {
  const [items, setItems] = useState<MemoryItem[] | null>(null)
  const [err, setErr] = useState<string | null>(null)
  useEffect(() => {
    let alive = true
    const load = () =>
      api
        .listMemory()
        .then((r) => alive && (setItems(r.memories), setErr(null)))
        .catch((e: unknown) => alive && setErr(errorText(e)))
    void load()
    const t = setInterval(load, 10000)
    return () => {
      alive = false
      clearInterval(t)
    }
  }, [])
  return (
    <section className="flex flex-col gap-1.5">
      <h3 className="text-sm font-medium">Long-term memory</h3>
      {err && <div className="text-xs text-red-700">{err}</div>}
      {items && items.length === 0 && (
        <div className="text-muted-foreground text-xs">
          nothing promoted yet: a verified resolution or an operator&apos;s &quot;Promote to memory&quot; adds one
        </div>
      )}
      {items?.map((m) => (
        <div key={m.id} className="rounded border p-2 text-xs">
          <div className="text-muted-foreground flex flex-wrap items-center gap-1.5">
            <span className="font-mono">{m.id}</span>
            <Pill>{m.kind}</Pill>
            <span>{m.scope}</span>
            <span>· {m.promoted_by}</span>
            <span>· created {clock(m.created_at)}</span>
            <span>· ttl {m.ttl_days} d</span>
            {m.stale && <Pill tone="warn">stale: image changed</Pill>}
            {m.source_run_id && (
              <a className="text-sky-700 hover:underline" href={runHref(m.source_run_id)}>
                source run
              </a>
            )}
          </div>
          <div className="mt-1">{m.content}</div>
        </div>
      ))}
    </section>
  )
}
