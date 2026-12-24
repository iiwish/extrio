import { ListWorkspace } from '@/components/list-workspace'
import { filteredPage } from '@/lib/filtered-page'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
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

const actions = ['publish_rule', 'toggle_schedule', 'update_collector_intent', 'delete_collector', 'delete_collection', 'replay_delivery'] as const
type Decision = 'approve' | 'reject'

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {}
}

function target(p: Proposal) {
  const name = record(p.impactSummary.before).name
  return typeof name === 'string' && name.trim() ? name : p.targetId
}

function Changes({ p }: { p: Proposal }) {
  const { t } = useTranslation('common', { keyPrefix: 'proposals' })
  const snapshot = record(p.impactSummary.before)
  const value = (v: unknown) => typeof v === 'boolean' ? t(v ? 'on' : 'off') : String(v ?? '—')
  const rows: [string, unknown, unknown][] = []
  switch (p.action) {
    case 'toggle_schedule':
      rows.push([t('schedule'), record(snapshot.schedule).enabled, p.payload.enabled])
      break
    case 'update_collector_intent':
      rows.push([t('intent'), snapshot.intent, p.payload.intent])
      break
    case 'publish_rule': {
      const fields = Array.isArray(snapshot.fields) ? snapshot.fields.map(record) : []
      for (const [key, decision] of Object.entries(record(p.payload.reviewDecisions))) {
        const field = fields.find(f => f.key === key)
        const label = field?.label ? String(field.label) + ' · ' + key : key
        rows.push([label, field?.selector, t(String(decision), { defaultValue: String(decision) })])
      }
      break
    }
    case 'replay_delivery':
      rows.push([t('delivery'), snapshot.status, t('replay')])
      break
    default:
      rows.push([t('target'), target(p), t('deleted')])
  }
  const impact = Object.entries(record(p.impactSummary.proposed))
    .filter(([key, v]) => !/digest|hash|id$|token/i.test(key) && ['string', 'boolean', 'number'].includes(typeof v))
  return <>
    <h3>{t('diff')}</h3>
    <table className="proposal-diff">
      <thead><tr><th>{t('field')}</th><th>{t(p.action === 'publish_rule' ? 'selector' : 'before')}</th><th>{t('after')}</th></tr></thead>
      <tbody>{rows.map(([field, before, after]) => <tr key={field}>
        <th>{field}</th><td>{value(before)}</td><td className={before !== after ? 'changed' : ''}>{value(after)}</td>
      </tr>)}</tbody>
    </table>
    {impact.length > 0 && <><h3>{t('impact')}</h3>{impact.map(([key, v]) => <p key={key}>{key} · {value(v)}</p>)}</>}
  </>
}

function ProposalReview({ id, onDecided }: { id: string; onDecided: () => void }) {
  const { t, i18n } = useTranslation('common', { keyPrefix: 'proposals' })
  const { user, authEnabled, isSandbox } = useAuth()
  const [note, setNote] = useState('')
  const [confirm, setConfirm] = useState<Decision | null>(null)
  const cache = useQueryClient()
  const queryKey = ['proposal', id]
  const query = useQuery({ queryKey, queryFn: () => api.proposal(id), retry: false })
  const decision = useMutation({
    mutationFn: (action: 'approve' | 'reject') => api.decideProposal(id, action, note.trim()),
    onSuccess: (result) => {
      onDecided()
      cache.setQueryData(queryKey, result)
      void cache.invalidateQueries({ queryKey: ['proposals'] })
    },
    onError: () => void query.refetch(),
  })
  const p = query.data
  const reviewer = authEnabled && ['administrator', 'reviewer'].includes(user.role)
  const approve = user.role === 'administrator' || p?.action === 'publish_rule'
  const date = (time: string) => new Date(time).toLocaleString(i18n.language)
  return <article className="workspace-preview proposal-review" aria-label={t('title')}>
    {query.isError && <p role="alert">{t('error')} <Button onClick={() => void query.refetch()}>{t('refresh')}</Button></p>}
    {query.isLoading && <p role="status">{t('loading')}</p>}
    {p && <>
      <header><h2>{t(p.action)}</h2><strong className="proposal-state">{t(p.status)}</strong></header>
      <dl>
        <div><dt>{t('target')}</dt><dd>{target(p)} · v{p.expectedRevision}</dd></div>
        <div><dt>{t('by')}</dt><dd>{t(p.proposedBy.type)} · {p.proposedBy.name}</dd></div>
        <div><dt>{t('created')}</dt><dd>{date(p.createdAt)}</dd></div>
        <div><dt>{t('expires')}</dt><dd>{date(p.expiresAt)}</dd></div>
      </dl>
      <p className="text-muted-foreground text-xs">{t('warning')}</p>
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
          <Button variant="outline" disabled={!note.trim() || decision.isPending} onClick={() => setConfirm('reject')}>{t('reject')}</Button>
          {approve && <Button disabled={decision.isPending} onClick={() => setConfirm('approve')}>{t('approve')}</Button>}
        </div>
        <Dialog open={!!confirm} onOpenChange={open => { if (!open) setConfirm(null) }}>
          <DialogContent>
            <DialogHeader><DialogTitle>{t(confirm === 'approve' ? 'confirmApprove' : 'confirmReject')}</DialogTitle>
              <DialogDescription>{t(p.action)} · {target(p)} · v{p.expectedRevision}</DialogDescription>
            </DialogHeader>
            {note.trim() && <p className="break-all">{note.trim()}</p>}
            <DialogFooter>
              <Button variant="outline" onClick={() => setConfirm(null)}>{t('cancel')}</Button>
              <Button disabled={decision.isPending || (confirm === 'approve' ? !approve : !note.trim())}
                onClick={() => { if (confirm) decision.mutate(confirm); setConfirm(null) }}>{t('confirm')}</Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      </footer> : <p className="text-muted-foreground text-xs">{isSandbox ? t('sandbox.readOnlyNotice', { keyPrefix: '' }) : t('human')}</p>)}
      <h3>{t('rationale')}</h3><p className="whitespace-pre-wrap">{p.rationale}</p>
      <Changes p={p} />
      {p.decidedByUserId && <footer>
        <p>{t('decided')} · {p.decidedByUserId} {p.decisionNote}</p>
        <p>{t('audit')} · <code>{p.receipt.auditEventId}</code></p>
        <details><summary>{t('receipt')}</summary><pre>{pretty(p.receipt)}</pre></details>
      </footer>}
      <details><summary>{t('raw')}</summary>
        <pre>{pretty({ proposalId: p.id, targetId: p.targetId, proposedBy: p.proposedBy, payloadDigest: p.payloadDigest,
          payload: p.payload, impactSummary: p.impactSummary })}</pre>
      </details>
    </>}
  </article>
}

export function ProposalsPage() {
  const { proposalId } = useParams()
  const { t, i18n } = useTranslation('common')
  const navigate = useNavigate()
  const cache = useQueryClient()
  const [params] = useSearchParams()
  const filter = params.get('status') ?? 'pending'
  const segment = historyStates.includes(filter) ? 'history' : filter
  const status = filter === 'all' || filter === 'history' ? '' : filter
  const action = params.get('action') ?? ''
  const [reviewed, setReviewed] = useState<{ id: string; key: string }>()
  function filterBy(key: string, value: string) {
    setReviewed(undefined)
    const next = new URLSearchParams(params)
    next.delete('page')
    if (value) next.set(key, value)
    else next.delete(key)
    navigate({ pathname: '/proposals', search: next.toString() })
  }
  const { query, pagination, resetKey } = useListQuery({
    queryKey: ['proposals', filter, action],
    pageSizes: [20, 50, 100],
    normalizePage: value => Math.min(1_000_000, Math.max(1, Math.trunc(value || 1))),
    queryFn: async ({ page, limit }, signal) => {
      if (action || filter === 'history') {
        return filteredPage<Proposal>(page, limit, 100, (index, size) => api.proposals(status, index, size, signal),
          p => (!action || p.action === action) && (filter !== 'history' || p.status !== 'pending'))
      }
      const result = await api.proposals(status, page, limit, signal)
      const totalPages = Math.max(1, Math.ceil(result.total / limit))
      return { ...result, pagination: { page: Math.min(page, totalPages), pageSize: limit, total: result.total, totalPages } }
    },
  })
  const { data } = query
  const date = (time: string) => new Date(time).toLocaleString(i18n.language, { dateStyle: 'short', timeStyle: 'short' })
  const id = proposalId ?? (reviewed?.key === resetKey ? reviewed.id : data?.items[0]?.id)
  return <ListWorkspace className="page-frame proposals" label={t('proposals.title')} resetKey={resetKey}
    pagination={{ ...pagination, onPageChange: page => filterBy('page', String(page)), onPageSizeChange: size => filterBy('pageSize', String(size)) }}
    preview={id ? <ProposalReview key={id} id={id} onDecided={() => setReviewed({ id, key: resetKey })} /> : null}
    count={data?.items.length} total={data?.total} loading={query.isLoading}
    refreshing={query.isFetching} failed={query.isError} toolbar={
      <header>
        <h1 className="sr-only">{t('proposals.title')}</h1>
        <div className="segmented">
          {['pending', 'history', 'all'].map(key => <Button key={key} size="sm" aria-pressed={segment === key}
            variant={segment === key ? 'secondary' : 'ghost'} onClick={() => filterBy('status', key)}>{t('proposals.' + key)}</Button>)}
        </div>
        {filter !== 'pending' && <select aria-label={t('proposals.status')} value={filter} onChange={e => filterBy('status', e.target.value)}>
          <option value="history">{t('proposals.history')}</option>
          {historyStates.map(s => <option key={s} value={s}>{t('proposals.' + s)}</option>)}
          <option value="all">{t('proposals.all')}</option>
        </select>}
        <select aria-label={t('proposals.action')} value={action} onChange={e => filterBy('action', e.target.value)}>
          <option value="">{t('proposals.allTypes')}</option>
          {actions.map(a => <option key={a} value={a}>{t('proposals.' + a)}</option>)}
        </select>
        <Button size="icon-sm" variant="outline" aria-label={t('proposals.refresh')} disabled={query.isFetching}
          onClick={() => {
            void query.refetch()
            if (id) void cache.invalidateQueries({ queryKey: ['proposal', id] })
          }}><RefreshCw /></Button>
      </header>
    }>
    {query.isLoading && <p role="status">{t('proposals.loading')}</p>}
    {query.isError && <p role="alert">{t('proposals.error')}</p>}
    {data?.items.map(p => <Link key={p.id} className="workspace-row" aria-current={id === p.id}
      to={{ pathname: p.webReviewPath, search: params.toString() }}>
      <strong>{t('proposals.' + p.action)} · {target(p)}</strong>
      {p.status === 'pending' && <span className="pending-dot" aria-label={t('proposals.pending')} />}
      <small>{p.proposedBy.name}{p.status !== 'pending' && ' · ' + t('proposals.' + p.status)}</small>
      <time>{date(p.createdAt)}</time>
    </Link>)}
    {data && !data.items.length && <p className="text-center py-10">{t('proposals.empty')}</p>}
  </ListWorkspace>
}
