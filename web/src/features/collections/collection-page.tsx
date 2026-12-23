import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Archive, ArchiveRestore, Braces, Check, ChevronDown, ChevronRight, FileText, Layers3, Pencil, Plus, RefreshCw, Trash2 } from 'lucide-react'
import { Link, useBlocker, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { useWorkspaceLink } from '@/lib/workspace-navigation'
import { useTranslation } from 'react-i18next'
import { useEffect, useRef, useState } from 'react'
import { api, ApiRequestError } from '@/api/client'
import type { CollectionDetail, CollectionUpdateInput } from '@/api/types'
import { useAuth } from '@/features/auth/auth-gate'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogFooter } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { CollectionForm } from './collection-form'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { CollectionFields, mergeSourceFields } from './collection-fields'
import { CollectionMigration } from './collection-migration'
import { ArchivedBadge, CollectorManagement } from '@/features/collectors/collector-management'
import { CollectionSourceDialog } from './collection-source-dialog'
import { collectionAlignment, sourceAlignment } from './collection-alignment'
import './collection-detail.css'

export function CollectionPage() {
  const { collectionId = '' } = useParams()
  const { t } = useTranslation('common')
  const query = useQuery({ queryKey: ['collection', collectionId], queryFn: () => api.collection(collectionId) })
  const missing = query.error instanceof ApiRequestError && query.error.code === 'COLLECTION_NOT_FOUND'
  if (missing && !query.data) return <div className="page-frame collections-empty"><FileText /><h1>{t('collections.notFound')}</h1><Button variant="outline" asChild><Link to="/collections">{t('action.detailBack', { target: t('nav.collections') })}</Link></Button></div>
  if (query.isError && !query.data) return <div className="page-frame"><Alert variant="destructive"><AlertDescription>{t('state.error')} · {query.error.message}<Button variant="outline" size="sm" onClick={() => query.refetch()}><RefreshCw />{t('action.retry')}</Button></AlertDescription></Alert></div>
  if (!query.data) return <div role="status" className="page-frame" aria-label={t('state.loading')}><Skeleton className="h-8 w-64" /><Skeleton className="mt-6 h-48 w-full" /></div>
  return <CollectionContent key={collectionId} requirement={query.data} readError={query.error} reload={() => query.refetch()} />
}

function CollectionContent({ requirement, reload, readError }: { requirement: CollectionDetail; reload: () => void; readError: Error | null }) {
  const { t, i18n } = useTranslation('common')
  const { user } = useAuth()
  const client = useQueryClient()
  const navigate = useNavigate()
  const canEdit = user.role === 'administrator' || user.role === 'engineer'
  const archived = requirement.status === 'archived'
  const [editing, setEditing] = useState<CollectionDetail | null>(null)
  const editTrigger = useRef<HTMLButtonElement | null>(null)
  const [confirmation, setConfirmation] = useState<{ type: 'delete' | 'archive'; revision: number } | null>(null)
  const [confirmName, setConfirmName] = useState('')
  const [params, setParams] = useSearchParams()
  const workspaceLink = useWorkspaceLink()
  const tab = params.get('tab') === 'schema' || (!params.has('tab') && params.get('section') === 'fields') ? 'schema' : 'collectors'
  const alignment = collectionAlignment(requirement)
  const contracts = new Map(requirement.sourceContracts?.map(contract => [contract.sourceId, contract]))
  const version = requirement.activeVersion?.versionNumber
  const requestedFilter = params.get('alignment')
  const filter = version && (requestedFilter === 'outdated' || requestedFilter === 'unknown') ? requestedFilter : null
  const sources = requirement.sources.filter(source => {
    if (!filter) return true
    return source.lifecycle !== 'archived' && sourceAlignment(contracts.get(source.id), version) === filter
  })
  const fieldCount = requirement.fieldDraft?.fields.length ?? mergeSourceFields(requirement.sourceContracts ?? []).length
  function selectTab(value: string, alignmentFilter = filter) {
    const next = new URLSearchParams(params)
    next.delete('section')
    next.set('tab', value)
    if (alignmentFilter) next.set('alignment', alignmentFilter)
    else next.delete('alignment')
    setParams(next, { replace: true })
  }
  const [goalExpanded, setGoalExpanded] = useState(false)
  const [addingSource, setAddingSource] = useState(false)
  const sourceTrigger = useRef<HTMLButtonElement | null>(null)
  const longGoal = requirement.intent.length > 40 || requirement.intent.includes('\n')
  const [fieldEditing, setFieldEditing] = useState(false)
  const [fieldSaving, setFieldSaving] = useState(false)
  const tabsRef = useRef<HTMLDivElement | null>(null)
  const sourcesTabRef = useRef<HTMLButtonElement | null>(null)
  const focusSources = useRef(false)
  useEffect(() => {
    if (tab === 'collectors' && focusSources.current) {
      focusSources.current = false
      sourcesTabRef.current?.focus()
    }
  }, [tab, params])
  const blocker = useBlocker(({ currentLocation, nextLocation }) => fieldEditing && currentLocation.pathname !== nextLocation.pathname)
  const [notice, setNotice] = useState('')
  const invalidate = () => {
    client.invalidateQueries({ queryKey: ['collections'] })
    client.invalidateQueries({ queryKey: ['collectors'] })
    client.invalidateQueries({ queryKey: ['collector'] })
    client.invalidateQueries({ queryKey: ['collection', requirement.id] })
  }
  const update = useMutation({ mutationFn: (input: CollectionUpdateInput) => api.updateCollection(requirement.id, input), onSuccess: () => {
    invalidate(); setNotice('collections.saved'); setEditing(null); setConfirmation(null)
  } })
  const deletion = useMutation({ mutationFn: (revision: number) => api.deleteCollection(requirement.id, revision), onSuccess: () => {
    client.removeQueries({ queryKey: ['collection', requirement.id] })
    client.invalidateQueries({ queryKey: ['collections'] })
    navigate('/collections', { replace: true })
  } })
  const pending = update.isPending || deletion.isPending
  const error = update.error ?? deletion.error
  const reset = () => { update.reset(); deletion.reset(); setConfirmName('') }
  const errorNotice = error && <Alert variant="destructive"><AlertDescription>{error.message}
    {error instanceof ApiRequestError && ['COLLECTION_CONFLICT', 'COLLECTION_HAS_SOURCES', 'COLLECTION_ARCHIVED'].includes(error.code)
      && <Button variant="outline" size="sm" onClick={() => { setEditing(null); setConfirmation(null); reset(); reload() }}><RefreshCw />{t(editing ? 'collections.discardReload' : 'collections.reload')}</Button>}
  </AlertDescription></Alert>
  return <div className="page-frame collection-detail-page">
    <header className="collection-detail-header">
      <div className="requirement-heading">
        <div className="requirement-title-row"><h1>{requirement.name}</h1>{archived && <span className="requirement-lifecycle is-archived"><Archive size={13} />{t('collections.archived')}</span>}</div>
        <div className="requirement-header-meta">
          <span>{t('collections.publishedRatio', { count: requirement.publishedSourceCount, total: requirement.sourceCount })}</span>
          <span title={requirement.activeVersion?.outputContractDigest}>{version ? t('collections.fieldVersion', { version }) : t('collections.versionDraftOnly')}</span>
          <span>{t('fields.updatedAt')} <time dateTime={requirement.updatedAt}>{new Date(requirement.updatedAt).toLocaleString(i18n.resolvedLanguage)}</time></span>
        </div>
      </div>
      {canEdit && <div className="collection-detail-actions">
        {archived ? <Button variant="outline" disabled={pending} onClick={() => { reset(); update.mutate({ revision: requirement.revision, status: 'active' }) }}><ArchiveRestore />{t('collections.restore')}</Button>
          : <><Button ref={editTrigger} variant="outline" size="sm" disabled={pending || fieldEditing} onClick={() => { reset(); setNotice(''); setEditing(requirement) }}><Pencil />{t('collections.edit')}</Button>
            <Button variant="ghost" size="icon-sm" title={t('collections.archive')} aria-label={t('collections.archive')} disabled={pending || fieldEditing} onClick={() => { reset(); setConfirmation({ type: 'archive', revision: requirement.revision }) }}><Archive /></Button></>}
        {requirement.sourceCount === 0 && !requirement.latestVersionNumber && <Button variant="ghost" size="icon-sm" title={t('collections.delete')} aria-label={t('collections.delete')} disabled={pending || fieldEditing} onClick={() => { reset(); setConfirmation({ type: 'delete', revision: requirement.revision }) }}><Trash2 /></Button>}
      </div>}
      <section className={`requirement-goal-summary ${longGoal ? 'can-collapse' : ''} ${goalExpanded ? 'is-expanded' : ''}`} aria-label={t('collections.intent')}><span>{t('collections.intent')}</span><div><p id="requirement-goal">{requirement.intent}</p>{longGoal && <button className="requirement-goal-toggle" aria-expanded={goalExpanded} aria-controls="requirement-goal" onClick={() => setGoalExpanded(!goalExpanded)}>{t(goalExpanded ? 'collections.collapseGoal' : 'collections.expandGoal')}<ChevronDown size={13} /></button>}</div></section>
    </header>
    {version && (alignment.outdated > 0 || alignment.unknown > 0) && <section className="requirement-alignment-summary needs-attention" aria-label={t('collections.versionAlignment')}>
      {alignment.outdated > 0 && <strong title={t('collections.alignmentDetail', { version })}>{t('collections.alignmentPending', { version, count: alignment.outdated })}</strong>}
      {alignment.unknown > 0 && <span>{t('collections.alignmentUnknown', { count: alignment.unknown })}</span>}
      <Button variant="ghost" size="sm" onClick={() => {
        focusSources.current = true
        selectTab('collectors', alignment.outdated ? 'outdated' : 'unknown')
      }}>{t(alignment.outdated ? 'collections.inspectAlignment' : 'collections.inspectUnknown')}<ChevronRight /></Button>
    </section>}
    {archived && <Alert><AlertDescription>{t('collections.archivedNotice')}</AlertDescription></Alert>}
    {notice && <p role="status" className="requirement-save-success"><Check size={14} />{t(notice)}</p>}
    {readError && <Alert variant="destructive"><AlertDescription>{readError.message}<Button variant="outline" size="sm" onClick={reload}><RefreshCw />{t('action.retry')}</Button></AlertDescription></Alert>}
    {!editing && !confirmation && errorNotice}
    <Tabs ref={tabsRef} className="requirement-detail-tabs" value={tab} onValueChange={selectTab}>
      <TabsList variant="line" aria-label={requirement.name}>
        <TabsTrigger value="collectors" ref={sourcesTabRef}><Layers3 />{t('collections.linkedSources')} ({requirement.sourceCount})</TabsTrigger>
        <TabsTrigger value="schema"><Braces />{t('collections.contract')} ({fieldCount}){fieldEditing && <span className="requirement-unsaved">{t('fields.unsaved')}</span>}</TabsTrigger>
      </TabsList>
      <TabsContent value="collectors">
        <div className="requirement-source-toolbar">
          <div role="group" aria-label={t('collections.versionAlignment')} className="segmented">
            {([null, 'outdated', 'unknown'] as const).map(value => {
              if (value === 'unknown' && !alignment.unknown && filter !== value) return null
              const selected = filter === value
              return <Button key={value ?? 'all'} size="sm" variant={selected ? 'secondary' : 'ghost'} aria-pressed={selected}
                disabled={Boolean(value && !version)} onClick={() => selectTab('collectors', value)}>
                {value ? t('collections.filter.' + value, { count: alignment[value] }) : t('collections.filter.all')}
              </Button>
            })}
          </div>
          {canEdit && !archived && <Button ref={sourceTrigger} size="sm" disabled={pending || fieldEditing} onClick={() => setAddingSource(true)}><Plus />{t('collections.addSource')}</Button>}
        </div>
        {sources.length === 0 ? <p className="requirement-no-sources">{t(filter ? 'collections.filter.empty' : 'collections.noSources')}</p>
          : <div className="collections-table-scroll"><table className="collection-sources-table">
            <colgroup><col className="requirement-source-name-col" /><col className="requirement-source-status-col" /><col className="requirement-source-alignment-col" /><col className="requirement-source-fields-col" /><col className="requirement-source-actions-col" /></colgroup>
            <thead><tr><th scope="col">{t('nav.collectors')}</th><th scope="col">{t('collections.sourceStatus')}</th><th scope="col">{t('collections.versionAlignment')}</th><th scope="col">{t('fields.executionFields')}</th><th scope="col"><span className="sr-only">{t('collectors:management.edit')}</span></th></tr></thead>
            <tbody>{sources.map((source) => { const contract = contracts.get(source.id); const alignmentState = sourceAlignment(contract, requirement.activeVersion?.versionNumber); return <tr key={source.id}>
              <td><Link to={workspaceLink(`/collectors/${encodeURIComponent(source.id)}`)}><Layers3 size={16} /><strong>{source.name}</strong><ChevronRight size={14} /></Link><span className="collection-source-url" title={source.sourceUrl}>{source.sourceHost}</span></td>
              <td>{source.lifecycle === 'archived' ? <ArchivedBadge /> : <span className={source.status === 'ready_review' ? 'text-warning' : 'text-muted-foreground'}>{t('status.' + source.status)}</span>}</td>
              <td>{alignmentState === 'unknown' ? <span className="requirement-lifecycle is-archived">{t(requirement.activeVersion ? 'fields.unknownCount' : 'collections.versionDraftOnly')}</span> : alignmentState === 'aligned' ? <span className="text-muted-foreground">v{contract!.targetVersionNumber} ({t('collections.aligned')})</span> : <span className="requirement-lifecycle is-archived" title={`Source: ${contract!.sourceVersion || 'unbound'}`}>{contract!.sourceVersionNumber ? `v${contract!.sourceVersionNumber}` : t('collections.unboundVersion')} → v{contract!.targetVersionNumber} ({t('collections.outdated')})</span>}<CollectionMigration source={source} targetVersionId={requirement.activeVersionId} canReview={!archived && ['administrator', 'reviewer'].includes(user.role)} /></td>
              <td>{!contract || contract.state === 'unavailable' ? <span className="requirement-field-diff">{t('fields.unknownCount')}</span> : contract.fields.length}</td>
              <td><CollectorManagement collector={source} /></td>
            </tr> })}</tbody>
          </table></div>}
      </TabsContent>
      <TabsContent value="schema" forceMount={fieldEditing || undefined} hidden={tab !== 'schema'}>
        <CollectionFields requirement={requirement} canEdit={canEdit && !archived} canPublish={!archived && ['administrator', 'reviewer'].includes(user.role)} onEditingChange={setFieldEditing} onSavingChange={setFieldSaving} />
      </TabsContent>
    </Tabs>
    <Dialog open={blocker.state === 'blocked'} onOpenChange={open => { if (!open && !fieldSaving && blocker.state === 'blocked') blocker.reset() }}>
      <DialogContent onCloseAutoFocus={event => { event.preventDefault(); tabsRef.current?.querySelector<HTMLButtonElement>('[aria-selected="true"]')?.focus() }}><DialogHeader><DialogTitle>{t('fields.leaveTitle')}</DialogTitle><DialogDescription>{t('fields.leaveNotice')}</DialogDescription></DialogHeader><DialogFooter><Button variant="outline" disabled={fieldSaving} onClick={() => blocker.state === 'blocked' && blocker.reset()}>{t('fields.keepEditing')}</Button><Button variant="destructive" disabled={fieldSaving} onClick={() => blocker.state === 'blocked' && blocker.proceed()}>{t('fields.discardLeave')}</Button></DialogFooter></DialogContent>
    </Dialog>
    {addingSource && <CollectionSourceDialog requirement={requirement} onClose={() => setAddingSource(false)} onRestoreFocus={() => sourceTrigger.current?.focus()} onCreated={() => selectTab('collectors', null)} />}
    <Dialog open={Boolean(editing)} onOpenChange={(open) => { if (!open && !pending) setEditing(null) }}>
      <DialogContent className="collection-edit-dialog" onCloseAutoFocus={event => { event.preventDefault(); editTrigger.current?.focus() }} onInteractOutside={(event) => event.preventDefault()}>
        <DialogHeader><DialogTitle>{t('collections.edit')}</DialogTitle><DialogDescription>{t('collections.editNotice')}</DialogDescription></DialogHeader>
        {errorNotice}
        {editing && <CollectionForm initial={editing} pending={pending} onCancel={() => setEditing(null)} onSave={(input) => update.mutate({ ...input, revision: editing.revision })} />}
      </DialogContent>
    </Dialog>
    <Dialog open={Boolean(confirmation)} onOpenChange={(open) => { if (!open && !pending) setConfirmation(null) }}>
      <DialogContent>
        <DialogHeader><DialogTitle>{t(confirmation?.type === 'delete' ? 'collections.delete' : 'collections.archive')}</DialogTitle><DialogDescription>{t(confirmation?.type === 'delete' ? 'collections.deleteNotice' : 'collections.archiveNotice', { name: requirement.name })}</DialogDescription></DialogHeader>
        {errorNotice}
        {confirmation?.type === 'delete' && <div className="field-group"><label htmlFor="confirm-requirement-name">{t('collections.confirmName')}</label><Input id="confirm-requirement-name" value={confirmName} onChange={(event) => setConfirmName(event.target.value)} disabled={pending} /></div>}
        <DialogFooter><Button variant="outline" disabled={pending} onClick={() => setConfirmation(null)}>{t('action.cancel')}</Button><Button variant={confirmation?.type === 'delete' ? 'destructive' : 'default'} disabled={pending || (confirmation?.type === 'delete' && confirmName !== requirement.name)} onClick={() => {
          if (!confirmation) return
          if (confirmation.type === 'delete') deletion.mutate(confirmation.revision)
          else update.mutate({ revision: confirmation.revision, status: 'archived' })
        }}>{t(pending ? 'collections.saving' : 'action.confirm')}</Button></DialogFooter>
      </DialogContent>
    </Dialog>
  </div>
}
