import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, RefreshCw } from 'lucide-react'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useLocation, useParams, useSearchParams } from 'react-router-dom'
import { api, ApiRequestError } from '@/api/client'
import type { Proposal } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { useAuth } from '@/features/auth/auth-gate'
import './proposals.css'

const states = ['pending', 'executed', 'rejected', 'expired', 'failed', 'approved', '']
const pretty = (value: unknown) => JSON.stringify(value, null, 2)

function ProposalReview({ id }: { id: string }) {
  const { t, i18n } = useTranslation('common', { keyPrefix: 'proposals' })
  const { user, authEnabled } = useAuth()
  const { search } = useLocation()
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
  return <div className="page-frame proposals">
    <Button asChild variant="ghost"><Link to={'/proposals' + search}><ArrowLeft />{t('back')}</Link></Button>
    {query.isError && <p role="alert">{t('error')} <Button onClick={() => void query.refetch()}>{t('refresh')}</Button></p>}
    {query.isLoading && <p role="status">{t('loading')}</p>}
    {p && <article>
      <header><h1>{t(p.action)}</h1><strong className="proposal-state">{t(p.status)}</strong></header>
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
  </div>
}

export function ProposalsPage() {
  const { proposalId } = useParams()
  return proposalId ? <ProposalReview key={proposalId} id={proposalId} /> : <ProposalList />
}

function ProposalList() {
  const { t, i18n } = useTranslation('common')
  const [params, setParams] = useSearchParams()
  const status = params.get('status') ?? 'pending'
  const page = Math.min(1_000_000, Math.max(1, Math.trunc(Number(params.get('page')) || 1)))
  const query = useQuery({ queryKey: ['proposals', status, page], queryFn: () => api.proposals(status, page), retry: false })
  const { data } = query
  const date = (time: string) => new Date(time).toLocaleString(i18n.language, { dateStyle: 'short', timeStyle: 'short' })
  return <div className="page-frame proposals">
    <header>
      <h1>{t('proposals.title')}</h1>
      <select aria-label={t('proposals.status')} value={status} onChange={e => setParams({ status: e.target.value })}>
        {states.map(s => <option key={s} value={s}>{t('proposals.' + (s || 'all'))}</option>)}
      </select>
      <Button variant="outline" disabled={query.isFetching} onClick={() => void query.refetch()}><RefreshCw />{t('proposals.refresh')}</Button>
    </header>
    {query.isLoading && <p role="status">{t('proposals.loading')}</p>}
    {query.isError && <p role="alert">{t('proposals.error')}</p>}
    {data && <>
      <table>
        <thead><tr>{['action', 'target', 'by', 'created', 'expires', 'status'].map(k => <th key={k}>{t('proposals.' + k)}</th>)}</tr></thead>
        <tbody>{data.items.map((p: Proposal) => <tr key={p.id}>
          <td><Link to={p.webReviewPath + '?' + params}>{t('proposals.' + p.action)}</Link></td>
          <td>{p.targetId}</td><td>{p.proposedBy.name}</td><td>{date(p.createdAt)}</td><td>{date(p.expiresAt)}</td>
          <td><strong className="proposal-state">{t('proposals.' + p.status)}</strong></td>
        </tr>)}</tbody>
      </table>
      {!data.items.length && <p className="text-center py-10">{t('proposals.empty')}</p>}
      <div className="flex items-center justify-end gap-3 py-4">
        {t('proposals.count', { total: data.total })}
        <Button variant="outline" disabled={page === 1} onClick={() => setParams({ status, page: String(page - 1) })}>{t('pagination.previous')}</Button>
        {page}
        <Button variant="outline" disabled={page * 20 >= data.total} onClick={() => setParams({ status, page: String(page + 1) })}>{t('pagination.next')}</Button>
      </div>
    </>}
  </div>
}
