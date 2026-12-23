import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useWorkspaceLink } from '@/lib/workspace-navigation'
import { Link, useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { api } from '@/api/client'
import type { IntakeBatch } from '@/api/types'
import { Button } from '@/components/ui/button'

function Counts({ counts }: Pick<IntakeBatch, 'counts'>) {
  const { t } = useTranslation('collectors')
  return <span className="flex flex-wrap gap-3 text-xs text-muted-foreground">
    {(['total','created','exploring','readyForReview','failed','duplicate','invalid'] as const).filter(key => key === 'total' || counts[key]).map(key =>
      <span key={key} className={key === 'failed' ? 'text-destructive' : undefined}>{t('batch.' + key)} {counts[key]}</span>)}
  </span>
}

export function IntakeBatches() {
  const { t, i18n } = useTranslation('collectors')
  const workspaceLink = useWorkspaceLink()
  const [params, setParams] = useSearchParams()
  const id = params.get('batch') ?? ''
  const [page, setPage] = useState(1)
  const client = useQueryClient()
  function show(value: string) {
    const next = new URLSearchParams(params)
    next.set('view', 'batches')
    if (!value) next.delete('batch')
    else next.set('batch', value)
    setParams(next, { replace: true })
  }
  const list = useQuery({
    staleTime: 0, queryKey: ['intake-list', page], queryFn: () => api.intakeBatches(page), enabled: id === '',
    refetchInterval: query => query.state.data?.items.some(batch => batch.counts.exploring) ? 5000 : false,
  })
  const detail = useQuery({
    staleTime: 0, queryKey: ['intake', id], queryFn: () => api.intakeBatch(id!), enabled: Boolean(id),
    refetchInterval: query => query.state.data?.counts.exploring ? 5000 : false,
  })
  const retry = useMutation({
    mutationFn: api.retryFailedIntake,
    onSuccess: async batch => {
      await client.cancelQueries({ queryKey: ['intake', batch.id] })
      client.setQueryData(['intake', batch.id], batch)
      for (const key of ['intake-list', 'intake', 'collectors']) void client.invalidateQueries({ queryKey: [key] })
    },
  })
  const query = id ? detail : list
  const batch = detail.data
  return <section className="min-h-0 p-3">
        {batch && <h2 className="truncate py-2 text-sm font-semibold">{batch.name}</h2>}
        {id && <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" variant="outline" onClick={() => show('')}>{t('batch.back')}</Button>
          {batch && <Counts counts={batch.counts} />}
          {batch && batch.counts.failed > 1 && <Button size="sm" disabled={retry.isPending} onClick={() => retry.mutate(id)}>{t('batch.retryAll')}</Button>}
          {retry.variables === id && retry.error && <p role="alert">{retry.error.message}</p>}
        </div>}
        {query.isLoading && <p role="status">{t('batch.loading')}</p>}
        {query.error && <p role="alert">{query.error.message} <Button onClick={() => void query.refetch()}>{t('common:action.refresh')}</Button></p>}
        <div className="divide-y text-sm">
          {!id && list.data?.items.map(item => <button key={item.id} className="flex w-full flex-wrap items-center justify-between gap-2 px-2 py-2 text-left hover:bg-muted" onClick={() => show(item.id)}>
            <span className="min-w-0 truncate">{item.name} · {new Date(item.createdAt).toLocaleString(i18n.language)}</span><Counts counts={item.counts} />
          </button>)}
          {!id && list.data?.items.length === 0 && <p>{t('batch.empty')}</p>}
          {batch?.items.map(item => <div className="grid grid-cols-[minmax(0,1fr)_9rem_8rem] items-center gap-2 py-2" key={item.id}>
            <div className="break-all">{item.sourceUrl || '—'}{item.errorMessage && <p className="text-destructive">{item.errorMessage}</p>}</div>
            <span className={item.status === 'failed' ? 'text-destructive' : item.status === 'ready_for_review' ? 'text-warning' : 'text-muted-foreground'}>{t('batch.' + (item.status === 'ready_for_review' ? 'readyForReview' : item.status))}</span>
            {item.status === 'failed' && batch.counts.failed === 1 && <Button variant="outline" size="sm" disabled={retry.isPending} onClick={() => retry.mutate(id)}>{t('common:action.retry')}</Button>}
            {item.status === 'ready_for_review' && item.collectorId && <Link className="text-primary hover:underline" to={workspaceLink('/collectors/' + encodeURIComponent(item.collectorId) + '?section=rule')}>{t('batch.review')}</Link>}
          </div>)}
        </div>
        {!id && list.data && list.data.pagination.totalPages > 1 && <div className="flex items-center justify-end gap-2">
          <Button size="sm" disabled={page <= 1} onClick={() => setPage(page - 1)}>{t('batch.prev')}</Button>
          {page} / {list.data.pagination.totalPages}
          <Button size="sm" disabled={page >= list.data.pagination.totalPages} onClick={() => setPage(page + 1)}>{t('batch.next')}</Button>
        </div>}
  </section>
}
