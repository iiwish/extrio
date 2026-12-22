import { ListWorkspace } from '@/components/list-workspace'
import { DetailPanel } from '@/components/detail-panel'
import { Sheet, SheetContent, SheetTitle } from '@/components/ui/sheet'
import { useListQuery } from '@/lib/use-list-query'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { RefreshCw } from 'lucide-react'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { api, ApiRequestError } from '@/api/client'
import type { Proposal } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { useAuth } from '@/features/auth/auth-gate'
import './proposals.css'

const historyStates = ['executed', 'rejected', 'expired', 'failed', 'approved']
const pretty = (value: unknown) => JSON.stringify(value, null, 2)

function ProposalReview({ id }: { id: string }) {
  const { t, i18n } = useTranslation('common', { keyPrefix: 'proposals' })
  const { user, authEnabled } = useAuth()
  const [note, setNote] = useState('')
  const cache = useQueryClient()
  const queryKey = ['proposal', id]
  const query = useQuery({ queryKey, queryFn: () => api.proposal(id), retry: false })
  const decision = useMutation({
    mutationFn: (action: 'approve' | 'reject') => api.decideProposal(id, action, note.trim()),
    onSuccess: (result) => {
      cache.setQueryData(queryKey, result)
      void cache.invalidateQueries({ queryKey: ['proposals'] })
    },
    onError: () => void query.refetch(),
  })
  const p = query.data
  const reviewer = authEnabled && ['administrator', 'reviewer'].includes(user.role)
  const approve = user.role === 'administrator' || p?.action === 'publish_rule'
  const snapshot = p?.impactSummary?.before as Record<string, unknown> | undefined
  const previous = p?.action === 'toggle_schedule' ? { enabled: (snapshot?.schedule as { enabled?: boolean })?.enabled }
    : p?.action === 'update_collector_intent' ? { intent: snapshot?.intent } : snapshot
  const proposed = p?.action.startsWith('delete_') ? t('deleted') : p?.action === 'replay_delivery' ? t('replay') : pretty(p?.payload)
  return <DetailPanel className="proposals proposal-review">
    {query.isError && <p role="alert">{t('error')} <Button onClick={() => void query.refetch()}>{t('refresh')}</Button></p>}
    {query.isLoading && <p role="status">{t('loading')}</p>}
    {p && <article>
      <header><h2>{t(p.action)}</h2><strong className="proposal-state">{t(p.status)}</strong></header>
      <dl>
        <dt>{t('target')}</dt><dd>{p.targetId} · {t('revision')} {p.expectedRevision}</dd>
        <dt>{t('by')}</dt><dd>{t(p.proposedBy.type)} · {p.proposedBy.name} <code>{p.proposedBy.id}</code></dd>
        <dt>{t('expires')}</dt><dd>{new Date(p.expiresAt).toLocaleString(i18n.language)}</dd>
        <dt>{t('digest')}</dt><dd><code>{p.payloadDigest}</code></dd>
      </dl>
      <p className="text-muted-foreground">{t('warning')}</p>
      <h2>{t('rationale')}</h2><p className="whitespace-pre-wrap">{p.rationale}</p>
      <h2>{t('impact')}</h2><pre>{pretty(p.impactSummary?.proposed)}</pre>
      <h2>{t('diff')}</h2>
      <div className="proposal-diff">
        <section>{t('before')}<pre>{pretty(previous)}</pre></section>
        <section>{t('after')}<pre>{proposed}</pre></section>
      </div>
      <details><summary>{t('snapshot')}</summary><pre>{pretty(snapshot)}</pre></details>
      {decision.isError && <p role="alert">
        {decision.error instanceof ApiRequestError && decision.error.status === 409
          ? t('conflict')
          : decision.error.message || t('api:error.requestFailed', { keyPrefix: '' })}
      </p>}
      {p.status === 'pending' && (reviewer ? <footer>
        {p.action !== 'toggle_schedule' && <p>{t('irreversible')}</p>}
        {!approve && <p>{t('admin')}</p>}
        <label>{t('note')}<Textarea maxLength={2000} value={note} onChange={e => setNote(e.target.value)} /></label>
        <div className="flex gap-2 justify-end">
          <Button variant="outline" disabled={!note.trim() || decision.isPending} onClick={() => decision.mutate('reject')}>{t('reject')}</Button>
          {approve && <Button disabled={decision.isPending} onClick={() => decision.mutate('approve')}>{t('approve')}</Button>}
        </div>
      </footer> : <p>{t('human')}</p>)}
      {p.decidedByUserId && <footer>
        <p>{t('decided')} · {p.decidedByUserId} {p.decisionNote}</p>
        <p>{t('audit')} · <code>{p.receipt.auditEventId}</code></p>
        <details><summary>{t('receipt')}</summary><pre>{pretty(p.receipt)}</pre></details>
      </footer>}
    </article>}
  </DetailPanel>
}

export function ProposalsPage() {
  const { proposalId } = useParams()
  const { t, i18n } = useTranslation('common')
  const navigate = useNavigate()
  const [params] = useSearchParams()
  const filter = params.get('status') ?? 'pending'
  const status = filter === 'all' ? '' : filter
  const { query, pagination, updateParams, resetKey } = useListQuery({
    queryKey: ['proposals', status],
    pageSizes: [20, 50, 100],
    normalizePage: value => Math.min(1_000_000, Math.max(1, Math.trunc(value || 1))),
    queryFn: async ({ page, limit }, signal) => {
      const result = await api.proposals(status, page, limit, signal)
      const totalPages = Math.max(1, Math.ceil(result.total / limit))
      return { ...result, pagination: { page: Math.min(page, totalPages), pageSize: limit, total: result.total, totalPages } }
    },
  })
  const { data } = query
  const date = (time: string) => new Date(time).toLocaleString(i18n.language, { dateStyle: 'short', timeStyle: 'short' })
  return <>
    <ListWorkspace className="page-frame proposals" label={t('proposals.title')} resetKey={resetKey}
      pagination={pagination} count={data?.items.length} total={data?.total} loading={query.isLoading}
      refreshing={query.isFetching} failed={query.isError} toolbar={
        <header>
          <h1>{t('proposals.title')}</h1>
          <select aria-label={t('proposals.status')} value={status} onChange={e => updateParams({ status: e.target.value || 'all' })}>
            <option value="pending">{t('proposals.pending')}</option>
            <optgroup label={t('proposals.history')}>{historyStates.map(s => <option key={s} value={s}>{t('proposals.' + s)}</option>)}</optgroup>
            <option value="">{t('proposals.all')}</option>
          </select>
          <Button variant="outline" disabled={query.isFetching} onClick={() => void query.refetch()}><RefreshCw />{t('proposals.refresh')}</Button>
        </header>
      }>
      {query.isLoading && <p role="status">{t('proposals.loading')}</p>}
      {query.isError && <p role="alert">{t('proposals.error')}</p>}
      {data && <>
        <table>
          <thead><tr>{['action', 'target', 'by', 'created', 'expires', 'status'].map(k => <th key={k}>{t('proposals.' + k)}</th>)}</tr></thead>
          <tbody>{data.items.map((p: Proposal) => <tr key={p.id}>
            <td><span className="mr-2 rounded bg-muted px-1.5 py-1 text-xs">{t('proposals.' + (p.action === 'publish_rule' ? 'rule' : p.action === 'replay_delivery' ? 'delivery' : 'configuration'))}</span><Link to={{ pathname: p.webReviewPath, search: params.toString() }}>{t('proposals.' + p.action)}</Link></td>
            <td>{p.targetId}</td><td>{p.proposedBy.name}</td><td>{date(p.createdAt)}</td><td>{date(p.expiresAt)}</td>
            <td><strong className="proposal-state">{t('proposals.' + p.status)}</strong></td>
          </tr>)}</tbody>
        </table>
        {!data.items.length && <p className="text-center py-10">{t('proposals.empty')}</p>}
      </>}
    </ListWorkspace>
    <Sheet open={Boolean(proposalId)} onOpenChange={open => {
      if (!open) navigate({ pathname: '/proposals', search: params.toString() }, { replace: true })
    }}>
      <SheetContent className="proposal-sheet overflow-y-auto p-5" aria-describedby={undefined}>
        <SheetTitle>{t('proposals.title')}</SheetTitle>
        {proposalId && <ProposalReview key={proposalId} id={proposalId} />}
      </SheetContent>
    </Sheet>
  </>
}
