import { useMutation, useQuery } from '@tanstack/react-query'
import { Download, ExternalLink, LoaderCircle, RefreshCw, Search, X } from 'lucide-react'
import { useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { ApiRequestError, api, exportItemsDownload, type ItemSummary, type ItemsQuery } from '@/api/client'
import type { ExportFormat, HarvestItem } from '@/api/types'
import { filteredPage } from '@/lib/filtered-page'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { RetryItem } from './retry-item'
import { QueryError } from '@/components/query-error'
import './item-preview.css'
import { ListWorkspace } from '@/components/list-workspace'
import { useListQuery } from '@/lib/use-list-query'
import { publishedTimeLabel, readableContent } from '@/lib/content-presentation'
import { collectorDisplayName, collectorSourceLabel } from '@/features/collectors/collector-presentation'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { useAuth } from '@/features/auth/auth-gate'
import { useWorkspaceLink } from '@/lib/workspace-navigation'

export function ItemsPage() {
  const { t } = useTranslation('items')
  const { isSandbox } = useAuth()
  const [searchParams] = useSearchParams()
  const search = searchParams.get('q') ?? ''
  const decision = searchParams.get('decision') ?? 'all'
  const source = searchParams.get('source') ?? 'all'
  const collector = searchParams.get('collector') ?? 'all'
  const filters: ItemsQuery = {
    view: 'entities',
    collectorId: collector === 'all' ? undefined : collector,
    sourceHost: source === 'all' ? undefined : source,
    decision: decision === 'all' ? undefined : decision,
    q: search.trim() || undefined,
  }
  const collection = searchParams.get('collection') ?? 'all'
  const collections = useQuery({ queryKey: ['collections', 'item-options'], queryFn: api.collections })
  const [selected, select] = useState('')
  const list = useListQuery({
    queryKey: ['items', 'entities', filters, collection],
    queryFn: async ({ page, limit }, signal) => {
      const load = (index: number, size: number) => api.itemSummaries(filters, index, size, signal)
      if (collection === 'all') return load(page, limit)
      return filteredPage<ItemSummary>(page, limit, 200, load, row => row.collectionAttribution?.collectionId === collection)
    },
  })
  const { query } = list
  const items = query.data?.items ?? []
  const active = items.find(row => row.id === selected) ?? items[0]
  const firstPage = query.data
  const facets = firstPage && 'facets' in firstPage ? firstPage.facets : undefined
  const sources = facets?.sourceHosts ?? [...new Set(items.map(item => item.sourceHost))]
  const collectors = facets?.collectors ?? [...new Map(items.map(item => [item.collectorId, item.collectorName])).entries()].map(([id, name]) => ({ id, name }))

  function updateParam(key: string, value: string, emptyValue = 'all') {
    list.updateParams({ [key]: !value || value === emptyValue ? null : value })
  }

  const exportMutation = useMutation({
    mutationFn: async (format: ExportFormat) => {
      const blob = await exportItemsDownload({
        ...filters, format, collectionId: collection === 'all' ? undefined : collection,
      })
      return { blob, format }
    },
    onSuccess: ({ blob, format }) => {
      const url = URL.createObjectURL(blob)
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = `extrio-items-${new Date().toISOString().slice(0, 10)}.${format}`
      document.body.append(anchor)
      anchor.click()
      anchor.remove()
      URL.revokeObjectURL(url)
    },
  })

  return (
    <ListWorkspace className="page-frame entity-page items-page" label={t('list.aria')}
      count={firstPage?.total} loading={query.isLoading} refreshing={query.isFetching} failed={query.isError} resetKey={searchParams.toString()}
      pagination={list.pagination}
      preview={active ? <ItemPreview key={active.id} id={active.id} /> : null}
      toolbar={<div role="group" className="filter-card items-filter-card" aria-label={t('toolbar.aria')}>
        <div className="filter-cluster">
          <Select value={collection} onValueChange={value => updateParam('collection', value)}>
            <SelectTrigger size="sm" aria-label={t('toolbar.collection')}><SelectValue placeholder={t('toolbar.collection')} /></SelectTrigger>
            <SelectContent><SelectItem value="all">{t('toolbar.collection')}</SelectItem>
              {collections.data?.map(row => <SelectItem key={row.id} value={row.id}>{row.name}</SelectItem>)}
            </SelectContent>
          </Select>
          <Select value={source} onValueChange={(value) => updateParam('source', value)}><SelectTrigger size="sm" aria-label={t('toolbar.sourceAria')}><SelectValue placeholder={t('toolbar.allSources')} /></SelectTrigger><SelectContent><SelectItem value="all">{t('toolbar.allSources')}</SelectItem>{sources.map((host) => <SelectItem key={host} value={host}>{host}</SelectItem>)}</SelectContent></Select>
          <Select value={collector} onValueChange={(value) => updateParam('collector', value)}><SelectTrigger size="sm" aria-label={t('toolbar.collectorAria')}><SelectValue placeholder={t('toolbar.allCollectors')} /></SelectTrigger><SelectContent><SelectItem value="all">{t('toolbar.allCollectors')}</SelectItem>{collectors.map(({ id, name }) => <SelectItem key={id} value={id}>{collectorDisplayName(name)}</SelectItem>)}</SelectContent></Select>
          <div className="segmented" role="group" aria-label={t('toolbar.decisionAria')}>
            <Button aria-pressed={decision === 'all'} variant={decision === 'all' ? 'secondary' : 'ghost'} size="sm" onClick={() => updateParam('decision', 'all')}>{t('toolbar.decisionAll')}</Button>
            <Button aria-pressed={decision === 'accepted'} variant={decision === 'accepted' ? 'secondary' : 'ghost'} size="sm" onClick={() => updateParam('decision', 'accepted')}>{t('common:status.accepted')}</Button>
            <Button aria-pressed={decision === 'rejected'} variant={decision === 'rejected' ? 'secondary' : 'ghost'} size="sm" onClick={() => updateParam('decision', 'rejected')}>{t('detail.rejected')}</Button>
          </div>
        </div>
        <div className="items-filter-actions">
          <div className="toolbar-search items-search"><Search /><Input value={search} maxLength={500} onChange={(event) => updateParam('q', event.target.value, '')} placeholder={t('toolbar.searchPlaceholder')} aria-label={t('toolbar.searchAria')} />{search && <Button variant="ghost" size="icon-sm" aria-label={t('common:action.clearSearch')} title={t('common:action.clearSearch')} onClick={() => updateParam('q', '', '')}><X /></Button>}</div>
          <Button variant="outline" size="icon-sm" aria-label={t('common:action.refresh')} title={t('common:action.refresh')} disabled={query.isFetching} onClick={() => void query.refetch()}><RefreshCw /></Button>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="outline" size="sm" disabled={exportMutation.isPending || isSandbox} title={isSandbox ? t('common:sandbox.readOnlyNotice') : undefined} aria-label={t('export.aria')}>
                {exportMutation.isPending ? <LoaderCircle className="animate-spin" /> : <Download />}{t('export.title')}
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem onSelect={() => exportMutation.mutate('duckdb')}>{t('export.duckdb')}</DropdownMenuItem>
              <DropdownMenuItem onSelect={() => exportMutation.mutate('parquet')}>{t('export.parquet')}</DropdownMenuItem>
              <DropdownMenuItem onSelect={() => exportMutation.mutate('csv')}>{t('export.csv')}</DropdownMenuItem>
              <DropdownMenuItem onSelect={() => exportMutation.mutate('jsonl')}>{t('export.jsonl')}</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>}
      notices={<><QueryError error={collections.error} onRetry={() => void collections.refetch()} retrying={collections.isFetching} />{exportMutation.error && (
        <Alert variant="destructive" className="mb-3">
          <AlertTitle>{t('export.title')}</AlertTitle>
          <AlertDescription>
            {exportMutation.error instanceof ApiRequestError && exportMutation.error.code === 'EXPORT_TOO_LARGE'
              ? t('export.tooLarge')
              : exportMutation.error instanceof ApiRequestError && exportMutation.error.code === 'EXPORT_BUSY'
                ? t('export.busy')
                : t('export.failed', { message: exportMutation.error.message })}
          </AlertDescription>
        </Alert>
      )}

      {query.error && <Alert variant="destructive"><AlertTitle>{t('list.loadFailed')}</AlertTitle><AlertDescription>{query.error.message}</AlertDescription><Button variant="outline" size="sm" disabled={query.isFetching} onClick={() => query.refetch()}><RefreshCw />{t('list.retry')}</Button></Alert>}</>}>
      <h1 className="sr-only">{t('common:nav.items')}</h1>
      {query.isLoading && Array.from({ length: 6 }, (_, index) => <Skeleton className="item-list-skeleton" key={index} />)}
      {items.map(item => <button key={item.id} className="workspace-row" aria-pressed={active.id === item.id} onClick={() => select(item.id)}>
        <strong>{item.title || item.sourceHost}</strong>
        {item.decision === 'rejected' && <span className="item-rejected">{t('detail.rejected')}</span>}
        <small>{item.collectorDeleted && <>{t('collectors:management.deleted')} · </>}{collectorSourceLabel(item.collectorName, item.sourceHost)}</small>
        <time>{publishedTimeLabel(item.publishedAt, item.observedAt)?.slice(0, 10)}</time>
      </button>)}
      {query.isSuccess && !items.length && <div className="card-empty">{t('list.empty')}</div>}
    </ListWorkspace>
  )
}

function ItemPreview({ id }: { id: string }) {
  const { t } = useTranslation('items')
  const link = useWorkspaceLink()
  const query = useQuery({ queryKey: ['item', id], queryFn: () => api.item(id) })
  const item = query.data
  const body = useMemo(() => readableContent(item?.content ?? '').text, [item?.content])
  const resolution = item?.lineage.documentResolution
  const reason = item?.rejectionReason || (typeof resolution?.error === 'string' && resolution.error)
  const content = item && <>
    <p className="preview-body">{body || t('detail.bodyMissing')}</p>
    <details><summary>{t('detail.fields')}</summary>
      <dl>
        {Object.entries(item.extractedData ?? { buyer: item.buyer, region: item.region, budget: item.budget }).map(([key, value]) =>
          <div key={key}><dt>{key}</dt><dd>{typeof value === 'string' ? value : JSON.stringify(value)}</dd></div>)}
        <div><dt>Run</dt><dd><Link to={link(`/runs/${item.lineage.runId}`)}>{item.lineage.runId}</Link></dd></div>
        <div><dt>Rule Version</dt><dd>{item.lineage.ruleVersion}</dd></div>
        <div><dt>Entity key</dt><dd>{item.entityKey}</dd></div>
      </dl>
      {resolution && <pre>{JSON.stringify(resolution, null, 2)}</pre>}
    </details>
  </>
  return <article className="workspace-preview item-preview" aria-label={t('detail.bodyView')}>
    {query.isLoading && <Skeleton className="h-48" />}
    <QueryError error={query.error} onRetry={() => void query.refetch()} retrying={query.isFetching} />
    {item && <>
      <header>
        <h2>{item.title || item.listTitle || item.sourceHost}</h2>
        <div>{collectorSourceLabel(item.collectorName, item.sourceHost)} · {t('detail.publishedAt')} {publishedTimeLabel(item.publishedAt, t('common:dataValue.missing'))}</div>
        <div className="flex gap-4">
          <a href={item.sourceUrl} target="_blank" rel="noreferrer">{t('detail.openSource')} <ExternalLink size={13} /></a>
          <Link to={link(`/items/${id}`)}>{t('common:subnav.itemDetail')} →</Link>
        </div>
      </header>
      {item.decision === 'rejected' ? <Tabs defaultValue="quality">
        <TabsList variant="line"><TabsTrigger value="quality">{t('detail.diagnosis')}</TabsTrigger><TabsTrigger value="content">{t('detail.content')}</TabsTrigger></TabsList>
        <TabsContent value="quality">
          <section className="item-diagnosis">
            <strong>{reason || t('detail.qualityGateRejected')}</strong>
            <p>{reason === 'pdf_image_requires_review' ? t('detail.pdf') : t('detail.explanation')}</p>
            <RetryItem key={item.id} item={item} />
            {item.listTitle !== item.title && <p>{t('detail.listTitle')} · {item.listTitle}</p>}
            {item.collectorDeleted ? t('collectors:management.deleted') :
              <Link to={link(`/collectors/${item.collectorId}?section=rule`)}>{t('detail.repair')} →</Link>}
          </section>
        </TabsContent>
        <TabsContent value="content">{content}</TabsContent>
      </Tabs> : content}
    </>}
  </article>
}

export function latestEntities(items: HarvestItem[]) {
  const latest = new Map<string, HarvestItem>()
  for (const item of items) {
    const key = `${item.collectorId}:${item.entityKey}`
    const current = latest.get(key)
    if (!current || item.observedAt > current.observedAt) latest.set(key, item)
  }
  return [...latest.values()].sort((left, right) => right.observedAt.localeCompare(left.observedAt))
}
