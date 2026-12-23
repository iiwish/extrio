import { useTranslation } from 'react-i18next'
import type { ScheduleSummary } from '@/api/types'
import { scheduleLabel } from './frequency'

export function ScheduleFacts({ summary }: { summary: ScheduleSummary }) {
  const { t, i18n } = useTranslation('collectors')
  const { t: detail } = useTranslation('collectorDetail')
  const time = (value: string) => new Date(value).toLocaleString(i18n.language, {
    timeZone: summary.timezone, month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  })
  const { cronExpression, enabled, nextRunAt, pauseReason, overdue, lastSkippedAt, lastSkipReason } = summary
  const frequency = scheduleLabel(cronExpression, detail)
  const next = enabled ? t('sites.next', { time: nextRunAt ? time(nextRunAt) : '—' }) : detail('schedule.manualOnly')
  const skipped = lastSkipReason && t('sites.skipped', { reason: t('skip.' + lastSkipReason, { defaultValue: lastSkipReason }) })
  return <>
    <small className="truncate" title={frequency + ' · ' + next + ' · ' + summary.timezone}>
      {pauseReason && <b className="mr-1 rounded bg-muted px-1 text-destructive">{t('pause.' + pauseReason)}</b>}
      {overdue && <b className="mr-1 rounded bg-destructive/10 px-1 text-destructive">{t('sites.late')}</b>}
      {frequency}
    </small>
    {(!pauseReason || enabled) && <small className="truncate" title={next}>{next}</small>}
    {skipped && <small className="truncate" title={skipped + (lastSkippedAt ? ' · ' + time(lastSkippedAt) : '')}>{skipped}</small>}
  </>
}
