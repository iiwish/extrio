import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Braces, ClipboardCheck, Globe2, Layers3, LayoutDashboard, LoaderCircle, Play, Settings2, Webhook } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useNavigate, useOutletContext, useParams } from 'react-router-dom'
import { ApiRequestError, api, downloadEvidenceBundle, waitForOperation } from '@/api/client'
import type { CandidateField, CandidateRuleEditInput, CollectionPolicyInput, CollectorDetail, CollectorScheduleInput, ExplorationInput, FieldReviewDecision, HarvestItem, Operation, RepairInput, UpdateCollectorInput } from '@/api/types'
import { useAuth } from '@/features/auth/auth-gate'
import { CollectionMigration } from '@/features/collections/collection-migration'
import { EvidenceRail } from '@/components/evidence-rail'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '@/components/ui/sheet'
import { Skeleton } from '@/components/ui/skeleton'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { collectorDisplayName } from './collector-presentation'
import { QueryError } from '@/components/query-error'
import { useWorkspaceLink, useWorkspaceSection } from '@/lib/workspace-navigation'
import { ArchivedBadge, CollectorManagement } from './collector-management'
import './collector-detail.css'
import { CollectorOverview, ExecutionLogDialog } from './collector-overview'
import { CollectorConfiguration, SchedulePanel, CollectionPolicyPanel } from './collector-config-panel'
import { ValidationWorkspace, CollectorRuleConfiguration, RegenerateRuleDialog, RepairRuleDialog, EvidenceExportButton, ReviewWorkspace, isSingleStageSource, PublishDialog } from './collector-rule-workspace'
import { WebhookPushPanel, DeliveryLogPanel } from './collector-delivery-panel'

export function CollectorPage() {
  const { collectorId } = useParams()
  return <CollectorWorkspace key={collectorId} />
}

function CollectorWorkspace() {
  const { t } = useTranslation('collectorDetail')
  const { collectorId = '' } = useParams()
  const navigate = useNavigate()
  const workspaceLink = useWorkspaceLink()
  const { setTopbarBackTarget } = useOutletContext<{ setTopbarBackTarget: (target: string | null) => void }>()
  const queryClient = useQueryClient()
  const { user } = useAuth()
  const readOnly = user.role !== 'engineer' && user.role !== 'administrator'
  const publishLockReason = user.role === 'reviewer' || user.role === 'administrator' ? null : t('common:roles.publishLocked')
  const query = useQuery({ queryKey: ['collector', collectorId], queryFn: () => api.collector(collectorId) })
  const [section, setSection] = useWorkspaceSection(['overview','rule','config','delivery'], defaultCollectorTab(query.data?.status ?? 'draft'))
  const latestRunQuery = useQuery({
    queryKey: ['run', query.data?.latestRunId],
    queryFn: () => api.runDetail(query.data!.latestRunId!),
    enabled: Boolean(query.data?.latestRunId),
  })
  const aiRunsQuery = useQuery({ queryKey: ['ai-runs', { collectorId }], queryFn: ({ signal }) => api.aiRunsPage({ collectorId, page: 1, limit: 1 }, signal), select: result => result.items[0] })
  const [selectedField, setSelectedField] = useState<CandidateField | undefined>()
  const [selectedItem, setSelectedItem] = useState<HarvestItem | undefined>()
  const [evidenceOpen, setEvidenceOpen] = useState(false)
  const evidenceTriggerRef = useRef<HTMLElement | null>(null)
  const [reviewState, setReviewState] = useState<{ digest: string | null; decisions: Record<string, FieldReviewDecision> }>({ digest: null, decisions: {} })
  const [activeOperation, setActiveOperation] = useState<Operation | undefined>()
  const latestAiOperationId = aiRunsQuery.data?.operationId
  const previousOperationQuery = useQuery({
    queryKey: ['operation', latestAiOperationId],
    queryFn: () => api.operation(latestAiOperationId!),
    enabled: Boolean(latestAiOperationId) && !activeOperation && !query.data?.activeOperationId,
  })
  const [operationError, setOperationError] = useState<Error | undefined>()
  const [stalledOperationId, setStalledOperationId] = useState<string | null>(null)
  const candidate = query.data?.candidate
  const decisionOverrides = reviewState.digest === candidate?.digest ? reviewState.decisions : {}
  const reviewDecisions = Object.fromEntries((candidate?.fields ?? []).map((field) => [field.key, decisionOverrides[field.key] ?? (field.warning ? 'pending' : 'approved')])) as Record<string, FieldReviewDecision>

  useEffect(() => {
    if (!query.data) return
    setTopbarBackTarget(`/collections/${encodeURIComponent(query.data.collectionId)}?section=sources`)
    return () => setTopbarBackTarget(null)
  }, [query.data, setTopbarBackTarget])

  useEffect(() => {
    if (activeOperation?.status !== 'queued') return
    const parsedQueuedAt = activeOperation.queuedAt ? Date.parse(activeOperation.queuedAt) : Number.NaN
    const queuedAt = Number.isFinite(parsedQueuedAt) ? parsedQueuedAt : Date.now()
    const remaining = Math.max(0, 15_000 - (Date.now() - queuedAt))
    const timeout = window.setTimeout(() => setStalledOperationId(activeOperation.id), remaining)
    return () => window.clearTimeout(timeout)
  }, [activeOperation?.id, activeOperation?.queuedAt, activeOperation?.status])

  const explore = useMutation({
    mutationFn: async (input: ExplorationInput) => {
      const accepted = await api.startExploration(collectorId, input)
      setActiveOperation(accepted)
      const completed = await waitForOperation(accepted, setActiveOperation)
      return api.collector(completed.resourceId)
    },
    onSuccess: (data) => {
      queryClient.setQueryData(['collector', collectorId], data)
      queryClient.invalidateQueries({ queryKey: ['collectors'] })
      queryClient.invalidateQueries({ queryKey: ['ai-runs'] })
    },
    onError: () => {
      queryClient.invalidateQueries({ queryKey: ['collector', collectorId] })
      queryClient.invalidateQueries({ queryKey: ['ai-runs'] })
    },
  })
  const repair = useMutation({
    mutationFn: async (input: RepairInput) => {
      const accepted = await api.startRepair(collectorId, input)
      setActiveOperation(accepted)
      const completed = await waitForOperation(accepted, setActiveOperation)
      return api.collector(completed.resourceId)
    },
    onSuccess: (data) => {
      queryClient.setQueryData(['collector', collectorId], data)
      queryClient.invalidateQueries({ queryKey: ['collectors'] })
      queryClient.invalidateQueries({ queryKey: ['ai-runs'] })
    },
    onError: () => {
      queryClient.invalidateQueries({ queryKey: ['collector', collectorId] })
      queryClient.invalidateQueries({ queryKey: ['ai-runs'] })
    },
  })
  const exportEvidence = useMutation({
    mutationFn: () => downloadEvidenceBundle(collectorId),
    onSuccess: (blob) => {
      const url = URL.createObjectURL(blob)
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = `extrio-evidence-${collectorId}.zip`
      document.body.append(anchor)
      anchor.click()
      anchor.remove()
      URL.revokeObjectURL(url)
    },
  })
  const publish = useMutation({
    mutationFn: () => api.publish(collectorId, reviewDecisions),
    onSuccess: (data) => {
      setSelectedField(undefined)
      setSelectedItem(undefined)
      setEvidenceOpen(false)
      queryClient.setQueryData(['collector', collectorId], data)
      queryClient.invalidateQueries({ queryKey: ['collectors'] })
      queryClient.invalidateQueries({ queryKey: ['ai-runs'] })
    },
  })
  const savePolicy = useMutation({
    mutationFn: (input: CollectionPolicyInput) => api.saveCollectionPolicy(collectorId, input),
    onSuccess: (data) => {
      queryClient.setQueryData(['collector', collectorId], data)
      queryClient.invalidateQueries({ queryKey: ['collectors'] })
    },
  })
  const saveSchedule = useMutation({
    mutationFn: (input: CollectorScheduleInput) => api.updateCollectorSchedule(collectorId, input),
    onSuccess: (data) => {
      queryClient.setQueryData(['collector', collectorId], data)
      for (const key of ['collectors', 'sites', 'overview']) void queryClient.invalidateQueries({ queryKey: [key] })
      void queryClient.invalidateQueries({ queryKey: ['collector', collectorId] })
    },
  })
  const updateDefinition = useMutation({
    mutationFn: ({ input, key }: { input: UpdateCollectorInput; key: string }) => api.updateCollector(collectorId, input, key),
    onError: (error, { input }) => {
      if ('accessProfileRef' in input && error instanceof ApiRequestError && error.code === 'COLLECTOR_CONFLICT') {
        void queryClient.invalidateQueries({ queryKey: ['collector', collectorId] })
      }
    },
    onSuccess: (data) => {
      setSelectedField(undefined)
      setSelectedItem(undefined)
      setEvidenceOpen(false)
      queryClient.setQueryData(['collector', collectorId], data)
      // Mutation responses may omit the host ceiling, which is computed on detail reads.
      void queryClient.invalidateQueries({ queryKey: ['collector'] })
      void queryClient.invalidateQueries({ queryKey: ['sites'] })
      queryClient.invalidateQueries({ queryKey: ['collectors'] })
      queryClient.invalidateQueries({ queryKey: ['collections'] })
      queryClient.invalidateQueries({ queryKey: ['collection'] })
    },
  })
  const editCandidate = useMutation({
    mutationFn: (input: CandidateRuleEditInput) => api.updateCandidateRule(collectorId, input),
    onSuccess: (data) => {
      setSelectedField(undefined)
      setSelectedItem(undefined)
      setEvidenceOpen(false)
      setReviewState({ digest: null, decisions: {} })
      queryClient.setQueryData(['collector', collectorId], data)
      queryClient.invalidateQueries({ queryKey: ['collectors'] })
    },
  })
  const run = useMutation({
    mutationFn: async () => {
      const accepted = await api.startRun(collectorId)
      const completed = await waitForOperation(accepted, setActiveOperation)
      return api.runDetail(completed.resourceId)
    },
    onSuccess: () => {
      setSelectedField(undefined)
      setSelectedItem(undefined)
      setEvidenceOpen(false)
      queryClient.invalidateQueries({ queryKey: ['collector', collectorId] })
      queryClient.invalidateQueries({ queryKey: ['runs'] })
      queryClient.invalidateQueries({ queryKey: ['items'] })
    },
  })

  useEffect(() => {
    const operationId = query.data?.activeOperationId
    if (!operationId || explore.isPending || repair.isPending || run.isPending) return
    const controller = new AbortController()
    api.operation(operationId)
      .then((operation) => waitForOperation(operation, setActiveOperation, controller.signal))
      .then(async (operation) => {
        if (operation.kind === 'explore') {
          const data = await api.collector(operation.resourceId)
          queryClient.setQueryData(['collector', collectorId], data)
          queryClient.invalidateQueries({ queryKey: ['collectors'] })
          return
        }
        await api.runDetail(operation.resourceId)
        setSelectedField(undefined)
        setSelectedItem(undefined)
        setEvidenceOpen(false)
        await Promise.all([
          queryClient.invalidateQueries({ queryKey: ['collector', collectorId] }),
          queryClient.invalidateQueries({ queryKey: ['collectors'] }),
          queryClient.invalidateQueries({ queryKey: ['runs'] }),
          queryClient.invalidateQueries({ queryKey: ['items'] }),
        ])
      })
      .catch((error: Error) => {
        if (error.name !== 'AbortError') {
          setOperationError(error)
          queryClient.invalidateQueries({ queryKey: ['collector', collectorId] })
          queryClient.invalidateQueries({ queryKey: ['ai-runs'] })
        }
      })
    return () => controller.abort()
  }, [collectorId, explore.isPending, query.data?.activeOperationId, queryClient, repair.isPending, run.isPending])

  if (query.isLoading) return <CollectorSkeleton />
  const collector = query.data
  const archived = collector?.lifecycle === 'archived'
  if (!collector && query.error) return <div className="page-frame"><QueryError error={query.error} onRetry={() => void query.refetch()} retrying={query.isFetching} /></div>
  if (!collector) return <NotFound message={t('notFound.missingCollector')} />
  const queueStalled = activeOperation?.status === 'queued' && activeOperation.id === stalledOperationId

  async function startExploration(input: ExplorationInput = {}) {
    repair.reset()
    run.reset()
    setActiveOperation(undefined)
    setOperationError(undefined)
    await explore.mutateAsync(input)
  }

  async function startRepair(input: RepairInput) {
    explore.reset()
    run.reset()
    setActiveOperation(undefined)
    setOperationError(undefined)
    await repair.mutateAsync(input)
  }

  function startRun() {
    explore.reset()
    repair.reset()
    setActiveOperation(undefined)
    setOperationError(undefined)
    run.mutate()
  }

  const latestRun = run.data ?? latestRunQuery.data
  const displayedOperation = activeOperation ?? previousOperationQuery.data
  const latestAiRun = aiRunsQuery.data
  const persistedRunPending = collector.status === 'published' && Boolean(collector.activeOperationId)
  const exploring = explore.isPending || repair.isPending || collector.status === 'exploring'
  const stage = exploring ? 1 : collector.status === 'ready_review' && candidate ? 2 : collector.status === 'published' ? 3 : 0
  const runPending = run.isPending || persistedRunPending
  const hasPendingDecision = candidate?.fields.some((field) => (reviewDecisions[field.key] ?? 'pending') === 'pending') ?? true
  const pendingDecisionCount = candidate?.fields.filter((field) => (reviewDecisions[field.key] ?? 'pending') === 'pending').length ?? 0
  const repairable = latestRun?.status !== 'auth_expired' && Boolean(collector.candidate?.gatherSpec || collector.activeRuleVersion)
  const repairErrorMessage = repair.error instanceof ApiRequestError && repair.error.code === 'REPAIR_NOT_APPLICABLE'
    ? t('repair.notApplicable')
    : repair.error?.message
  const evidenceErrorMessage = exportEvidence.error instanceof ApiRequestError && exportEvidence.error.code === 'EVIDENCE_BUNDLE_ERROR'
    ? t('evidence.bundleError')
    : exportEvidence.error?.message

  function openFieldEvidence(field: CandidateField) {
    evidenceTriggerRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
    setSelectedField(field)
    setSelectedItem(undefined)
    setEvidenceOpen(true)
  }

  function openItemEvidence(item: HarvestItem) {
    evidenceTriggerRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
    setSelectedItem(item)
    setSelectedField(undefined)
    setEvidenceOpen(true)
  }

  function handleEvidenceOpenChange(next: boolean) {
    setEvidenceOpen(next)
    if (!next) requestAnimationFrame(() => evidenceTriggerRef.current?.focus())
  }

  return (
    <div className="collector-workbench">
      <div className="workbench-main">
        <QueryError error={query.error ?? latestRunQuery.error ?? aiRunsQuery.error} onRetry={() => { void query.refetch(); if (collector.latestRunId) void latestRunQuery.refetch(); void aiRunsQuery.refetch() }} retrying={query.isFetching || latestRunQuery.isFetching || aiRunsQuery.isFetching} />
        <header className="object-header">
          <div className="object-title">
            <span className="source-icon large"><Globe2 /></span>
            <div><div className="title-line"><h1>{collectorDisplayName(collector.name)}</h1></div><p className="object-subtitle"><Link className="collection-context-link" to={workspaceLink(`/collections/${encodeURIComponent(collector.collectionId)}`)}><Layers3 />{collector.collectionName}</Link></p></div>
          </div>
          <div className="object-actions">
            {archived && <ArchivedBadge />}
            {displayedOperation && <ExecutionLogDialog key={`${collectorId}:${displayedOperation.id}`} operation={displayedOperation} defaultOpen={Boolean(activeOperation)} queueStalled={queueStalled} singleStage={isSingleStageSource(collector.sourceUrl)} error={repairErrorMessage ?? explore.error?.message ?? run.error?.message ?? operationError?.message} />}
            <CollectorManagement collector={collector} />
          </div>
        </header>
        {!archived && <div className="source-lifecycle">
          <ol aria-label={t('header.lifecycle')}>
            {[0, 1, 2, 3].map(index => <li key={index} aria-current={index === stage ? 'step' : undefined}>{index + 1}. {t('header.steps.' + index)}</li>)}
          </ol>
            {stage === 0 && <RegenerateRuleDialog disabled={readOnly || Boolean(collector.activeOperationId)} pending={explore.isPending} hasCandidate={false} prominent onRegenerate={startExploration} />}
            {stage === 1 && <Button size="lg" disabled><LoaderCircle className="animate-spin" />{t('header.exploringInProgress')}</Button>}
            {stage === 2 && candidate && (
              section !== 'rule' ? <Button onClick={() => setSection('rule')}><ClipboardCheck />{t('header.ruleReviewTab')}</Button> : <PublishDialog
                candidate={candidate}
                decisions={reviewDecisions}
                pending={publish.isPending}
                disabled={hasPendingDecision || Boolean(collector.activeOperationId) || editCandidate.isPending}
                lockReason={publishLockReason}
                onPublish={() => publish.mutate()}
              />
            )}
            {stage === 3 && <Button size="lg" onClick={startRun} disabled={readOnly || runPending || explore.isPending}>{runPending ? <><LoaderCircle className="animate-spin" />{t('header.runningNow')}</> : <><Play />{t('header.runNow')}</>}</Button>}
        </div>}

        {archived && <Alert><AlertDescription>{t('collectors:management.archivedNotice')}</AlertDescription></Alert>}
        {collector.pendingCollectionVersion && <div className="g2-source-migration"><span>{t('common:g2.current')}: <code>{collector.collectionVersion}</code></span><CollectionMigration source={collector} canReview={!archived && !publishLockReason} busy={archived || explore.isPending || repair.isPending || runPending} /></div>}

        {((!activeOperation && (explore.error || repair.error || run.error || operationError)) || exportEvidence.error || publish.error || savePolicy.error || saveSchedule.error || updateDefinition.error || editCandidate.error) && <Alert variant="destructive" className="mt-5"><AlertTitle>{t('header.operationIncomplete')}</AlertTitle><AlertDescription>{evidenceErrorMessage ?? publish.error?.message ?? savePolicy.error?.message ?? saveSchedule.error?.message ?? updateDefinition.error?.message ?? editCandidate.error?.message ?? (!activeOperation ? repairErrorMessage ?? explore.error?.message ?? run.error?.message ?? operationError?.message : undefined)}</AlertDescription></Alert>}

        <Tabs value={section === 'rule' && !candidate ? 'config' : section} onValueChange={setSection} className="collector-workspace-tabs">
          <div className="collector-workspace-nav">
            <TabsList variant="line" aria-label={t('header.viewsAria')}>
              <TabsTrigger value="config"><Settings2 />{t('header.configTab')}</TabsTrigger>
              <TabsTrigger value="overview"><LayoutDashboard />{t('header.resultsTab')}</TabsTrigger>
              {candidate && <TabsTrigger value="rule"><ClipboardCheck />{collector.status === 'ready_review' ? t('header.ruleReviewTab') : t('header.ruleTab')}{collector.status === 'ready_review' && pendingDecisionCount > 0 && <span className="tab-count">{pendingDecisionCount}</span>}</TabsTrigger>}
              <TabsTrigger value="delivery"><Webhook />{t('header.deliveryTab')}</TabsTrigger>
            </TabsList>
          </div>

          <TabsContent value="overview" className="collector-workspace-panel">
            <CollectorOverview
              collector={collector}
              latestRun={latestRun}
              latestRunLoading={latestRunQuery.isLoading}
              latestAiRun={latestAiRun}
              runPending={runPending}
              onSelectItem={openItemEvidence}
              onOpenRun={(id) => navigate(workspaceLink(`/runs/${id}`))}
            />
          </TabsContent>

          <TabsContent value="config" className="collector-workspace-panel configuration-workspace source-url-workspace">
            <CollectorConfiguration
              key={`${collector.id}:${collector.collectionId}:${collector.sourceUrl}:${collector.intent}:${collector.name}:${collector.managementRevision ?? 0}:${candidate?.digest ?? 'none'}`}
              collector={collector}
              disabled={readOnly || archived || Boolean(collector.activeOperationId) || runPending}
              binding={editCandidate.isPending || explore.isPending || updateDefinition.isPending}
              definitionPending={updateDefinition.isPending}
              onSaveDefinition={(input, key) => updateDefinition.mutateAsync({ input, key })}
              onRegenerate={startExploration}
              onSaveRule={input => editCandidate.mutateAsync(input)}
            >
            <div className="source-settings-grid">
            <SchedulePanel
              key={`${collector.schedule.id}:${collector.schedule.revision}`}
              schedule={collector.schedule}
              disabled={readOnly || archived || Boolean(collector.activeOperationId) || saveSchedule.isPending}
              pending={saveSchedule.isPending}
              onSave={(input) => saveSchedule.mutate(input)}
            />
            <CollectionPolicyPanel
              key={collector.collectionPolicy?.digest ?? collector.id}
              policy={collector.collectionPolicy}
              disabled={readOnly || archived || Boolean(collector.activeOperationId) || savePolicy.isPending}
              pending={savePolicy.isPending}
              onSave={(input) => savePolicy.mutate(input)}
            />
            </div>
            </CollectorConfiguration>
            {!candidate && <div className="source-evidence-actions"><EvidenceExportButton pending={exportEvidence.isPending} onExport={() => exportEvidence.mutate()} /></div>}
          </TabsContent>

          <TabsContent value="delivery" className="collector-workspace-panel">
            <WebhookPushPanel collectorId={collector.id} />
            <DeliveryLogPanel collectorId={collector.id} />
          </TabsContent>

          <TabsContent value="rule" className="collector-workspace-panel">
            <div className="source-rule-workspace">
              <CollectorRuleConfiguration collector={collector} disabled={readOnly || archived || Boolean(collector.activeOperationId) || runPending} rulePending={editCandidate.isPending || explore.isPending} onSaveRule={(input) => editCandidate.mutateAsync(input)} onRegenerate={startExploration}>
                {!archived && repairable && !collector.pendingCollectionVersion && <RepairRuleDialog disabled={readOnly || explore.isPending || repair.isPending || runPending || Boolean(collector.activeOperationId)} pending={repair.isPending} onRepair={(input) => startRepair(input)} />}
              </CollectorRuleConfiguration>
            </div>
            {candidate && (collector.status === 'ready_review' ? <ReviewWorkspace
              candidate={candidate}
              collectionFields={collector.collectionFields}
              previewItems={collector.previewItems}
              selectedField={selectedField}
              decisions={reviewDecisions}
              repairDisabled={readOnly || archived || !repairable || Boolean(collector.pendingCollectionVersion) || explore.isPending || repair.isPending || runPending || Boolean(collector.activeOperationId)}
              repairPending={repair.isPending}
              onRepair={startRepair}
              onSelectField={openFieldEvidence}
              onSelectItem={openItemEvidence}
              onDecision={(key, decision) => setReviewState((current) => ({
                digest: candidate.digest,
                decisions: { ...(current.digest === candidate.digest ? current.decisions : {}), [key]: decision },
              }))}
            /> : <ValidationWorkspace candidate={candidate} sourceUrl={collector.sourceUrl} published={collector.status === 'published'} reviewDecisions={collector.reviewDecisions ?? reviewDecisions} selectedField={selectedField} onSelectField={openFieldEvidence} />)}
            <div className="source-evidence-actions"><EvidenceExportButton pending={exportEvidence.isPending} onExport={() => exportEvidence.mutate()} /></div>
          </TabsContent>
        </Tabs>
      </div>
      <Sheet open={evidenceOpen} onOpenChange={handleEvidenceOpenChange}>
        <SheetContent className="collector-evidence-sheet">
          <SheetHeader className="sr-only">
            <SheetTitle>{t('evidenceSheet.title')}</SheetTitle>
            <SheetDescription>{t('evidenceSheet.description')}</SheetDescription>
          </SheetHeader>
          <ScrollArea className="collector-evidence-scroll">
            <EvidenceRail
              mode="drawer"
              collector={collector}
              field={selectedField}
              fieldDecision={selectedField ? (collector.reviewDecisions ?? reviewDecisions)[selectedField.key] ?? 'pending' : undefined}
              item={selectedItem}
            />
          </ScrollArea>
        </SheetContent>
      </Sheet>
    </div>
  )
}

export function defaultCollectorTab(status: CollectorDetail['status']) {
  if (status === 'ready_review') return 'rule'
  if (status === 'published') return 'overview'
  return 'config'
}

function CollectorSkeleton() { return <div className="page-frame"><Skeleton className="h-6 w-24" /><Skeleton className="h-20 w-full" /><Skeleton className="h-14 w-full" /><Skeleton className="h-80 w-full" /></div> }
function NotFound({ message }: { message: string }) {
  const { t } = useTranslation('collectorDetail')
  return <div className="empty-state"><Braces /><h1>{t('notFound.title')}</h1><p>{message}</p><Button asChild><Link to="/collectors">{t('notFound.backToCollectors')}</Link></Button></div>
}
