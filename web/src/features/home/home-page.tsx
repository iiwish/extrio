import { useQuery } from '@tanstack/react-query'
import { ArrowRight, CheckCircle2, CircleAlert, Plus, RefreshCw } from 'lucide-react'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { api } from '@/api/client'
import type { OverviewSummary } from '@/api/types'
import { useAuth } from '@/features/auth/auth-gate'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { collectorDisplayName } from '@/features/collectors/collector-presentation'

type WindowKey = 'runs24h' | 'runs7d'

function attentionTarget(item: OverviewSummary['attention'][number]) {
  const source = `/collectors/${encodeURIComponent(item.collectorId)}`
  if (item.reason === 'needs_review') return source + '?section=rule'
  if (item.reason === 'partial' || item.reason === 'run_failed') return source
  return source + '?section=config'
}

export function HomePage() {
  const { t, i18n } = useTranslation('home')
  const { user } = useAuth()
  const [granularity, setGranularity] = useState<WindowKey>('runs24h')
  const overviewQuery = useQuery({ queryKey: ['overview', 'summary'], queryFn: () => api.overviewSummary(), refetchInterval: 60000 })
  const { data: overview, isLoading, isError: hasError } = overviewQuery
  const attentionItems = overview?.attention ?? []
  const week = overview?.runs7d
  const weekCompleted = week && week.successful + week.partial + week.failed
  const weekSuccessRate = week && weekCompleted ? Math.round(week.successful / weekCompleted * 100) : null
  const trendRange = t('range.' + granularity)
  const { total: trendRuns, successful: successfulRuns, partial: partialRuns, failed: failedRuns, trend: trendBuckets } =
    overview?.[granularity] ?? { total: 0, successful: 0, partial: 0, failed: 0, trend: [] }
  const completedRuns = successfulRuns + partialRuns + failedRuns
  const activeRuns = trendRuns - completedRuns
  const trendSuccessRate = completedRuns ? Math.round((successfulRuns / completedRuns) * 100) : null
  const maxRunVolume = Math.max(1, ...trendBuckets.map(bucket => bucket.total))
  const unavailable = t(overviewQuery.isLoading ? 'common:state.loading' : 'common:state.unavailable')

  function refresh() {
    void overviewQuery.refetch()
  }

  return (
    <div className="page-frame dashboard-page overview-dashboard overview-dashboard-board">
      <div className="overview-board-actions">
        <h1>{t('common:nav.overview')}</h1>
        <span className="overview-snapshot">{overview ? t('snapshot', { timezone: 'UTC', time: new Date(overview.generatedAt).toLocaleTimeString(i18n.language === 'en' ? 'en-GB' : 'zh-CN', {timeZone:'UTC',hour:'2-digit',minute:'2-digit'}) }) : unavailable}</span>
        <Button variant="outline" size="icon-sm" aria-label={t('common:action.refresh')} title={t('common:action.refresh')} disabled={overviewQuery.isFetching} onClick={refresh}><RefreshCw /></Button>
        {(user.role === 'administrator' || user.role === 'engineer') && <Button asChild><Link to="/collectors/new"><Plus />{t('action.newCollector')}</Link></Button>}
      </div>

      {hasError && <div className="dashboard-error" role="alert"><CircleAlert /><span>{t('error.loadFailed')}</span></div>}

      <section className="overview-kpi-strip" aria-label={t('kpi.ariaLabel')}>
        <div className="overview-kpi-primary"><span>{t('kpi.day')}</span><strong>{overview?.runs24h.total ?? '—'}</strong><small>{overview ? t('kpi.results', overview.runs24h) : unavailable}</small></div>
        <div><span>{t('kpi.weekSuccessRate')}</span><strong>{weekSuccessRate === null ? '—' : `${weekSuccessRate}%`}</strong><small>{week ? t('kpi.results', week) : unavailable}</small></div>
        <div><span>{t('kpi.active')}</span><strong>{overview ? `${overview.activeCollectorCount}/${overview.collectorCount}` : '—'}</strong><small>{overview ? t('kpi.schedules', overview) : unavailable}</small></div>
        <div><span>{t('attention.title')}</span><strong className={overview?.totalAttentionCount ? 'warning-text' : ''}>{overview?.totalAttentionCount ?? '—'}</strong><small>{overview ? t('kpi.breakers', overview) : unavailable}</small></div>
      </section>

      <div className="overview-board-grid">
        <section className="overview-panel overview-trend-panel" aria-labelledby="run-trend-heading">
          <header className="overview-panel-header overview-trend-header">
            <div><h2 id="run-trend-heading">{t('trend.title')}</h2><p>{t('trend.subtitle', { range: trendRange })}</p></div>
            <div className="overview-trend-actions">
              <div className="overview-period-control" role="group" aria-label={t('trend.periodAria')}>
                {(['runs24h', 'runs7d'] as const).map((option) => (
                  <button aria-pressed={granularity === option} className={granularity === option ? 'active' : ''} key={option} onClick={() => setGranularity(option)} type="button">{t('range.' + option)}</button>
                ))}
              </div>
              <Link to="/runs">{t('trend.viewRuns')} <ArrowRight /></Link>
            </div>
          </header>
          {overviewQuery.isLoading ? <OverviewSkeleton /> : !overview ? <p className="card-empty">{unavailable}</p> : trendRuns > 0 ? (
            <div className="overview-run-chart" role="group" aria-label={t('trend.chartAria', { range: trendRange, runs: trendRuns })}>
              <div className={`overview-chart-bars ${granularity}`}>
                {trendBuckets.map((bucket, index) => {
                  const height = bucket.total ? Math.max(10, Math.round(bucket.total / maxRunVolume * 100)) : 0
                  const label = granularity === 'runs24h' ? bucket.start.slice(11, 13) : bucket.start.slice(5, 10)
                  const title = t('trend.pointTitle', { ...bucket, title: bucket.start.slice(0, 16).replace('T', ' ') + ' UTC' })
                  return (
                    <div role="img" tabIndex={0} className="overview-chart-point" key={bucket.start} aria-label={title} title={title}>
                      <span className="overview-chart-bar" style={{ height: `${height}%` }}>
                        <i className="accepted" style={{ height: `${bucket.successful / (bucket.total || 1) * 100}%` }} />
                        <i className="rejected" style={{ height: `${(bucket.failed + bucket.partial) / (bucket.total || 1) * 100}%` }} />
                      </span>
                      <small>{granularity === 'runs24h' && index % 3 ? '' : label}</small>
                    </div>
                  )
                })}
              </div>
              <div className="overview-chart-legend"><span className="success"><i />{t('trend.success', { count: successfulRuns })}</span><span className="danger"><i />{t('trend.abnormal', { count: failedRuns + partialRuns })}</span></div>
            </div>
          ) : <OverviewEmpty title={t('trend.emptyTitle', { range: trendRange })} detail={t('trend.emptyDetail')} />}
        </section>

        <div className="overview-board-side">
          <section className="overview-panel overview-quality-panel" aria-labelledby="quality-heading">
            <header className="overview-panel-header"><div><h2 id="quality-heading">{t('quality.title')}</h2><p>{trendRange}</p></div><strong className={trendSuccessRate !== null && trendSuccessRate < 80 ? 'warning-text' : ''}>{trendSuccessRate === null ? '—' : `${trendSuccessRate}%`}</strong></header>
            <div className="overview-quality-body">
              <div role="img" aria-hidden={!overview} className="overview-quality-bar" aria-label={t('quality.barAria', { success: successfulRuns, partial: partialRuns, failed: failedRuns })}>
                {completedRuns > 0 && <><i className="success" style={{ width: `${(successfulRuns / completedRuns) * 100}%` }} /><i className="warning" style={{ width: `${(partialRuns / completedRuns) * 100}%` }} /><i className="danger" style={{ width: `${(failedRuns / completedRuns) * 100}%` }} /></>}
              </div>
              <div className="overview-quality-stats"><span><i className="success" />{t('quality.success')} <strong>{overview ? successfulRuns : '—'}</strong></span><span><i className="warning" />{t('quality.partial')} <strong>{overview ? partialRuns : '—'}</strong></span><span><i className="danger" />{t('quality.failed')} <strong>{overview ? failedRuns : '—'}</strong></span></div>
              {activeRuns > 0 && <p className="overview-active-runs">{t('quality.active', {count:activeRuns})}</p>}
              <div className="overview-quality-foot"><span>{t('trend.total')}</span><strong>{overview ? trendRuns : '—'}</strong></div>
            </div>
          </section>

          <section className="overview-panel overview-board-attention" aria-labelledby="attention-heading">
            <header className="overview-panel-header"><div><h2 id="attention-heading">{t('attention.title')}</h2><p>{isLoading ? t('attention.loading') : hasError ? t('common:state.unavailable') : overview?.totalAttentionCount ? t('attention.count', { count: overview.totalAttentionCount }) : t('attention.none')}</p></div><Link to="/collectors">{t('common:nav.collectors')} <ArrowRight /></Link></header>
            <div className="overview-board-alerts">
              {isLoading ? <OverviewSkeleton /> : attentionItems.slice(0, 3).map((item) => (
                <Link className="overview-board-alert" to={attentionTarget(item)} key={item.collectorId}>
                  <span className={`overview-severity ${item.reason === 'needs_review' ? 'warning' : 'danger'}`}><CircleAlert /></span>
                  <span><strong>{item.reason === 'delivery_failed' ? t('attention.deliveryFailed', { failures: item.deliveryFailureCount }) : t('reasons.' + item.reason)}</strong><small>{collectorDisplayName(item.name)} · {item.host}</small></span>
                  <ArrowRight />
                </Link>
              ))}
              {!isLoading && !hasError && attentionItems.length === 0 && <OverviewEmpty title={t('attention.emptyTitle')} detail={t('attention.emptyDetail')} />}
            </div>
          </section>
        </div>
      </div>
    </div>
  )
}

function OverviewSkeleton() {
  return <div className="overview-skeletons">{Array.from({ length: 3 }, (_, index) => <Skeleton key={index} className="h-14 w-full" />)}</div>
}

function OverviewEmpty({ title, detail }: { title: string; detail: string }) {
  return <div className="overview-empty"><CheckCircle2 /><span><strong>{title}</strong><small>{detail}</small></span></div>
}
