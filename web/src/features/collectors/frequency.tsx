import type { Dispatch, SetStateAction } from 'react'
import type { TFunction } from 'i18next'
import { useTranslation } from 'react-i18next'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'

type SchedulePreset = 'every_6h' | 'daily' | 'weekdays' | 'weekly' | 'custom'

type ScheduleDraft = {
  enabled: boolean
  preset: SchedulePreset
  time: string
  weekday: string
  customCron: string
}

export function scheduleDraft(schedule: { enabled: boolean; cronExpression: string }): ScheduleDraft {
  const parts = schedule.cronExpression.trim().split(/\s+/)
  const fixed = parts.length === 5 && /^\d{1,2}$/.test(parts[0]) && Number(parts[0]) < 60
    && /^\d{1,2}$/.test(parts[1]) && Number(parts[1]) < 24 && parts[2] === '*' && parts[3] === '*'
  const time = fixed ? `${parts[1].padStart(2, '0')}:${parts[0].padStart(2, '0')}` : '08:00'
  const preset: SchedulePreset = schedule.cronExpression === '0 */6 * * *' ? 'every_6h'
    : !fixed ? 'custom' : parts[4] === '*' ? 'daily' : parts[4] === '1-5' ? 'weekdays'
    : /^[0-6]$/.test(parts[4]) ? 'weekly' : 'custom'
  return { enabled: schedule.enabled, preset, time, weekday: preset === 'weekly' ? parts[4] : '1', customCron: schedule.cronExpression }
}

export function cronForDraft(draft: ScheduleDraft) {
  if (draft.preset === 'every_6h') return '0 */6 * * *'
  if (draft.preset === 'custom') return draft.customCron.trim()
  const [hour = '8', minute = '0'] = draft.time.split(':')
  const day = draft.preset === 'weekdays' ? '1-5' : draft.preset === 'weekly' ? draft.weekday : '*'
  return `${Number(minute)} ${Number(hour)} * * ${day}`
}

export function scheduleLabel(cron: string, t: TFunction<'collectorDetail'>) {
  const { preset, time, weekday } = scheduleDraft({ enabled: true, cronExpression: cron })
  if (preset === 'every_6h') return t('schedule.every6h')
  if (preset === 'daily') return t('schedule.dailyAt', { time })
  if (preset === 'weekdays') return t('schedule.weekdaysAt', { time })
  if (preset === 'weekly') return t('schedule.weekdayAt', { weekday: t(`schedule.weekday.${weekday}`), time })
  const minutes = /^\*\/(\d+) \* \* \* \*$/.exec(cron)
  const hours = /^0 \*\/(\d+) \* \* \*$/.exec(cron)
  if (minutes && 60 % Number(minutes[1]) === 0) return t('schedule.everyMinutes', { n: minutes[1] })
  if (hours && 24 % Number(hours[1]) === 0) return t('schedule.everyHours', { n: hours[1] })
  return t('schedule.other')
}

export function FrequencyFields({ draft, setDraft }: { draft: ScheduleDraft; setDraft: Dispatch<SetStateAction<ScheduleDraft>> }) {
  const { t } = useTranslation('collectorDetail')
  return <>
    <label><span>{t('schedule.frequency')}</span><Select value={draft.preset} onValueChange={(value) => setDraft((currentDraft) => ({ ...currentDraft, preset: value as SchedulePreset }))} disabled={!draft.enabled}><SelectTrigger><SelectValue /></SelectTrigger><SelectContent><SelectItem value="every_6h">{t('schedule.every6h')}</SelectItem><SelectItem value="daily">{t('schedule.daily')}</SelectItem><SelectItem value="weekdays">{t('schedule.weekdays')}</SelectItem><SelectItem value="weekly">{t('schedule.weekly')}</SelectItem><SelectItem value="custom">{t('schedule.custom')}</SelectItem></SelectContent></Select></label>
    {draft.preset !== 'every_6h' && draft.preset !== 'custom' && <label><span>{t('schedule.time')}</span><Input type="time" value={draft.time} onChange={(event) => setDraft((currentDraft) => ({ ...currentDraft, time: event.target.value }))} disabled={!draft.enabled} /></label>}
    {draft.preset === 'weekly' && <label><span>{t('schedule.weekdayLabel')}</span><Select value={draft.weekday} onValueChange={(value) => setDraft((currentDraft) => ({ ...currentDraft, weekday: value }))} disabled={!draft.enabled}><SelectTrigger><SelectValue /></SelectTrigger><SelectContent><SelectItem value="1">{t('schedule.weekday.1')}</SelectItem><SelectItem value="2">{t('schedule.weekday.2')}</SelectItem><SelectItem value="3">{t('schedule.weekday.3')}</SelectItem><SelectItem value="4">{t('schedule.weekday.4')}</SelectItem><SelectItem value="5">{t('schedule.weekday.5')}</SelectItem><SelectItem value="6">{t('schedule.weekday.6')}</SelectItem><SelectItem value="0">{t('schedule.weekday.0')}</SelectItem></SelectContent></Select></label>}
    {draft.preset === 'custom' && <label className="schedule-custom-cron"><span>{t('schedule.cronExpression')}</span><Input className="selector-input" value={draft.customCron} onChange={(event) => setDraft((currentDraft) => ({ ...currentDraft, customCron: event.target.value }))} placeholder="0 8 * * *" disabled={!draft.enabled} /><small>{t('schedule.cronFormatHint')}</small></label>}
  </>
}
