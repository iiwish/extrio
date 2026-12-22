import { AlertTriangle, Check, Circle, Clock3, X } from 'lucide-react'
import type { ComponentType } from 'react'
import type { CollectorStatus, ItemDecision, RunStatus } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { cn } from '@/lib/utils'
import { statusLabel, statusTone } from '@/lib/status'

const toneClasses = {
  neutral: 'border-border bg-muted text-muted-foreground',
  info: 'border-(--primary-border) bg-accent text-primary',
  success: 'border-(--success-border) bg-(--success-soft) text-success',
  warning: 'border-(--warning-border) bg-(--warning-soft) text-warning',
  danger: 'border-(--destructive-border) bg-(--destructive-soft) text-destructive',
}

const toneIcons: Record<keyof typeof toneClasses, ComponentType<{ className?: string }>> = {
  neutral: Circle,
  info: Clock3,
  success: Check,
  warning: AlertTriangle,
  danger: X,
}

export function StatusBadge({ status }: { status: CollectorStatus | RunStatus | ItemDecision }) {
  const tone = statusTone(status)
  const Icon = toneIcons[tone]
  return (
    <Badge variant="outline" className={cn('gap-1 rounded-md px-1.5 py-0.5 font-medium', toneClasses[tone])}>
      <Icon className="size-3" aria-hidden="true" />
      {statusLabel(status)}
    </Badge>
  )
}
