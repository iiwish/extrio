import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '@/api/client'
import type { ScheduleSummary, Site, SiteSchedulePolicy } from '@/api/types'
import { QueryError } from '@/components/query-error'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { sourceLocationLabel } from './collector-presentation'
import { FrequencyFields, cronForDraft, scheduleDraft, scheduleLabel } from './frequency'

type Source = { id: string; name: string; location: string; summary: ScheduleSummary }

async function sourcesFor(host: string, signal: AbortSignal) {
  const matches = new Map<string, Source>()
  for (let page = 1; ; page++) {
    const result = await api.collectorsPage({ lifecycle: 'active', page, limit: 200, q: host }, signal)
    for (const row of result.items) {
      if (row.sourceHost.trim().toLowerCase().replace(/\.+$/, '') === host && row.lifecycle !== 'archived' && row.scheduleSummary) {
        matches.set(row.id, { id: row.id, name: row.name, location: sourceLocationLabel(row.sourceUrl, host), summary: row.scheduleSummary })
      }
    }
    if (page >= (result.pagination?.totalPages ?? 1)) return [...matches.values()]
  }
}

export function SiteScheduleDialog({ site, close }: { site: Site; close: () => void }) {
  const { t } = useTranslation('collectors')
  const { t: detail } = useTranslation('collectorDetail')
  const client = useQueryClient()
  const { host, scheduleSummary } = site
  const sources = useQuery({
    queryKey: ['site-schedule', host], gcTime: 0, staleTime: Infinity,
    queryFn: ({ signal }) => sourcesFor(host, signal),
  })
  const [ids, setIds] = useState<string[]>([])
  const [draft, setDraft] = useState(() => scheduleDraft({ enabled: true,
    cronExpression: scheduleSummary?.cronExpression && scheduleSummary.cronExpression !== 'mixed' ? scheduleSummary.cronExpression : '0 8 * * *',
  }))
  const [stagger, setStagger] = useState('0')
  const rows = sources.data ?? []
  const byId = new Map(rows.map(row => [row.id, row]))
  const cronExpression = cronForDraft(draft)
  const parts = cronExpression.split(/\s+/)
  const staggerMinutes = Number(stagger)
  const validStagger = Number.isInteger(staggerMinutes) && staggerMinutes >= 0 && (staggerMinutes === 0 ||
    (/^\d{1,2}$/.test(parts[0]) && Number(parts[0]) + staggerMinutes < 60))
  const offsets = new Map(ids.map((id, i) => [id, Math.floor(i * (staggerMinutes + 1) / ids.length)]))
  const save = useMutation({
    mutationFn: (input: SiteSchedulePolicy) => api.updateSiteSchedule(host, input),
    onSuccess: () => {
      for (const key of ['sites', 'collectors', 'collector', 'overview']) void client.invalidateQueries({ queryKey: [key] })
    },
  })
  const locked = save.isPending || save.isSuccess
  return <Dialog open onOpenChange={open => { if (!open && !save.isPending) close() }}>
    <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-xl">
      <DialogHeader><DialogTitle>{t('sites.frequency')}</DialogTitle>
        <DialogDescription className="wrap-anywhere">{host} · {t('sites.preserve')}</DialogDescription>
      </DialogHeader>
      <fieldset disabled={locked} className="grid min-w-0 gap-3 text-sm">
        <div className="schedule-controls">
          <FrequencyFields draft={draft} setDraft={setDraft} />
          <label><span>{t('sites.stagger')}</span><Input type="number" min={0} max={59} value={stagger} onChange={e => setStagger(e.target.value)} /></label>
          <label><span>{detail('schedule.timezone')}</span><Input readOnly value="Asia/Shanghai" /></label>
        </div>
        <p className="wrap-anywhere text-xs text-muted-foreground">{cronExpression} · {t('sites.staggerHint')}</p>
        {!validStagger && <p role="alert" className="text-destructive">{t('sites.invalidStagger')}</p>}
        <QueryError error={sources.error} onRetry={() => void sources.refetch()} />
        {sources.isLoading ? t('common:state.loading') : sources.isSuccess && <>
          <label className="flex items-center gap-2"><input type="checkbox" checked={!!ids.length && ids.length === rows.length}
            disabled={!rows.length || rows.length > 500} onChange={e => setIds(e.target.checked ? rows.map(row => row.id) : [])} />
            {t('sites.selected', { n: ids.length, total: rows.length })}</label>
          <div className="max-h-48 overflow-y-auto rounded-md border">
            {rows.map(({ id, name, location, summary }) => <label key={id} className="flex items-center gap-2 border-b px-2 py-1.5 last:border-0">
              <input type="checkbox" checked={ids.includes(id)} disabled={ids.length >= 500 && !ids.includes(id)}
                onChange={e => setIds(e.target.checked ? [...ids, id] : ids.filter(item => item !== id))} />
              <span className="grid min-w-0 flex-1"><span className="truncate" title={name}>{name}</span>
                <small className="truncate text-muted-foreground" title={location}>{location}</small></span>
              {validStagger && staggerMinutes > 0 && offsets.has(id) && <code className="text-xs text-primary">+{offsets.get(id)} min</code>}
              <small className="max-w-40 truncate" title={summary.cronExpression}>{scheduleLabel(summary.cronExpression, detail)}</small>
              <small>{summary.enabled ? detail('schedule.autoEnabled') : detail('schedule.manualOnly')}</small>
            </label>)}
          </div>
        </>}
      </fieldset>
      {save.error && <p role="alert">{save.error.message}</p>}
      {save.data && <p role="status">{t('sites.updated', save.data)}</p>}
      {!!save.data?.conflicts.length && <div role="alert" className="text-sm text-destructive">{t('sites.conflict')}
        {save.data.conflicts.map(item => <p key={item.collectorId}>{byId.get(item.collectorId)?.name} · {item.collectorId} · v{item.expectedRevision} → {item.actualRevision === null ? '—' : 'v' + item.actualRevision}</p>)}
      </div>}
      {save.isSuccess ? <Button onClick={close}>{t('common:action.close')}</Button> :
        <Button disabled={!ids.length || locked || !validStagger || parts.length !== 5 || (!draft.time && !['custom','every_6h'].includes(draft.preset))}
          onClick={() => save.mutate({ items: ids.map(collectorId => ({ collectorId, expectedRevision: byId.get(collectorId)!.summary.revision })),
            cronExpression, timezone: 'Asia/Shanghai', staggerMinutes, preserveEnabled: true })}>{t('sites.apply')}</Button>}
    </DialogContent>
  </Dialog>
}
