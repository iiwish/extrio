import { ScheduleFacts } from './schedule-facts'
import { Governance, SourceTabs } from './governance'
import { IntakeBatches } from './intake-batches'
import { useRef, useState } from 'react'
import { Popover } from 'radix-ui'
import {
  ArrowRight,
  Check,
  ChevronDown,
  Globe2,
  Search,
  RefreshCw,
  X,
} from 'lucide-react'
import { Link, useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { api } from '@/api/client'
import type { CollectorDetail, Run } from '@/api/types'
import { useAuth } from '@/features/auth/auth-gate'
import { collectorDisplayName } from './collector-presentation'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { QueryError } from '@/components/query-error'
import { ListWorkspace } from '@/components/list-workspace'
import { useListQuery } from '@/lib/use-list-query'
import { useWorkspaceLink } from '@/lib/workspace-navigation'
import { ArchivedBadge, CollectorManagement } from './collector-management'
import { activeRunStatuses, attentionRunStatuses, collectorAttention } from './collector-attention'

type CollectorFilter = 'all' | 'attention' | 'published'

export function CollectorsPage() {
  const { t } = useTranslation('collectors')
  const { user } = useAuth()
  const canCreateCollector = user.role === 'engineer' || user.role === 'administrator'
  const [searchParams] = useSearchParams()
  const lifecycle = searchParams.get('lifecycle') === 'archived' ? 'archived' : 'active'
  const requestedView = searchParams.get('view')
  const governance = canCreateCollector && (requestedView === 'sites' || requestedView === 'clusters')
  const filter: CollectorFilter = requestedView === 'attention' || requestedView === 'published' ? requestedView : 'all'
  const search = searchParams.get('q') ?? ''
  const collectionFilter = searchParams.get('collection') ?? 'all'
  const batches = canCreateCollector && (requestedView === 'batches' || searchParams.has('batch'))
  const list = useListQuery({ enabled: !governance && !batches, queryKey: ['collectors', 'list', lifecycle, filter, search, collectionFilter],
    queryFn: (page, signal) => api.collectorsPage({ ...page, lifecycle, view: filter, q: search.trim() || undefined, collectionId: collectionFilter === 'all' ? undefined : collectionFilter }, signal) })
  const { query } = list
  const collectors = query.data?.items ?? []
  const runsById = new Map((query.data?.latestRuns ?? []).map((run) => [run.id, run]))
  const latestRunFor = (collector: CollectorDetail) => collector.latestRunId ? runsById.get(collector.latestRunId) : undefined
  const collections = query.data?.collections ?? []
  const filtered = collectors
  const ready = Boolean(query.data)
  const count = (key: string) => query.data?.counts?.[key] ?? '—'
  function refresh() { void query.refetch() }
  const createCollectorPath = collectionFilter === 'all'
    ? '/collectors/new'
    : `/collectors/new?collection=${encodeURIComponent(collectionFilter)}`

  function updateParams(updates: Record<string, string | null>) {
    list.updateParams(updates)
  }

  function setFilter(next: CollectorFilter) {
    updateParams({ view: next === 'all' ? null : next })
  }

  if (batches) return <ListWorkspace className="page-frame" label={t('batch.view')} showSummary={false}
    toolbar={<SourceTabs active="batches" />} resetKey={searchParams.get('batch') ?? ''}><IntakeBatches /></ListWorkspace>
  if (governance) return <Governance key={requestedView} clusters={requestedView === 'clusters'} />
  return (
    <ListWorkspace className="page-frame entity-page collectors-page" label={t('list.aria')}
      count={query.data?.total} loading={query.isLoading} refreshing={query.isFetching} failed={query.isError} showSummary={false} resetKey={list.resetKey} pagination={list.pagination}
      notices={<QueryError error={query.error} onRetry={refresh} retrying={query.isFetching} />}
      toolbar={<div role="group" aria-label={t('list.toolbarAria')}>
        {canCreateCollector && <SourceTabs active="sources" createPath={createCollectorPath} />}
        <div className="filter-card collector-toolbar">
        <div className="segmented" role="group" aria-label={t('list.filterGroupAria')}>
          <Button aria-pressed={filter === 'all'} variant={filter === 'all' ? 'secondary' : 'ghost'} size="sm" onClick={() => setFilter('all')}>{t('list.filterAll')} <span>{count('all')}</span></Button>
          <Button aria-pressed={filter === 'attention'} variant={filter === 'attention' ? 'secondary' : 'ghost'} size="sm" onClick={() => setFilter('attention')}>{t('list.filterAttention')} <span>{count('attention')}</span></Button>
          <Button aria-pressed={filter === 'published'} variant={filter === 'published' ? 'secondary' : 'ghost'} size="sm" onClick={() => setFilter('published')}>{t('list.filterPublished')} <span>{count('published')}</span></Button>
        </div>
        <div className="collector-view-controls">
          <select className="management-lifecycle-select" aria-label={t('management.lifecycle')} value={lifecycle} onChange={event => updateParams({ lifecycle: event.target.value === 'active' ? null : 'archived' })}><option value="active">{t('management.active')}</option><option value="archived">{t('management.archived')}</option></select>
          <div className="toolbar-search source-list-search"><Search size={16} /><Input aria-label={t('list.search')} placeholder={t('list.search')} value={search} onChange={event => updateParams({q:event.target.value})} />{search && <Button variant="ghost" size="icon-sm" aria-label={t('common:action.clearSearch')} title={t('common:action.clearSearch')} onClick={() => updateParams({q:null})}><X /></Button>}</div>
          <CollectionCombobox value={collectionFilter} collections={collections} onValueChange={(value) => updateParams({ collection: value === 'all' ? null : value })} />
          <Button size="icon-sm" variant="outline" aria-label={t('common:action.refresh')} title={t('common:action.refresh')} disabled={query.isFetching} onClick={refresh}><RefreshCw /></Button>
        </div>
      </div></div>}>
      <h1 className="sr-only">{t('common:nav.collectors')}</h1>
      <div className="object-list collector-object-list">
        <div className="object-list-head collector-list-grid" aria-hidden="true">
          <span>{t('list.columns.collector')}</span><span>{t('list.columns.requirement')}</span><span>{t('list.columns.schedule')}</span><span>{t('list.columns.latestRun')}</span><span>{t('list.columns.delivery')}</span><span />
        </div>
        {query.isLoading && Array.from({ length: 5 }, (_, index) => <Skeleton className="collector-list-skeleton" key={index} />)}
        {!query.isLoading && filtered.map((collector) => <CollectorRow collector={collector} latestRun={latestRunFor(collector)} key={collector.id} />)}
        {ready && filtered.length === 0 && <div className="card-empty collector-list-empty">{t('list.empty')}</div>}
      </div>
    </ListWorkspace>
  )
}

function CollectionCombobox({ value, collections, onValueChange }: {
  value: string
  collections: Array<{ id: string; name: string; version: string }>
  onValueChange: (value: string) => void
}) {
  const { t } = useTranslation('collectors')
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const inputRef = useRef<HTMLInputElement>(null)
  const options = [{ id: 'all', name: t('list.requirement.all'), version: '' }, ...collections]
  const normalizedQuery = query.trim().toLocaleLowerCase()
  const filteredOptions = normalizedQuery
    ? options.filter((option) => `${option.name} ${option.version}`.toLocaleLowerCase().includes(normalizedQuery))
    : options
  const selected = options.find((option) => option.id === value) ?? options[0]

  function handleOpenChange(next: boolean) {
    setOpen(next)
    if (!next) setQuery('')
  }

  function selectCollection(id: string) {
    onValueChange(id)
    handleOpenChange(false)
  }

  return <Popover.Root open={open} onOpenChange={handleOpenChange}>
    <Popover.Trigger asChild>
      <Button className="collection-combobox-trigger" variant="outline" size="sm" role="combobox" aria-label={t('list.requirement.filterAria')} aria-expanded={open}>
        <span>{selected.name}</span><ChevronDown />
      </Button>
    </Popover.Trigger>
    <Popover.Portal>
      <Popover.Content className="collection-combobox-content" align="end" sideOffset={4} onOpenAutoFocus={(event) => { event.preventDefault(); inputRef.current?.focus() }}>
        <div className="collection-combobox-search"><Search /><Input ref={inputRef} value={query} onChange={(event) => setQuery(event.target.value)} placeholder={t('list.requirement.searchPlaceholder')} aria-label={t('list.requirement.searchAria')} /></div>
        <div className="collection-combobox-options" role="listbox" aria-label={t('list.requirement.listAria')}>
          {filteredOptions.map((option) => <button type="button" role="option" aria-selected={option.id === value} className="collection-combobox-option" onClick={() => selectCollection(option.id)} key={option.id}>
            <span><strong>{option.name}</strong></span>
            {option.id === value && <Check />}
          </button>)}
          {filteredOptions.length === 0 && <p className="collection-combobox-empty">{t('list.requirement.empty')}</p>}
        </div>
      </Popover.Content>
    </Popover.Portal>
  </Popover.Root>
}

function CollectorRow({ collector, latestRun }: { collector: CollectorDetail; latestRun?: Run }) {
  const { t } = useTranslation('collectors')
  const workspaceLink = useWorkspaceLink()
  const attention = collectorAttention(collector, latestRun)
  const inProgress = latestRun && activeRunStatuses.has(latestRun.status)
  const problem = latestRun && !inProgress && (attentionRunStatuses.has(latestRun.status) || latestRun.rejectedCount > 0)
  const notice = collector.pendingCollectionVersion ? t('home:attention.migration')
    : collector.status !== 'published' ? t('common:status.' + collector.status)
    : attention?.reason === 'checkPublish' ? t('list.nextStep.checkPublish') : null
  return <div className="collector-row-shell"><Link className="object-row collector-list-grid collector-list-row" to={workspaceLink(`/collectors/${collector.id}`)}>
    <span className="object-primary"><span className="source-icon"><Globe2 /></span><span>
      <strong>{collectorDisplayName(collector.name)}</strong>
      <small title={collector.sourceUrl}>{collector.sourceHost}{collector.egressPolicy && collector.egressPolicy.mode !== 'direct' && <> · {t('settings:network.' + collector.egressPolicy.mode)}</>}</small>
    </span></span>
    <span className="collector-list-collection"><strong title={collector.collectionName}>{collector.collectionName}</strong>
      {collector.lifecycle === 'archived' ? <ArchivedBadge /> : notice && <small className={collector.status === 'ready_review' || collector.pendingCollectionVersion ? 'needs-review' : ''}>{notice}</small>}
    </span>
    <span className="collector-list-fact"><ScheduleFacts summary={collector.scheduleSummary ?? collector.schedule} /></span>
    <span className={`collector-list-fact ${problem ? 'danger' : ''}`}>
      <strong>{latestRun ? t('common:status.' + latestRun.status) : collector.latestRunId ? t('common:state.unavailable') : t('list.run.none')}</strong>
      <small>{inProgress ? t('list.nextStep.runProgress') : latestRun ? t('list.run.acceptedRejected', { accepted: latestRun.acceptedCount, rejected: latestRun.rejectedCount })
        : collector.latestRunId ? t('list.nextStep.handleLatestRun') : attention?.reason === 'firstRun' ? t('list.nextStep.firstRun') : null}</small>
    </span>
    <span className={collector.deliverySummary?.failures ? 'text-destructive' : 'text-muted-foreground'}>{collector.deliverySummary?.failures ? t('home:attention.deliveryFailed', { ...collector.deliverySummary }) : '—'}</span>
    <ArrowRight className="row-arrow" />
  </Link><CollectorManagement collector={collector} /></div>
}
