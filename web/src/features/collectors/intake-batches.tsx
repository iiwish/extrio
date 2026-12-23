import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { api } from '@/api/client'
import type { IntakeBatch } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'

function Counts({ counts }: Pick<IntakeBatch, 'counts'>) {
  const { t } = useTranslation('collectors')
  return <span className="flex flex-wrap gap-1">
    {(['total','created','exploring','readyForReview','failed','duplicate','invalid'] as const).map(key =>
      <Badge key={key} variant={key === 'failed' && counts.failed ? 'destructive' : 'outline'}>{t('batch.' + key)} {counts[key]}</Badge>)}
  </span>
}

export function IntakeBatches() {
  const { t, i18n } = useTranslation('collectors')
  const [params, setParams] = useSearchParams()
  const id = params.get('batch')
  const [page, setPage] = useState(1)
  const client = useQueryClient()
  function show(value: string | null) {
    const next = new URLSearchParams(params)
    if (value === null) next.delete('batch')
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
  return <>
    <Button size="sm" variant="outline" onClick={() => show('')}>{t('batch.title')}</Button>
    <Dialog open={id !== null} onOpenChange={open => { if (!open) show(null) }}>
      <DialogContent className="flex max-h-[85vh] flex-col gap-3 p-4 sm:max-w-[min(920px,92vw)]">
        <DialogHeader>
          <DialogTitle className="truncate pr-8">{batch?.name ?? t('batch.title')}</DialogTitle>
          <DialogDescription>{t('batch.hint')}</DialogDescription>
        </DialogHeader>
        {id && <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" variant="outline" onClick={() => show('')}>{t('batch.back')}</Button>
          {batch && <Counts counts={batch.counts} />}
          {!!batch?.counts.failed && <Button size="sm" disabled={retry.isPending} onClick={() => retry.mutate(id)}>{t('batch.retry')}</Button>}
          {retry.variables === id && retry.error && <p role="alert">{retry.error.message}</p>}
        </div>}
        {query.isLoading && <p role="status">{t('batch.loading')}</p>}
        {query.error && <p role="alert">{query.error.message} <Button onClick={() => void query.refetch()}>{t('common:action.refresh')}</Button></p>}
        <div className="divide-y overflow-y-auto text-sm">
          {!id && list.data?.items.map(item => <button key={item.id} className="flex w-full flex-wrap items-center justify-between gap-2 px-2 py-2 text-left hover:bg-muted" onClick={() => show(item.id)}>
            <span className="min-w-0 truncate">{item.name} · {new Date(item.createdAt).toLocaleString(i18n.language)}</span><Counts counts={item.counts} />
          </button>)}
          {!id && list.data?.items.length === 0 && <p>{t('batch.empty')}</p>}
          {batch?.items.map(item => <div className="grid grid-cols-[minmax(0,1fr)_9rem_8rem] items-center gap-2 py-2" key={item.id}>
            <div className="break-all">{item.sourceUrl || '—'}{item.errorMessage && <p className="text-destructive">{item.errorMessage}</p>}</div>
            <Badge variant="secondary">{t('batch.' + (item.status === 'ready_for_review' ? 'readyForReview' : item.status))}</Badge>
            {item.collectorId && <Link className="text-primary hover:underline" to={'/collectors/' + encodeURIComponent(item.collectorId) + '?section=rule'}>{t('batch.review')}</Link>}
          </div>)}
        </div>
        {!id && list.data && list.data.pagination.totalPages > 1 && <div className="flex items-center justify-end gap-2">
          <Button size="sm" disabled={page <= 1} onClick={() => setPage(page - 1)}>{t('batch.prev')}</Button>
          {page} / {list.data.pagination.totalPages}
          <Button size="sm" disabled={page >= list.data.pagination.totalPages} onClick={() => setPage(page + 1)}>{t('batch.next')}</Button>
        </div>}
      </DialogContent>
    </Dialog>
  </>
}
