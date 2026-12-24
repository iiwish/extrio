import { useQuery } from '@tanstack/react-query'
import { Activity, ArrowRight, CalendarDays, Check, CircleAlert, ClipboardCheck, Clock3, Database, Layers3, Pause, Plus, RefreshCw, Server, ShieldCheck, X } from 'lucide-react'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { api } from '@/api/client'
import type { OverviewSummary, ScheduleEvent, SourceHealth } from '@/api/types'
import { useAuth } from '@/features/auth/auth-gate'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { collectorDisplayName } from '@/features/collectors/collector-presentation'
import { day, Spark, stamp, Throughput, time } from './throughput'

type WindowKey = keyof OverviewSummary['throughputSeries']
const sourceUrl = (id: string) => '/collectors/' + encodeURIComponent(id)

function Health({ rows }: { rows: SourceHealth[] }) {
  const { t, i18n } = useTranslation('home')
  return <section className="monitor health">
    <header><Server/><h2>{t('health.title')}</h2><Link to="/collectors">{t('health.all')} <ArrowRight/></Link></header>
    {!rows.length ? <p>{t('health.empty')}</p> : <div className="health-scroll"><table>
      <thead><tr><th>#</th>{['source','last','records','rate','state'].map(k => <th key={k}>{t('health.' + k)}</th>)}</tr></thead>
      <tbody>{rows.map((row, i) => {
        const name = collectorDisplayName(row.name)
        return <tr key={row.collectorId}>
          <td>{i + 1}</td>
          <td><Link to={sourceUrl(row.collectorId)} title={name + ' · ' + row.host}>{name}{name !== row.host && <small>{row.host}</small>}</Link></td>
          <td>{row.lastRunAt ? stamp(row.lastRunAt) : '—'}</td>
          <td>{row.recentRecords.toLocaleString(i18n.language)}</td>
          <td><div className="health-rate"><span>{Array.from({ length: 14 }, (_, n) => {
            const status = row.recentStatuses[n - 14 + row.recentStatuses.length]
            return <i key={n} className={status} title={status && t('state.' + status)}/>
          })}</span>{row.healthRate === null ? '—' : Math.round(row.healthRate * 100) + '%'}</div></td>
          <td><span className={'tag ' + row.status}>{t('state.' + (row.limitReached && row.status === 'partial' ? 'limited' : row.status))}</span></td>
        </tr>
      })}</tbody>
    </table></div>}
  </section>
}

const marks = { completed: Check, running: Activity, paused: Pause, failed: X, scheduled: Clock3 }

function Event({ event, now }: { event: ScheduleEvent, now: string }) {
  const { t } = useTranslation('home')
  const { state, scheduledAt, recordsCount } = event
  const Mark = marks[state]
  const minutes = Math.ceil((Date.parse(scheduledAt) - Date.parse(now)) / 60000)
  const detail = state === 'scheduled'
    ? minutes <= 0 ? t('schedule.due') : t('schedule.in', { hours: Math.floor(minutes / 60), minutes: minutes % 60 })
    : state === 'paused' ? event.host : t('schedule.records', { count: recordsCount })
  return <Link className={'event ' + state} to={sourceUrl(event.collectorId) + '?section=config'}>
    <i><Mark/></i><time dateTime={scheduledAt}>{day(now) !== day(scheduledAt) && <small>{day(scheduledAt)}</small>}{time(scheduledAt)}</time>
    <span title={event.name + ' · ' + event.host}><b>{collectorDisplayName(event.name)}</b><small>{detail}</small></span>
    <span className={'tag ' + state}>{t('state.' + state)}</span>
  </Link>
}

function Schedule({ data }: { data: OverviewSummary }) {
  const { t } = useTranslation('home')
  const first = data.attention[0]
  return <section className="monitor schedule">
    <header><CalendarDays/><h2>{t('schedule.title')}</h2><small>{t('schedule.zone')}</small></header>
    {data.incidentCount > 0 && first && <Link className="incident" to={data.incidentCount > 1 ? '/collectors' : sourceUrl(first.collectorId) + (first.reason === 'delivery_failed' ? '?tab=delivery' : first.reason === 'run_failed' ? '' : '?section=config')}>
      <CircleAlert/>{t('schedule.incidents', { count: data.incidentCount })} · {t('reasons.' + first.reason)}<ArrowRight/>
    </Link>}
    {data.dailySchedule.length ? <div className="events">{data.dailySchedule.map(event =>
      <Event key={event.collectorId + event.scheduledAt + event.state} event={event} now={data.generatedAt}/>)}</div> : <p>{t('schedule.empty')}</p>}
  </section>
}

export function HomePage() {
  const { t, i18n } = useTranslation('home')
  const { user, isSandbox } = useAuth()
  const canManage = user.role === 'administrator' || user.role === 'engineer'
  const [range, setRange] = useState<WindowKey>('runs24h')
  const query = useQuery({ queryKey: ['overview', 'summary'], queryFn: ({ signal }) => api.overviewSummary(50, signal), refetchInterval: 60000 })
  const runtime = useQuery({ queryKey: ['runtime', user.id, user.role, isSandbox], queryFn: api.runtime, enabled: canManage || isSandbox, refetchInterval: 60000, retry: false })
  const slots = runtime.data?.slots
  const data = query.data
  const points = data?.throughputSeries?.[range]
  const counts = data?.[range]
  const format = (n: number) => n.toLocaleString(i18n.language)
  return <div className="page-frame operations">
    <div className="board-actions">
      <div role="group" aria-label={t('trend.periodAria')}>
        {(['runs24h','runs7d'] as const).map(key => <button key={key} aria-pressed={range === key} onClick={() => setRange(key)}>{t('range.' + key)}</button>)}
      </div>
      <span>{data && t('snapshot', { time: time(data.generatedAt) })}</span>
      <Button variant="outline" size="icon-sm" aria-label={t('common:action.refresh')} disabled={query.isFetching} onClick={() => {
        void query.refetch()
        if (canManage) void runtime.refetch()
      }}><RefreshCw className={query.isFetching ? 'animate-spin' : ''}/></Button>
      {canManage && <Button asChild><Link to="/collectors/new"><Plus/>{t('action.newCollector')}</Link></Button>}
    </div>
    {(query.isError || (data && !points)) && <div className="dashboard-error" role="alert"><CircleAlert/>{t('error.loadFailed')}</div>}
    {query.isLoading && <Skeleton className="h-28" aria-label={t('common:state.loading')}/>}
    {data && points && counts && <>
      <section className="kpis" aria-label={t('kpi.ariaLabel')}>
        <Link to="/collectors"><h2><Layers3/>{t('kpi.active')}</h2>
          <strong>{format(data.activeCollectorCount)} <em>/ {format(data.collectorCount)}</em></strong>
          <small>{t('kpi.rate', { rate: data.collectorCount ? Math.round(data.activeCollectorCount / data.collectorCount * 100) + '%' : '—' })}</small>
          <Spark values={points.map(p => p.activeSources)} label={t('kpi.sourcesTrend')}/>
        </Link>
        <Link to="/items"><h2><ShieldCheck/>{t('kpi.verified')}</h2>
          <strong>{format(data.verifiedRecordsTotal)}</strong>
          <small>{data.rulesVerified ? <span className="tag healthy"><Check/>{t('kpi.signed')}</span> : t('kpi.accepted')}</small>
          <Spark values={points.map(p => p.records)} label={t('trend.records')}/>
        </Link>
        <article><h2><ClipboardCheck/>{t('kpi.pending')}</h2>
          <strong><Link to="/proposals">{format(data.pendingProposalsCount)} <em>{t('kpi.review')} →</em></Link></strong>
          <small><Link className={data.incidentCount ? 'failed' : ''} to="/collectors">{t('kpi.issues', { count: data.incidentCount })}</Link>
            <Link className={counts.partial ? 'partial' : ''} to="/runs?status=attention">{t('trend.partial', { count: counts.partial })}</Link></small>
          <Spark values={points.map(p => p.partialRuns + p.failedRuns)} label={t('kpi.attentionTrend')}/>
        </article>
        <article><h2><Database/>DuckDB · {t('kpi.analytics')}</h2>
          <strong>{t(data.analyticsReady ? 'kpi.ready' : 'kpi.waiting')} <em>{t('kpi.rows', { rows: format(data.analyticsRows) })}</em></strong>
          <small>{slots ? `HTTP ${slots.http.used}/${slots.http.limit} · Browser ${slots.browser.used}/${slots.browser.limit}` : t('kpi.snapshot')}</small>
          <Spark values={points.map(p => p.succeededRuns)} label={t('kpi.successTrend')}/>
        </article>
      </section>
      <div className="board-grid">
        <section className="monitor trend">
          <header><Activity/><h2>{t('trend.title')}</h2><Link to="/runs">{t('trend.viewRuns')} <ArrowRight/></Link></header>
          <div className="legend"><span>{t('trend.records')} {format(points.reduce((sum,p) => sum + p.records, 0))}</span>
            <span>{t('trend.partial', { count: counts.partial })}</span><span>{t('trend.failed', { count: counts.failed })}</span>
            {!counts.total && <small>{t('trend.empty')}</small>}</div>
          <Throughput key={range} points={points}/>
        </section>
        <Health rows={data.sourceHealth}/>
        <Schedule data={data}/>
      </div>
    </>}
  </div>
}
