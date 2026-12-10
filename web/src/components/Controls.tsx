// Operator controls: mode selector (audited PUT /mode), pause / resume / cancel, steer box
// (answers the pending question when there is one), inject fault, simulate provider outage.
// Every call carries the operator name. Under VITE_MOCK=1 the mock backend answers.

import { useState } from 'react'
import { Pause, Play, Send, Square } from 'lucide-react'
import { Panel, Pill } from '@/components/bits'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { api, errorText } from '@/lib/api'
import type { ControlAction } from '@/lib/api'
import { FAULT_NAMES, RUN_MODES } from '@/lib/events'
import type { FaultName, RunMode } from '@/lib/events'
import { runHref } from '@/lib/hooks'
import type { RunState } from '@/lib/state'

function useAction() {
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<string | null>(null)
  const run = <T,>(p: () => Promise<T>, ok: (r: T) => string) => {
    setBusy(true)
    setNote(null)
    p()
      .then((r) => setNote(ok(r)))
      .catch((e: unknown) => setNote(errorText(e)))
      .finally(() => setBusy(false))
  }
  return { busy, note, run }
}

export function ModeSelector({ s, operator }: { s: RunState; operator: string }) {
  const a = useAction()
  return (
    <Panel title="Mode" action={<Pill tone="muted">audited</Pill>}>
      <div className="flex gap-1">
        {RUN_MODES.map((m: RunMode) => (
          <Button
            key={m}
            size="xs"
            variant={s.mode === m ? 'default' : 'outline'}
            disabled={a.busy || s.terminal || s.mode === m}
            onClick={() =>
              a.run(
                () => api.setMode(s.run_id, { mode: m, operator }),
                (r) => (r.changed ? `mode change to ${r.mode} requested` : 'no change'),
              )
            }
          >
            {m}
          </Button>
        ))}
      </div>
      {a.note && <div className="text-xs">{a.note}</div>}
    </Panel>
  )
}

/** Fault picker and "Inject fault" (sim only; kind answers 409). Opens the run it starts. */
export function FaultInjector({ operator }: { operator: string }) {
  const fault = useAction()
  const [faultName, setFaultName] = useState<FaultName>('bad_deploy_oom')
  return (
    <div className="flex flex-col gap-1">
      <div className="flex gap-1.5">
        <select
          className="h-7 min-w-0 flex-1 rounded-md border px-1.5 text-xs"
          value={faultName}
          onChange={(e) => setFaultName(e.target.value as FaultName)}
          aria-label="fault"
        >
          {FAULT_NAMES.map((f) => (
            <option key={f}>{f}</option>
          ))}
        </select>
        <Button
          size="sm"
          variant="outline"
          disabled={fault.busy}
          onClick={() =>
            fault.run(
              () => api.injectFault({ fault: faultName, operator }),
              (r) => {
                if (r.run?.run_id) location.hash = runHref(r.run.run_id)
                return r.run ? `run ${r.run.result}: ${r.run.run_id ?? 'debouncing'}` : 'fault injected, no run'
              },
            )
          }
        >
          Inject fault
        </Button>
      </div>
      {fault.note && <div className="text-xs">{fault.note}</div>}
    </div>
  )
}

export function Controls({ s, operator }: { s: RunState; operator: string }) {
  const ctl = useAction()
  const steer = useAction()
  const outage = useAction()
  const [text, setText] = useState('')
  const providers = Array.from(
    new Set(Object.values(s.provider_chains as unknown as Record<string, string[]>).flat().map((x) => x.split(':')[0])),
  )
  const [provider, setProvider] = useState(providers[0] ?? 'mercury')
  const q = s.pending_question

  const control = (action: ControlAction) =>
    ctl.run(
      () => api.control(s.run_id, action, { operator }),
      (r) => `${action}: ${r.changed ? 'requested' : 'no change'} (status ${r.status})`,
    )

  return (
    <Panel title="Controls">
      <div className="flex flex-wrap gap-1.5">
        <Button
          size="sm"
          variant="outline"
          disabled={ctl.busy || s.terminal || s.status === 'paused' || s.pause_requested}
          onClick={() => control('pause')}
        >
          <Pause /> Pause
        </Button>
        <Button
          size="sm"
          variant="outline"
          disabled={ctl.busy || (s.terminal && !s.retryable) || (s.status !== 'paused' && !s.pause_requested && !s.retryable)}
          onClick={() => control('resume')}
        >
          <Play /> Resume
        </Button>
        <Button
          size="sm"
          variant="destructive"
          disabled={ctl.busy || s.terminal || s.cancel_requested}
          onClick={() => {
            if (confirm('Cancel this run? Applied actions are not reverted.')) control('cancel')
          }}
        >
          <Square /> Cancel
        </Button>
      </div>
      {(s.pause_requested || s.cancel_requested) && (
        <div className="text-xs text-amber-800">
          {s.cancel_requested ? 'cancel' : 'pause'} requested; takes effect at the next step boundary
        </div>
      )}
      {ctl.note && <div className="text-xs">{ctl.note}</div>}

      <div className="flex flex-col gap-1">
        <div className="text-muted-foreground text-xs">
          {q ? `answer to ${q.tool_call_id}: ${q.question}` : 'steer (delivered at the next model call)'}
        </div>
        <Textarea
          className="min-h-16 text-xs"
          value={text}
          maxLength={4000}
          disabled={s.terminal}
          onChange={(e) => setText(e.target.value)}
          aria-label="steer message"
        />
        <Button
          size="sm"
          className="self-start"
          disabled={steer.busy || s.terminal || text.trim() === ''}
          onClick={() =>
            steer.run(
              () =>
                api.message(s.run_id, {
                  text: text.trim(),
                  operator,
                  answers_tool_call_id: q?.tool_call_id ?? null,
                }),
              (r) => {
                setText('')
                return `queued as #${r.seq}`
              },
            )
          }
        >
          <Send /> {q ? 'Answer' : 'Send'}
        </Button>
        {s.queued_messages.length > 0 && (
          <div className="text-muted-foreground text-xs">{s.queued_messages.length} message(s) queued</div>
        )}
        {steer.note && <div className="text-xs">{steer.note}</div>}
      </div>

      <div className="flex flex-col gap-1 border-t pt-2">
        <div className="text-muted-foreground text-xs">demo (sim only)</div>
        <FaultInjector operator={operator} />
        <div className="flex gap-1.5">
          <select
            className="h-7 min-w-0 flex-1 rounded-md border px-1.5 text-xs"
            value={provider}
            onChange={(e) => setProvider(e.target.value)}
            aria-label="provider"
          >
            {providers.map((p) => (
              <option key={p}>{p}</option>
            ))}
          </select>
          {[true, false].map((enabled) => (
            <Button
              key={String(enabled)}
              size="sm"
              variant="outline"
              disabled={outage.busy}
              onClick={() =>
                outage.run(
                  () => api.simulateOutage(provider, { operator, enabled }),
                  (r) => `${r.provider} outage ${r.enabled ? 'on' : 'off'} (${r.affected_roles.join(', ') || 'no roles'})`,
                )
              }
            >
              {enabled ? 'Outage' : 'Restore'}
            </Button>
          ))}
        </div>
        {outage.note && <div className="text-xs">{outage.note}</div>}
      </div>
    </Panel>
  )
}
