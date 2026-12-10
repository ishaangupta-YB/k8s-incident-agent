// Right column, top: connection indicator, cost and budget meter, context bar, providers.

import { Wifi, WifiOff } from 'lucide-react'
import { Bar, Panel, Pill } from '@/components/bits'
import { Button } from '@/components/ui/button'
import { duration, statusTone, tokens, usd, wallClockUsed } from '@/lib/format'
import type { RunState } from '@/lib/state'
import type { StreamStatus } from '@/lib/stream'

export function ConnectionIndicator({
  conn,
  onDrop,
  mock,
}: {
  conn: StreamStatus
  onDrop: () => void
  mock: boolean
}) {
  const live = conn.state === 'live'
  return (
    <div className="flex items-center gap-2 rounded-lg border px-2.5 py-1.5 text-xs">
      {live ? (
        <Wifi className="size-3.5 text-emerald-600" />
      ) : (
        <WifiOff className="size-3.5 text-amber-600" />
      )}
      <Pill>{conn.state}</Pill>
      <span className="text-muted-foreground">seq {conn.lastSeq}</span>
      {conn.note && <span className="font-medium">{conn.note}</span>}
      <Button
        size="xs"
        variant="ghost"
        className="ml-auto"
        title={mock ? 'drop the mock stream for 2s' : 'close the EventSource and reconnect'}
        onClick={onDrop}
        disabled={!live}
      >
        drop
      </Button>
    </div>
  )
}

const LAYER_COLORS = ['bg-sky-600', 'bg-sky-400', 'bg-emerald-500', 'bg-amber-500', 'bg-violet-500']

function ContextBar({ layers }: { layers: Record<string, number> }) {
  const entries = Object.entries(layers).filter(([, v]) => v > 0)
  const total = entries.reduce((a, [, v]) => a + v, 0)
  if (total === 0) return <div className="text-muted-foreground text-xs">context: no layer data</div>
  return (
    <div className="flex flex-col gap-1">
      <div className="flex justify-between text-xs">
        <span>context (last planner call)</span>
        <span className="tabular-nums">{tokens(total)} tokens</span>
      </div>
      <div className="bg-muted flex h-1.5 overflow-hidden rounded">
        {entries.map(([k, v], i) => (
          <div
            key={k}
            className={LAYER_COLORS[i % LAYER_COLORS.length]}
            style={{ width: `${(v / total) * 100}%` }}
            title={`${k}: ${v}`}
          />
        ))}
      </div>
      <div className="text-muted-foreground flex flex-wrap gap-x-2 text-xs">
        {entries.map(([k, v], i) => (
          <span key={k} className="inline-flex items-center gap-1">
            <span className={`inline-block size-2 rounded-sm ${LAYER_COLORS[i % LAYER_COLORS.length]}`} />
            {k} {tokens(v)}
          </span>
        ))}
      </div>
    </div>
  )
}

export function Meter({ s, now }: { s: RunState; now: number }) {
  const u = s.usage
  const b = s.budgets
  const wall = wallClockUsed(s, now)
  return (
    <Panel title="Meter">
      <div className="grid grid-cols-4 gap-1 text-center text-xs">
        {[
          ['in', u.input_tokens],
          ['out', u.output_tokens],
          ['cached', u.cached_tokens],
          ['reasoning', u.reasoning_tokens],
        ].map(([k, v]) => (
          <div key={k} className="bg-muted/60 rounded p-1">
            <div className="font-medium tabular-nums">{tokens(Number(v))}</div>
            <div className="text-muted-foreground">{k}</div>
          </div>
        ))}
      </div>
      <Bar
        value={u.cost_usd}
        max={b.max_cost_usd}
        label={
          <>
            <span>cost</span>
            <span className="tabular-nums">
              {usd(u.cost_usd)} / {usd(b.max_cost_usd)}
            </span>
          </>
        }
      />
      <Bar
        value={s.step}
        max={b.max_steps}
        label={
          <>
            <span>steps</span>
            <span className="tabular-nums">
              {s.step} / {b.max_steps}
            </span>
          </>
        }
      />
      <Bar
        value={wall}
        max={b.max_wall_clock_s}
        label={
          <>
            <span title="agent time; operator waits excluded (ADR-014)">wall clock (agent)</span>
            <span className="tabular-nums">
              {duration(wall)} / {duration(b.max_wall_clock_s)}
            </span>
          </>
        }
      />
      <div className="text-muted-foreground text-xs">
        operator wait {duration(s.waiting_s)}
        {s.waiting_since ? ' + waiting now' : ''} · {u.llm_calls} LLM calls
        {u.cache_write_tokens > 0 ? ` · cache writes ${tokens(u.cache_write_tokens)}` : ''}
      </div>
      {s.budget_warnings.length > 0 && (
        <div className="flex gap-1">
          {s.budget_warnings.map((w) => (
            <Pill key={w} tone="warn">
              {w} warning
            </Pill>
          ))}
        </div>
      )}
      <ContextBar layers={s.context.last_layers} />
      {s.context.compactions > 0 && (
        <div className="text-muted-foreground text-xs">
          {s.context.compactions} compaction(s), last {tokens(s.context.last_tokens_before ?? 0)} →{' '}
          {tokens(s.context.last_tokens_after ?? 0)}
        </div>
      )}
      <div className="flex flex-col gap-0.5 text-xs">
        {Object.entries(u.by_role).map(([role, r]) => (
          <div key={role} className="flex justify-between">
            <span className="text-muted-foreground">{role}</span>
            <span className="tabular-nums">
              {r.calls} calls · {usd(r.cost_usd)}
            </span>
          </div>
        ))}
      </div>
    </Panel>
  )
}

/** `mercury:mercury-3@medium` -> name, model, effort. */
function parseSpec(spec: string): { name: string; model: string; effort: string | null } {
  const at = spec.indexOf(':')
  const name = at >= 0 ? spec.slice(0, at) : spec
  const rest = at >= 0 ? spec.slice(at + 1) : ''
  const [model, effort] = rest.split('@')
  return { name, model: model ?? '', effort: effort ?? null }
}

export function Providers({ s }: { s: RunState }) {
  const chains = s.provider_chains as unknown as Record<string, string[]>
  return (
    <Panel title="Providers">
      {Object.entries(chains).map(([role, specs]) => (
        <div key={role} className="flex flex-col gap-1">
          <div className="text-muted-foreground text-xs">{role}</div>
          <div className="flex flex-wrap gap-1">
            {specs.map((spec, i) => {
              const { name, model } = parseSpec(spec)
              const st = s.providers[`${role}:${name}`]
              const active = s.active_providers[role] === name
              return (
                <Pill
                  key={spec}
                  tone={st ? statusTone(st.state) : 'muted'}
                  title={`${model}${st?.last_error ? ` · last error: ${st.last_error}` : ''}`}
                  className={active ? 'ring-1 ring-sky-500' : ''}
                >
                  {i + 1}. {name} · {st ? st.state : 'unused'}
                  {active ? ' · active' : ''}
                </Pill>
              )
            })}
          </div>
        </div>
      ))}
    </Panel>
  )
}
