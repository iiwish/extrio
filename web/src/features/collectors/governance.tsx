import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Plus, RefreshCw } from 'lucide-react'
import { api, ApiRequestError } from '@/api/client'
import type { Site, SiteNetworkInput } from '@/api/types'
import { ListWorkspace } from '@/components/list-workspace'
import { QueryError } from '@/components/query-error'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { useListQuery } from '@/lib/use-list-query'
import { SiteScheduleDialog } from './site-schedule'
import { scheduleLabel } from './frequency'
import { EffectiveRate, NetworkFields, validRates } from './source-network'

export function SourceTabs({ active, createPath = '/collectors/new' }: { active: 'sources' | 'sites' | 'clusters' | 'batches'; createPath?: string }) {
  const { t } = useTranslation('collectors')
  return <nav className="mb-2 flex items-center gap-1 border-b pb-2" aria-label={t('common:nav.collectors')}>
    {(['sources', 'sites', 'clusters', 'batches'] as const).map(key =>
      <Button asChild key={key} variant={active === key ? 'secondary' : 'ghost'} size="sm">
        <Link aria-current={active === key ? 'page' : undefined} to={key === 'sources' ? '/collectors' : '/collectors?view=' + key}>{t(key === 'batches' ? 'batch.view' : 'sites.' + key)}</Link>
      </Button>)}
    <Button className="ml-auto" asChild size="sm"><Link to={createPath}><Plus />{t('list.create')}</Link></Button>
  </nav>
}

type Action = { host: string; kind: 'pause' | 'resume' } | { host: string; kind: 'network'; input: SiteNetworkInput }

async function execute(action: Action) {
  if (action.kind === 'network') return api.updateSiteNetwork(action.host, action.input)
  return action.kind === 'pause' ? api.pauseSite(action.host) : api.resumeSite(action.host)
}

export function Governance({ clusters }: { clusters: boolean }) {
  const { t, i18n } = useTranslation('collectors')
  const { t: detail } = useTranslation('collectorDetail')
  const [scheduleSite, setScheduleSite] = useState<Site>()
  const client = useQueryClient()
  const [windowHours, setHours] = useState(24)
  const [host, setHost] = useState('')
  const [health, setHealth] = useState('all')
  const [errorCode, setError] = useState('')
  const [site, setSite] = useState<Site>()
  const [rateReset, setRateReset] = useState(0)
  const [draft, setDraft] = useState<SiteNetworkInput>({})
  const filters = { windowHours, host: host.trim() || undefined }
  const list = useListQuery({
    enabled: !clusters, queryKey: ['sites', filters, health],
    queryFn: (page, signal) => api.sites({ ...page, ...filters, health }, signal),
  })
  const failures = useQuery({
    enabled: clusters, queryKey: ['failure-clusters', filters, errorCode],
    queryFn: ({ signal }) => api.failureClusters({ ...filters, errorCode: errorCode.trim() || undefined }, signal),
  })
  const query = clusters ? failures : list.query
  const action = useMutation<Awaited<ReturnType<typeof execute>>, Error, Action>({
    mutationFn: execute,
    onSuccess: () => {
      setSite(undefined)
      for (const key of ['sites', 'collectors', 'collector', 'overview']) void client.invalidateQueries({ queryKey: [key] })
    },
  })
  const code = action.error instanceof ApiRequestError ? action.error.code : undefined
  const message = code === 'SITE_NOT_FOUND' ? t('sites.missing')
    : code === 'ACCESS_PROFILE_REQUIRES_STATIC_ENDPOINT' ? t('settings:network.bound') : action.error?.message
  const result = action.data
  const status = result && ('pausedCount' in result ? t('sites.paused', result)
    : 'resumedCount' in result ? t('sites.resumed', result) : t('sites.updated', result))
  const view = clusters ? 'clusters' : 'sites'
  const pause = (host: string, disabled = false) => <Button size="xs" variant="outline" disabled={disabled || action.isPending}
    onClick={() => action.mutate({ host, kind: 'pause' })}>{t(clusters ? 'sites.stop' : 'sites.pause')}</Button>
  const select = 'h-8 rounded-md border bg-card px-2 text-xs'
  const columns = clusters ? ['host', 'error', 'failures', 'latest', 'actions'] : ['host', 'count', 'schedules', 'runs', 'egress', 'actions']
  return <ListWorkspace showSummary={false} className="page-frame governance-page" label={t('sites.' + view)} resetKey={JSON.stringify([filters, health, errorCode, list.resetKey])}
    pagination={clusters ? undefined : list.pagination} count={clusters ? failures.data?.items.length : list.query.data?.pagination.total}
    loading={query.isLoading} refreshing={query.isFetching} failed={query.isError}
    toolbar={<>
      <SourceTabs active={view} />
      <div className="flex min-w-0 items-center gap-2" onChange={() => list.updateParams({ page: null }, true)}>
        <Input className="h-8 max-w-60" maxLength={253} aria-label={t('sites.host')} placeholder={t(clusters ? 'sites.exact' : 'sites.search')} value={host} onChange={e => setHost(e.target.value)} />
        {clusters ? <Input className="h-8 max-w-52" maxLength={100} aria-label={t('sites.code')} placeholder={t('sites.code')} value={errorCode} onChange={e => setError(e.target.value)} />
          : <select className={select} aria-label={t('sites.health')} value={health} onChange={e => setHealth(e.target.value)}>
            {['all','healthy','degraded','failing','idle'].map(key => <option key={key} value={key}>{t('sites.' + key)}</option>)}
          </select>}
        <select className={select} aria-label={t('sites.window')} value={windowHours} onChange={e => setHours(Number(e.target.value))}>
          {[24,72,168].map(h => <option key={h} value={h}>{t('sites.w' + h)}</option>)}
        </select>
        <Button variant="outline" size="icon-sm" disabled={query.isFetching} aria-label={t('common:action.refresh')} onClick={() => void query.refetch()}><RefreshCw /></Button>
      </div>
    </>}
    notices={<>
      <QueryError error={query.error} onRetry={() => void query.refetch()} retrying={query.isFetching} />
      {!site && action.error && <p role="alert">{message}</p>}
      {status && <p role="status" className="text-sm">{status}</p>}
    </>}>
    <table className="w-full table-fixed text-left text-[13px] tabular-nums [&_td]:px-2 [&_td]:py-1.5 [&_td]:wrap-anywhere [&_small]:block [&_small]:text-xs [&_small]:text-muted-foreground">
      <thead className="sticky top-0 bg-muted text-xs text-muted-foreground"><tr>{columns.map(key =>
        <th className="px-2 py-2 font-medium" key={key} style={{ width: key === 'actions' ? (clusters ? 154 : i18n.language === 'en' ? 242 : 174) : key === 'host' || key === 'schedules' ? '19%' : key === 'count' || key === 'runs' ? '9%' : undefined }}>{t('sites.' + key)}</th>)}</tr></thead>
      <tbody>
        {!clusters && list.query.data?.items.map(row => <tr className="border-b hover:bg-muted/40" key={row.host}>
          <td><strong>{row.host}</strong><small>{t('sites.' + row.health)}</small></td>
          <td>{row.collectorCount}<small>{t('sites.auth', { n: row.authenticatedCollectorCount })}</small></td>
          <td>{row.activeScheduleCount} / {row.pausedScheduleCount}
            {row.scheduleSummary && <>
              {row.scheduleSummary.overdueCount > 0 && <span className="ml-2 text-destructive">{t('sites.overdue', { n: row.scheduleSummary.overdueCount })}</span>}
              <small>{row.scheduleSummary.cronExpression === 'mixed' ? t('sites.mixed') : row.scheduleSummary.cronExpression ? scheduleLabel(row.scheduleSummary.cronExpression, detail) : '—'}</small>
              <small>{t('sites.next', { time: row.scheduleSummary.nextRunAt ? new Date(row.scheduleSummary.nextRunAt).toLocaleString(i18n.language, { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone: 'Asia/Shanghai' }) : '—' })}</small>
            </>}
          </td>
          <td>{row.recentRuns}<small>{row.successRate === null ? '—' : row.successRate.toLocaleString(i18n.language, { style: 'percent', maximumFractionDigits: 1 })}</small></td>
          <td>{row.egressSummary === 'direct' ? '—' : row.egressSummary === 'mixed' ? t('sites.mixed') : row.egressSummary}{row.rateLimitOverrideCount > 0 && <small>{t('sites.limited', { n: row.rateLimitOverrideCount })}</small>}<EffectiveRate limit={row.effectiveRateLimit} /></td>
          <td><div className="grid grid-cols-2 gap-1">{pause(row.host, !row.activeScheduleCount)}
            <Button size="xs" variant="outline" disabled={action.isPending || !row.pausedScheduleCount} onClick={() => action.mutate({ host: row.host, kind: 'resume' })}>{t('sites.resume')}</Button>
            <Button size="xs" variant="outline" disabled={action.isPending} onClick={() => { action.reset(); setScheduleSite(row) }}>{t('sites.frequency')}</Button>
            <Button size="xs" variant="ghost" disabled={action.isPending} onClick={() => { action.reset(); setDraft({}); setSite(row) }}>{t('sites.network')}</Button>
          </div></td>
        </tr>)}
        {clusters && failures.data?.items.map(row => <tr className="border-b hover:bg-muted/40" key={JSON.stringify([row.host,row.errorCode])}>
          <td><strong>{row.host}</strong></td>
          <td>{row.errorCode}<small>{row.sampleErrorMessage}</small></td>
          <td>{row.failureCount}<small>{t('sites.affected', { n: row.affectedCollectorCount })}</small></td>
          <td>{new Date(row.latestFailedAt).toLocaleString(i18n.language)}</td>
          <td><Link className="mb-1 block text-primary underline" to={'/runs/' + encodeURIComponent(row.sampleRunId)}>{t('sites.sample')}</Link>{pause(row.host)}</td>
        </tr>)}
      </tbody>
    </table>
    {query.data?.items.length === 0 && <p className="p-8 text-center text-sm text-muted-foreground">{t('sites.empty')}</p>}
    {scheduleSite && <SiteScheduleDialog site={scheduleSite} close={() => setScheduleSite(undefined)} />}
    {site && <Dialog open onOpenChange={open => { if (!open && !action.isPending) { action.reset(); setSite(undefined) } }}>
      <DialogContent>
        <DialogHeader><DialogTitle>{t('sites.network')}</DialogTitle><DialogDescription className="wrap-anywhere">{t('sites.scope', site)}</DialogDescription></DialogHeader>
        <NetworkFields effective={site.effectiveRateLimit} key={rateReset} bound={site.authenticatedCollectorCount > 0} keep={t('sites.keep')} disabled={action.isPending}
          policy={draft.egressPolicy} rates={draft.rateLimitOverride} change={patch => setDraft({ ...draft, ...patch, ...(
            patch.rateLimitOverride === null ? { rateLimitOverride: undefined } : {}
          ) })} />
        <Button variant="outline" disabled={action.isPending} onClick={() => { setRateReset(n => n + 1); setDraft({ ...draft, rateLimitOverride: null }) }}>{t('sites.clear')}</Button>
        {action.error && <p role="alert">{message}</p>}
        <Button disabled={action.isPending || (!draft.egressPolicy && draft.rateLimitOverride === undefined) || !validRates(draft.rateLimitOverride)}
          onClick={() => action.mutate({ host: site.host, kind: 'network', input: draft })}>{t(draft.rateLimitOverride === null ? 'sites.applyClear' : 'sites.apply')}</Button>
      </DialogContent>
    </Dialog>}
  </ListWorkspace>
}
