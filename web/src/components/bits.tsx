// Small shared pieces: pills, seq links, panels, bars, JSON blocks.

import type { ReactNode } from 'react'
import { cn } from '@/lib/utils'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { TONE_CLASS, scrollToSeq, statusTone } from '@/lib/format'
import type { Tone } from '@/lib/format'

export function Pill({
  children,
  tone,
  title,
  className,
}: {
  children: ReactNode
  tone?: Tone
  title?: string
  className?: string
}) {
  const t = tone ?? statusTone(typeof children === 'string' ? children : '')
  return (
    <Badge variant="outline" title={title} className={cn('font-normal', TONE_CLASS[t], className)}>
      {children}
    </Badge>
  )
}

export function SeqLink({ seq, label }: { seq: number; label?: string }) {
  return (
    <button
      type="button"
      className="font-mono text-xs text-sky-700 underline-offset-2 hover:underline"
      title={`scroll to event ${seq}`}
      onClick={() => scrollToSeq(seq)}
    >
      {label ?? `#${seq}`}
    </button>
  )
}

export function SeqLinks({ seqs }: { seqs: readonly number[] }) {
  if (seqs.length === 0) return <span className="text-muted-foreground text-xs">none</span>
  return (
    <span className="inline-flex flex-wrap gap-x-1.5">
      {seqs.map((s) => (
        <SeqLink key={s} seq={s} />
      ))}
    </span>
  )
}

export function Panel({
  title,
  action,
  children,
  className,
}: {
  title: ReactNode
  action?: ReactNode
  children: ReactNode
  className?: string
}) {
  return (
    <Card size="sm" className={className}>
      <CardHeader>
        <CardTitle className="flex items-center justify-between gap-2 text-sm">
          <span>{title}</span>
          {action}
        </CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-2">{children}</CardContent>
    </Card>
  )
}

export function Bar({
  value,
  max,
  label,
  warn = 0.8,
}: {
  value: number
  max: number
  label: ReactNode
  warn?: number
}) {
  const ratio = max > 0 ? Math.min(1, value / max) : 0
  const color = ratio >= 1 ? 'bg-red-500' : ratio >= warn ? 'bg-amber-500' : 'bg-emerald-500'
  return (
    <div className="flex flex-col gap-1">
      <div className="flex justify-between text-xs">{label}</div>
      <div className="bg-muted h-1.5 w-full overflow-hidden rounded">
        <div className={cn('h-full', color)} style={{ width: `${ratio * 100}%` }} />
      </div>
    </div>
  )
}

export function JsonBlock({ value, className }: { value: unknown; className?: string }) {
  return (
    <pre
      className={cn(
        'bg-muted/60 overflow-x-auto rounded p-2 font-mono text-xs whitespace-pre-wrap',
        className,
      )}
    >
      {JSON.stringify(value, null, 2)}
    </pre>
  )
}

export function Collapsible({
  summary,
  children,
  open,
}: {
  summary: ReactNode
  children: ReactNode
  open?: boolean
}) {
  return (
    <details open={open} className="group">
      <summary className="text-muted-foreground hover:text-foreground cursor-pointer text-xs select-none">
        {summary}
      </summary>
      <div className="mt-1">{children}</div>
    </details>
  )
}

export function KV({ k, children }: { k: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[7rem_1fr] gap-2 text-xs">
      <span className="text-muted-foreground">{k}</span>
      <span className="min-w-0 break-words">{children}</span>
    </div>
  )
}

/** Unified-diff text with +/- lines tinted. */
export function DiffView({ diff }: { diff: string }) {
  return (
    <pre className="overflow-x-auto rounded border font-mono text-xs leading-5">
      {diff.split('\n').map((line, i) => (
        <div
          key={i}
          className={cn(
            'px-2',
            line.startsWith('+++') || line.startsWith('---')
              ? 'text-muted-foreground bg-muted/60'
              : line.startsWith('+')
                ? 'bg-emerald-50 text-emerald-900'
                : line.startsWith('-')
                  ? 'bg-red-50 text-red-900'
                  : '',
          )}
        >
          {line || ' '}
        </div>
      ))}
    </pre>
  )
}
