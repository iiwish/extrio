import type { TFunction } from 'i18next'
import { ArrowRight, Bot, Clock3, PlayCircle, RefreshCw, Search, Sparkles, X } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from '@/api/client'
import type { AiRun, Run, RunPage, AiRunPage } from '@/api/types'
import { statusLabel } from '@/lib/status'
import { collectorDisplayName } from '@/features/collectors/collector-presentation'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { QueryError } from '@/components/query-error'
import { ListWorkspace } from '@/components/list-workspace'
import { useListQuery } from '@/lib/use-list-query'
import { useWorkspaceLink } from '@/lib/workspace-navigation'
import { runTimestamp } from '@/lib/content-presentation'

export function RunsPage() {
  const { t } = useTranslation('runs')
  const [searchParams] = useSearchParams()
  const view = searchParams.get('view') === 'ai' ? 'ai' : 'collection'
  const requestedFilter = searchParams.get('status') ?? 'all'
  const filter = (view === 'ai' ? ['all','running','attention','review'] : ['all','attention','succeeded']).includes(requestedFilter) ? requestedFilter : 'all'
  const search = searchParams.get('q') ?? ''
  const runsList = useListQuery({ queryKey: ['runs', 'list', filter, search], queryFn: (page, signal) => api.runsPage({ ...page, status: filter, q: search.trim() || undefined }, signal), enabled: view === 'collection' })
  const aiList = useListQuery({
    queryKey: ['ai-runs', 'list', filter, search],
    queryFn: (page, signal) => api.aiRunsPage({ ...page, status: filter, q: search.trim() || undefined }, signal),
    enabled: view === 'ai',
    refetchInterval: (current) => (current.state.data?.counts?.running ?? 0) > 0 ? 1000 : false,
  })

  function updateParam(key: 'view' | 'status' | 'q', value: string, emptyValue: string) {
    const list = view === 'ai' ? aiList : runsList
    list.updateParams({ [key]: !value || value === emptyValue ? null : value, ...(key === 'view' ? { status: null } : {}) })
  }

  return (
    <div className="page-frame entity-page runs-page list-page">
      <h1 className="sr-only">{t('title')}</h1>
      <Tabs value={view} onValueChange={(value) => updateParam('view', value, 'collection')} className="runs-view-tabs">
        <div className="run-workspace-nav runs-view-nav">
          <TabsList variant="line" aria-label={t('tabs.viewAria')}>
            <TabsTrigger value="collection"><PlayCircle />{t('tabs.collection')}</TabsTrigger>
            <TabsTrigger value="ai"><Sparkles />{t('tabs.ai')}</TabsTrigger>
          </TabsList>
        </div>
      </Tabs>

      {view === 'collection'
        ? <CollectionRunsView list={runsList} filter={filter} search={search} updateParam={updateParam} />
        : <AiRunsView list={aiList} filter={filter} search={search} updateParam={updateParam} />}
    </div>
  )
}

type RunsList = ReturnType<typeof useListQuery<RunPage>>
type AiRunsList = ReturnType<typeof useListQuery<AiRunPage>>
type UpdateParam = (key: 'view' | 'status' | 'q', value: string, emptyValue: string) => void

function CollectionRunsView({ list, filter, search, updateParam }: { list: RunsList; filter: string; search: string; updateParam: UpdateParam }) {
  const { t } = useTranslation('runs')
  const { query } = list
  const filtered = query.data?.items ?? []
  const count = (key: string) => query.data?.counts?.[key] ?? '—'

  return <ListWorkspace label={t('list.aria')} count={query.data?.total} loading={query.isLoading} refreshing={query.isFetching} failed={query.isError} resetKey={list.resetKey} pagination={list.pagination}
    notices={<QueryError error={query.error} onRetry={() => void query.refetch()} retrying={query.isFetching} />}
    toolbar={<div role="group" className="filter-card runs-toolbar" aria-label={t('toolbar.aria')}>
      <div className="segmented" role="group" aria-label={t('toolbar.filterAria')}>
        <Button aria-pressed={filter === 'all'} variant={filter === 'all' ? 'secondary' : 'ghost'} size="sm" onClick={() => updateParam('status', 'all', 'all')}>{t('filter.all')} <span>{count('all')}</span></Button>
        <Button aria-pressed={filter === 'attention'} variant={filter === 'attention' ? 'secondary' : 'ghost'} size="sm" onClick={() => updateParam('status', 'attention', 'all')}>{t('filter.attention')} <span>{count('attention')}</span></Button>
        <Button aria-pressed={filter === 'succeeded'} variant={filter === 'succeeded' ? 'secondary' : 'ghost'} size="sm" onClick={() => updateParam('status', 'succeeded', 'all')}>{t('filter.succeeded')} <span>{count('succeeded')}</span></Button>
      </div>
      <RunToolbarActions refreshing={query.isFetching} search={search} onSearch={(value) => updateParam('q', value, '')} onRefresh={() => query.refetch()} label={t('toolbar.searchLabel')} placeholder={t('toolbar.searchPlaceholder')} />
    </div>}>
    <div className="object-list run-object-list">
      <div className="object-list-head run-grid" aria-hidden="true">
        <span>{t('list.colRun')}</span><span>{t('list.colStatus')}</span><span>{t('list.colTrigger')}</span><span>{t('list.output')}</span><span>{t('list.elapsed')}</span><span>{t('list.colTime')}</span><span />
      </div>
      {query.isLoading && Array.from({ length: 6 }, (_, index) => <Skeleton className="run-list-skeleton" key={index} />)}
      {filtered.map((run) => <RunRow run={run} key={run.id} />)}
      {query.data && filtered.length === 0 && <div className="card-empty run-list-empty">{t('list.empty')}</div>}
    </div>
  </ListWorkspace>
}

function AiRunsView({ list, filter, search, updateParam }: { list: AiRunsList; filter: string; search: string; updateParam: UpdateParam }) {
  const { t } = useTranslation('runs')
  const { query } = list
  const filtered = query.data?.items ?? []
  const count = (key: string) => query.data?.counts?.[key] ?? '—'

  return <ListWorkspace label={t('aiList.aria')} count={query.data?.total} loading={query.isLoading} refreshing={query.isFetching} failed={query.isError} resetKey={list.resetKey} pagination={list.pagination}
    notices={<QueryError error={query.error} onRetry={() => void query.refetch()} retrying={query.isFetching} />}
    toolbar={<div role="group" className="filter-card runs-toolbar" aria-label={t('toolbar.aiAria')}>
      <div className="segmented" role="group" aria-label={t('toolbar.aiFilterAria')}>
        <Button aria-pressed={filter === 'all'} variant={filter === 'all' ? 'secondary' : 'ghost'} size="sm" onClick={() => updateParam('status', 'all', 'all')}>{t('filter.all')} <span>{count('all')}</span></Button>
        <Button aria-pressed={filter === 'running'} variant={filter === 'running' ? 'secondary' : 'ghost'} size="sm" onClick={() => updateParam('status', 'running', 'all')}>{t('filter.running')} <span>{count('running')}</span></Button>
        <Button aria-pressed={filter === 'review'} variant={filter === 'review' ? 'secondary' : 'ghost'} size="sm" onClick={() => updateParam('status', 'review', 'all')}>{t('filter.review')} <span>{count('review')}</span></Button>
        <Button aria-pressed={filter === 'attention'} variant={filter === 'attention' ? 'secondary' : 'ghost'} size="sm" onClick={() => updateParam('status', 'attention', 'all')}>{t('filter.attention')} <span>{count('attention')}</span></Button>
      </div>
      <RunToolbarActions refreshing={query.isFetching} search={search} onSearch={(value) => updateParam('q', value, '')} onRefresh={() => query.refetch()} label={t('toolbar.aiSearchLabel')} placeholder={t('toolbar.aiSearchPlaceholder')} />
    </div>}>
    <div className="object-list run-object-list ai-run-object-list">
      <div className="object-list-head ai-run-grid" aria-hidden="true">
        <span>{t('aiList.colCollector')}</span><span>{t('aiList.colTask')}</span><span>{t('aiList.colStatus')}</span><span>{t('aiList.colResult')}</span><span>{t('aiList.colModelUsage')}</span><span>{t('aiList.colTime')}</span><span />
      </div>
      {query.isLoading && Array.from({ length: 5 }, (_, index) => <Skeleton className="run-list-skeleton" key={index} />)}
      {filtered.map((run) => <AiRunRow run={run} key={run.id} />)}
      {query.data && filtered.length === 0 && <div className="card-empty run-list-empty">{t('aiList.empty')}</div>}
    </div>
  </ListWorkspace>
}

function RunToolbarActions({ search, onSearch, onRefresh, label, placeholder, refreshing }: { search: string; onSearch: (value: string) => void; onRefresh: () => void; label: string; placeholder: string; refreshing: boolean }) {
  const { t } = useTranslation('runs')
  return <div className="runs-toolbar-actions">
    <div className="toolbar-search runs-search"><Search /><Input value={search} onChange={(event) => onSearch(event.target.value)} placeholder={placeholder} aria-label={label} />{search && <Button variant="ghost" size="icon-sm" aria-label={t('common:action.clearSearch')} title={t('common:action.clearSearch')} onClick={() => onSearch('')}><X /></Button>}</div>
    <span className="filter-context"><Clock3 />{t('toolbar.sortHint')}</span>
    <Button variant="outline" size="icon-sm" aria-label={t('common:action.refresh')} title={t('common:action.refresh')} disabled={refreshing} onClick={onRefresh}><RefreshCw /></Button>
  </div>
}

function RunRow({ run }: { run: Run }) {
  const { t, i18n } = useTranslation('runs')
  const workspaceLink = useWorkspaceLink()
  const failed = ['failed', 'timed_out', 'cancelled', 'auth_expired'].includes(run.status)
  return (
    <Link className={`object-row run-grid run-list-row ${failed ? 'has-error' : ''}`} to={workspaceLink(`/runs/${run.id}`)}>
      <span className="object-primary"><span><strong>{collectorDisplayName(run.collectorName)}</strong>{run.collectorDeleted && <small>{t('collectors:management.deleted')}</small>}</span></span>
      <span className={failed ? 'text-destructive' : run.status === 'partially_succeeded' ? 'text-warning' : run.status === 'succeeded' ? 'text-muted-foreground' : 'text-primary'}>{statusLabel(run.status)}</span>
      <span>{collectionTrigger(t, run)}</span>
      <span className="tabular-nums">{run.acceptedCount} / {run.rejectedCount}</span>
      <span>{run.duration}</span>
      <time dateTime={run.startedAtIso}>{runTimestamp(run, i18n.language)}</time>
      <ArrowRight className="row-arrow" />
    </Link>
  )
}

function AiRunRow({ run }: { run: AiRun }) {
  const { t } = useTranslation('runs')
  const workspaceLink = useWorkspaceLink()
  const failed = run.status === 'failed'
  return <Link className={`object-row ai-run-grid run-list-row ${failed ? 'has-error' : ''}`} to={workspaceLink(`/ai-runs/${run.id}`)}>
    <span className="object-primary"><span className="source-icon ai"><Bot /></span><span><strong>{collectorDisplayName(run.collectorName)}</strong>{run.collectorDeleted && <small>{t('collectors:management.deleted')}</small>}</span></span>
    <span className="ai-run-kind"><strong>{run.kind === 'rule_repair' ? t('aiRow.kindRuleRepair') : t('aiRow.kindRuleGeneration')}</strong></span>
    <AiStatusBadge run={run} />
    <span className="ai-run-result">{phaseLabel(t, run.phase)}</span>
    <span className="run-metric-cell"><strong>{formatTokens(run.modelSummary.totalTokens)}</strong></span>
    <span className="run-time-cell"><strong>{formatDateTime(run.createdAt)}</strong><small>{formatDuration(t, run.durationMs)}</small></span>
    <ArrowRight className="row-arrow" />
  </Link>
}

function AiStatusBadge({ run }: { run: AiRun }) {
  const { t } = useTranslation('runs')
  if (run.collectorDeleted && run.reviewStatus === 'ready_review') return <span>{t('aiStatus.completed')}</span>
  const active = ['queued', 'running', 'finalizing'].includes(run.status)
  const tone = run.status === 'failed' ? 'danger' : run.reviewStatus === 'ready_review' ? 'review' : active ? 'running' : 'success'
  const label = run.status === 'failed' ? t('aiStatus.failed') : run.reviewStatus === 'ready_review' ? t('aiStatus.readyReview') : active ? t('aiStatus.running') : run.reviewStatus === 'published' ? t('aiStatus.published') : t('aiStatus.completed')
  if (tone === 'success') return <span className="text-muted-foreground">{label}</span>
  return <Badge variant="outline" className={`ai-status-badge ${tone}`}><span />{label}</Badge>
}

function phaseLabel(t: TFunction, phase: AiRun['phase']) {
  return { queued: t('phase.queued'), fetching_list: t('phase.fetching_list'), analyzing_structure: t('phase.analyzing_structure'), discovering_details: t('phase.discovering_details'), fetching_details: t('phase.fetching_details'), compiling_rule: t('phase.compiling_rule'), validating: t('phase.validating'), finalizing: t('phase.finalizing'), completed: t('phase.completed') }[phase]
}

function formatDateTime(value: string) {
  return new Intl.DateTimeFormat('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }).format(new Date(value))
}

function formatDuration(t: TFunction, value: number | null) {
  if (value === null) return t('duration.running')
  if (value < 1000) return `${value}ms`
  return `${(value / 1000).toFixed(value < 10000 ? 1 : 0)}s`
}

function formatTokens(value: number) {
  return value >= 1000 ? `${(value / 1000).toFixed(1)}k` : String(value)
}

function collectionTrigger(t: TFunction, run: Run) {
  if (run.runPurpose === 'retry_rejected') return t('coverage.retryRun')
  if (run.recoveryBatchId) return t('list.recovery')
  if (run.actorType === 'agent') return 'Agent'
  // The collection API does not distinguish scheduled and manual starts.
  return t('list.unspecified')
}
