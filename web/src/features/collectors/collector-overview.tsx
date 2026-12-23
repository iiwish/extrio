import { ArrowRight, CalendarClock, Check, ChevronRight, CircleAlert, ClipboardCheck, Logs, Minimize2, LoaderCircle, Play, Route, ShieldCheck, WandSparkles } from 'lucide-react'
import { useState } from 'react'
import { publishedTimeLabel } from '@/lib/content-presentation'
import { useTranslation } from 'react-i18next'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from '@/api/client'
import type { AiRun, CollectorDetail, HarvestItem, Operation } from '@/api/types'
import { StatusBadge } from '@/components/status-badge'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger } from '@/components/ui/dialog'
import { Progress } from '@/components/ui/progress'
import { useWorkspaceLink } from '@/lib/workspace-navigation'
import { scheduleLabel } from './frequency'

function WorkspaceEmpty({ icon: Icon, title, description }: { icon: typeof ClipboardCheck; title: string; description: string }) {
  return <section className="collector-workspace-empty"><span><Icon /></span><div><h2>{title}</h2><p>{description}</p></div></section>
}

export function CollectorOverview({ collector, latestRun, latestRunLoading, latestAiRun, runPending, onSelectItem, onOpenRun }: {
  collector: CollectorDetail
  latestRun: Awaited<ReturnType<typeof api.runDetail>> | undefined
  latestRunLoading: boolean
  latestAiRun: AiRun | undefined
  runPending: boolean
  onSelectItem: (item: HarvestItem) => void
  onOpenRun: (id: string) => void
}) {
  const workspaceLink = useWorkspaceLink()
  const { t, i18n } = useTranslation('collectorDetail')
  const [overviewParams] = useSearchParams()
  const configParams = new URLSearchParams(overviewParams)
  configParams.delete('tab')
  configParams.set('section', 'config')
  const candidate = collector.candidate
  const runUnavailable = Boolean(collector.latestRunId && !latestRun)
  const unavailableLabel = t(latestRunLoading ? 'common:state.loading' : 'common:state.unavailable')
  const items = latestRun?.items ?? (runUnavailable ? [] : collector.previewItems)
  const runId = latestRun?.id ?? collector.latestRunId
  const needsAttention = Boolean(latestRun && ['partially_succeeded','failed','cancelled','timed_out', 'auth_expired'].includes(latestRun.status))
  const acceptedCount = latestRun?.acceptedCount ?? 0
  const rejectedCount = latestRun?.rejectedCount ?? 0
  const pagination = candidate?.pagination.type === 'page'
    ? t('overview.pagination.maxPages', { maxPages: candidate.pagination.maxPages })
    : candidate?.pagination.type === 'next_link'
      ? t('overview.pagination.nextLink', { maxPages: candidate.pagination.maxPages })
      : candidate?.mode === 'single' ? t('overview.pagination.single') : t('overview.pagination.listOnePage')

  return <div className="collector-overview">
    <section className="collector-overview-summary">
      <div className="overview-state">
        <span className={`overview-state-icon ${needsAttention || runUnavailable ? 'warning' : collector.status === 'published' ? 'success' : ''}`}>{needsAttention || runUnavailable ? <CircleAlert /> : collector.status === 'published' ? <ShieldCheck /> : <Route />}</span>
        <div><h2>{runPending ? t('overview.runningTitle') : runUnavailable ? t(latestRunLoading ? 'overview.runLoading' : 'overview.runUnavailable') : needsAttention ? t('overview.needsAttention') : collector.status === 'published' && !runId ? t('overview.firstRunPending') : t(overviewTitle(collector.status))}</h2><p>{runUnavailable && !runPending ? t('overview.runUnavailableDetail') : needsAttention && !runPending ? latestRun?.summary : t(overviewDescription(collector.status, runPending))}</p></div>
        {latestAiRun && <Link className="overview-ai-run" to={workspaceLink(`/ai-runs/${latestAiRun.id}`)}><WandSparkles /><span><strong>{t('overview.aiRun.title')}</strong><small>{t(aiRunReviewLabel(latestAiRun))} · {t('overview.aiRun.invocations', { total: latestAiRun.modelSummary.invocationCount })}</small></span><ChevronRight /></Link>}
      </div>
      <dl className="overview-facts">
        <div><dt>{t('overview.facts.sourceUrl')}</dt><dd><code className="overview-source-url" title={collector.sourceUrl}>{collector.sourceUrl}</code></dd></div>
        <div><dt>{t('overview.facts.activeRule')}</dt><dd><strong>{collector.activeRuleVersion ? t('overview.facts.fieldsSummary', { total: candidate?.fields.length ?? 0, mode: candidate?.mode === 'single' ? t('overview.mode.single') : t('overview.mode.listDetail') }) : t('overview.facts.notPublished')}</strong><span>{collector.activeRuleVersion ? t('overview.facts.publishedFrozen') : t('overview.facts.awaitingReview')}</span></dd></div>
        <div><dt>{t('overview.facts.runScope')}</dt><dd><strong>{pagination}</strong><span title={collector.collectionPolicy ? t('overview.facts.policyLimits', { days: collector.collectionPolicy.lookbackDays, maxItems: collector.collectionPolicy.maxItems, maxPages: collector.collectionPolicy.maxPages }) : undefined}>{collector.collectionPolicy ? t('overview.facts.policyLimits', { days: collector.collectionPolicy.lookbackDays, maxItems: collector.collectionPolicy.maxItems, maxPages: collector.collectionPolicy.maxPages }) : t('overview.facts.defaultPolicy')}</span></dd></div>
        <div><dt>{t('overview.facts.latestRun')}</dt><dd><strong>{runUnavailable ? unavailableLabel : runId ? t('overview.facts.runDecisions', { accepted: acceptedCount, rejected: rejectedCount }) : t('overview.facts.noRuns')}</strong><span>{runUnavailable ? '—' : runId ? t('overview.facts.runMeta', { duration: latestRun?.duration ?? t('overview.facts.completedDuration'), watermark: collector.checkpoint?.watermark ?? t('overview.facts.noWatermark') }) : t('overview.facts.publishToRun')}</span></dd></div>
      </dl>
      <section className="source-delivery-summary" aria-label={t('overview.deliveryStatus')}>
        <CalendarClock size={16} />
        <div><strong>{collector.schedule.enabled ? t('schedule.autoEnabled') : t('schedule.manualOnly')}</strong><span>{collector.schedule.enabled ? `${scheduleLabel(collector.schedule.cronExpression, t)} · ${collector.schedule.timezone}` : t('overview.manualDetail')}</span></div>
        {collector.schedule.enabled && <div><span>{t('schedule.nextRun')}</span><strong>{collector.schedule.nextRunAt ? new Intl.DateTimeFormat(i18n.language, { dateStyle: 'short', timeStyle: 'short', timeZone: collector.schedule.timezone }).format(new Date(collector.schedule.nextRunAt)) : t('schedule.pendingCalculation')}</strong></div>}
        <Button asChild variant="outline" size="sm"><Link to={`/collectors/${collector.id}?${configParams}`}>{t('overview.viewConfig')}<ArrowRight /></Link></Button>
      </section>
    </section>
    {runPending ? <WorkspaceEmpty icon={Play} title={t('overview.empty.title')} description={t('overview.empty.description')} /> : runUnavailable ? <div className="workbench-content"><Button variant="outline" onClick={() => onOpenRun(runId!)}>{t('published.viewFullRun')}<ArrowRight /></Button></div> : collector.status === 'published' ? <PublishedView items={items} runId={runId} onSelectItem={onSelectItem} onOpenRun={onOpenRun} /> : <section className="overview-guidance"><div><h2>{collector.status === 'ready_review' ? t('overview.nextStep.readyReviewTitle') : t('overview.nextStep.designTitle')}</h2><p>{collector.status === 'ready_review' ? t('overview.nextStep.readyReviewDescription') : t('overview.nextStep.designDescription')}</p></div></section>}
  </div>
}

function aiRunReviewLabel(run: AiRun) {
  if (['queued', 'running', 'finalizing'].includes(run.status)) return 'overview.aiRun.inProgress'
  if (run.status === 'failed') return 'common:status.failed'
  return { not_ready: 'overview.aiRun.notReady', ready_review: 'common:status.ready_review', published: 'common:status.published', superseded: 'overview.aiRun.superseded' }[run.reviewStatus]
}

function overviewTitle(status: CollectorDetail['status']) {
  if (status === 'published') return 'overview.state.published'
  if (status === 'ready_review') return 'overview.state.readyReview'
  if (status === 'exploring') return 'overview.state.exploring'
  return 'overview.state.draft'
}

function overviewDescription(status: CollectorDetail['status'], running: boolean) {
  if (running) return 'overview.description.running'
  if (status === 'published') return 'overview.description.published'
  if (status === 'ready_review') return 'overview.description.readyReview'
  if (status === 'exploring') return 'overview.description.exploring'
  return 'overview.description.draft'
}

const singleStageLabelKeys = ['explore.stage.queued', 'explore.stage.fetch', 'explore.stage.analysis', 'explore.stage.compile', 'explore.stage.validate', 'explore.stage.finale'] as const
const listStageLabelKeys = ['explore.stageList.queued', 'explore.stageList.listPages', 'explore.stageList.analysis', 'explore.stageList.detailDiscovery', 'explore.stageList.detailFetch', 'explore.stageList.compile', 'explore.stageList.validate', 'explore.stageList.finale'] as const

export function ExecutionLogDialog({ operation, defaultOpen, queueStalled, singleStage, error }: { operation: Operation; defaultOpen: boolean; queueStalled: boolean; singleStage: boolean; error?: string }) {
  const { t, i18n } = useTranslation('collectorDetail')
  const workspaceLink = useWorkspaceLink()
  const [open, setOpen] = useState(defaultOpen)
  const terminal = ['succeeded', 'failed', 'cancelled', 'timed_out', 'auth_expired'].includes(operation.status)
  const reason = operation.error?.details?.reason
  const mappedReason = typeof reason === 'string' && ['browser_navigation_timed_out', 'source_request_timed_out', 'browser_fetch_failed', 'http_status_0'].includes(reason)
  const failure = mappedReason ? t(`execution.errors.${reason}`) : operation.error?.message ?? error
  const detailPath = operation.aiRunId ? `/ai-runs/${operation.aiRunId}` : operation.resourceType === 'run' ? `/runs/${operation.resourceId}` : null
  return <Dialog open={open} onOpenChange={setOpen}>
    <DialogTrigger asChild><Button variant="outline" aria-label={t('execution.view')}><Logs />{t('execution.title')}<StatusBadge status={operation.kind === 'explore' && operation.status === 'running' ? 'exploring' : operation.status} /></Button></DialogTrigger>
    <DialogContent className="execution-dialog">
      <DialogHeader><DialogTitle>{t('execution.title')}</DialogTitle><DialogDescription><code>{operation.id}</code></DialogDescription></DialogHeader>
      <div className="execution-dialog-body">
        {terminal ? <div className="execution-result"><StatusBadge status={operation.status} /><strong>{t(`execution.result.${operation.status}`)}</strong></div> : operation.kind === 'explore' ? <ExplorationProgress operation={operation} queueStalled={queueStalled} singleStage={singleStage} /> : <RunProgress operation={operation} queueStalled={queueStalled} />}
        {failure && <Alert variant="destructive"><AlertTitle>{t('header.operationIncomplete')}</AlertTitle><AlertDescription>{failure}</AlertDescription></Alert>}
        {operation.error && <dl className="execution-error-meta"><div><dt>{t('execution.errorCode')}</dt><dd><code>{operation.error.code}</code></dd></div>{typeof reason === 'string' && <div><dt>{t('execution.reason')}</dt><dd><code>{reason}</code></dd></div>}<div><dt>{t('execution.requestId')}</dt><dd><code>{operation.error.requestId}</code></dd></div></dl>}
        {Boolean(operation.activity?.length) && <ol className="execution-activity">{operation.activity!.map((event, index) => <li key={`${event.phase}:${event.startedAt}:${index}`}><span>{t(`aiRuns:phase.${event.phase}`)}</span><span>{t(`aiRuns:detail.activityStatus.${event.status}`)}</span><time dateTime={event.startedAt}>{new Date(event.startedAt).toLocaleTimeString(i18n.language)}</time><span>{event.durationMs == null ? '-' : `${(event.durationMs / 1000).toFixed(1)} s`}</span></li>)}</ol>}
      </div>
      <DialogFooter>{detailPath && <Button asChild variant="outline"><Link to={workspaceLink(detailPath)}><Route />{t('execution.details')}</Link></Button>}<DialogClose asChild><Button variant="outline"><Minimize2 />{t('execution.collapse')}</Button></DialogClose></DialogFooter>
    </DialogContent>
  </Dialog>
}

function ExplorationProgress({ operation, queueStalled, singleStage }: { operation?: Operation; queueStalled: boolean; singleStage: boolean }) {
  const { t } = useTranslation('collectorDetail')
  const phase = operation?.phase ?? 'queued'
  const copy = {
    queued: [t('explore.phase.queued.title'), t('explore.phase.queued.detail')],
    fetching_list: [singleStage ? t('explore.phase.fetchingList.titleSingle') : t('explore.phase.fetchingList.titleList'), t('explore.phase.fetchingList.detail')],
    analyzing_structure: [t('explore.phase.analyzingStructure.title'), t('explore.phase.analyzingStructure.detail')],
    discovering_details: [t('explore.phase.discoveringDetails.title'), t('explore.phase.discoveringDetails.detail')],
    fetching_details: [t('explore.phase.fetchingDetails.title'), t('explore.phase.fetchingDetails.detail')],
    compiling_rule: [t('explore.phase.compilingRule.title'), t('explore.phase.compilingRule.detail')],
    validating: [singleStage ? t('explore.phase.validating.titleSingle') : t('explore.phase.validating.titleList'), t('explore.phase.validating.detail')],
    finalizing: [t('explore.phase.finalizing.title'), t('explore.phase.finalizing.detail')],
    completed: [t('explore.phase.completed.title'), t('explore.phase.completed.detail')],
  } as const
  const [title, detail] = copy[phase]
  const phases = singleStage
    ? ['queued', 'fetching_list', 'analyzing_structure', 'compiling_rule', 'validating', 'finalizing']
    : ['queued', 'fetching_list', 'analyzing_structure', 'discovering_details', 'fetching_details', 'compiling_rule', 'validating', 'finalizing']
  const labels = (singleStage ? singleStageLabelKeys : listStageLabelKeys).map((key) => t(key))
  const currentIndex = phase === 'completed' ? labels.length - 1 : Math.max(0, phases.indexOf(phase))
  return <div className="workbench-content progress-view" aria-live="polite"><span className="pulse-icon"><LoaderCircle className="animate-spin" /></span><div><span className="eyebrow">AI RULE TASK · {phase.toUpperCase()}</span><h2>{title}</h2><p>{detail}</p></div>{queueStalled && <Alert className="queue-stalled-alert"><CircleAlert /><AlertTitle>{t('queueStalled.title')}</AlertTitle><AlertDescription>{t('queueStalled.detail')}</AlertDescription></Alert>}<Progress value={operation?.progress ?? 6} /><div className="progress-steps">{labels.map((label, index) => <span className={index === currentIndex ? 'active' : index < currentIndex ? 'done' : ''} key={label}>{index <= currentIndex ? <Check /> : <LoaderCircle />}{label}</span>)}</div></div>
}

function RunProgress({ operation, queueStalled }: { operation?: Operation; queueStalled: boolean }) {
  const { t } = useTranslation('collectorDetail')
  const phase = operation?.phase ?? 'queued'
  const copy = {
    queued: [t('runs.phase.queued.title'), t('runs.phase.queued.detail')],
    fetching_list: [t('runs.phase.fetchingList.title'), t('runs.phase.fetchingList.detail')],
    analyzing_structure: [t('runs.phase.fetchingList.title'), t('runs.phase.fetchingList.detail')],
    discovering_details: [t('runs.phase.discoveringDetails.title'), t('runs.phase.discoveringDetails.detail')],
    fetching_details: [t('runs.phase.fetchingDetails.title'), t('runs.phase.fetchingDetails.detail')],
    compiling_rule: [t('runs.phase.validating.title'), t('runs.phase.validating.detail')],
    validating: [t('runs.phase.validating.title'), t('runs.phase.validating.detail')],
    finalizing: [t('runs.phase.finalizing.title'), t('runs.phase.finalizing.detail')],
    completed: [t('runs.phase.completed.title'), t('runs.phase.completed.detail')],
  } as const
  const [title, detail] = copy[phase]
  const metrics = operation?.metrics
  return <div className="workbench-content progress-view" aria-live="polite"><span className="pulse-icon blue"><Play /></span><div><span className="eyebrow">CRAWLEE · {phase.toUpperCase()}</span><h2>{title}</h2><p>{detail}</p></div>{queueStalled && <Alert className="queue-stalled-alert"><CircleAlert /><AlertTitle>{t('queueStalled.title')}</AlertTitle><AlertDescription>{t('queueStalled.detail')}</AlertDescription></Alert>}<Progress value={operation?.progress ?? 6} /><div className="metric-strip"><span><strong>{metrics?.listPagesFetched ?? 0}</strong> {t('runs.metrics.listPages')}</span><span><strong>{metrics?.detailUrlsDiscovered ?? 0}</strong> {t('runs.metrics.detailUrls')}</span><span><strong>{metrics?.detailPagesFetched ?? 0}</strong> {t('runs.metrics.detailPages')}</span><span><strong>{metrics?.warningCount ?? 0}</strong> {t('common:evidence.qualityWarning')}</span></div></div>
}

export function SampleList({ items, onSelect }: { items: HarvestItem[]; onSelect: (item: HarvestItem) => void }) {
  const { t } = useTranslation('collectorDetail')
  return <div className="sample-list">{items.map((item) => <button type="button" key={item.id} onClick={() => onSelect(item)}>{item.decision === 'accepted' ? <span className="text-xs text-muted-foreground">{t('common:status.accepted')}</span> : <StatusBadge status={item.decision} />}<span><strong>{item.title}</strong><small>{t('sample.publishedObserved', { publishedAt: publishedTimeLabel(item.publishedAt, t('common:dataValue.missing')), observedAt: item.observedAt })}</small></span><ChevronRight /></button>)}</div>
}

function PublishedView({ items, runId, onSelectItem, onOpenRun }: { items: HarvestItem[]; runId: string | null; onSelectItem: (item: HarvestItem) => void; onOpenRun: (id: string) => void }) {
  const workspaceLink = useWorkspaceLink()
  const { t } = useTranslation('collectorDetail')
  return <div className="workbench-content">{runId ? <section className="content-section recent-results"><div className="section-heading"><div><h2>{t('published.resultsTitle')}</h2><p>{t('published.resultsDescription')}</p></div><Button variant="outline" onClick={() => onOpenRun(runId)}>{t('published.viewFullRun')} <ArrowRight /></Button></div><div className="sample-list item-results">{items.slice(0, 5).map((item) => <div className="sample-result-row" key={item.id}><button type="button" onClick={() => onSelectItem(item)}>{item.decision === 'accepted' ? <span className="text-xs text-muted-foreground">{t('common:status.accepted')}</span> : <StatusBadge status={item.decision} />}<span><strong>{item.title}</strong><small>{item.changeType ? `${item.changeType === 'new' ? t('published.changeNew') : item.changeType === 'updated' ? t('published.changeUpdated') : t('published.changeUnchanged')} · ` : ''}{t('sample.publishedObserved', { publishedAt: publishedTimeLabel(item.publishedAt, t('common:dataValue.missing')), observedAt: item.observedAt })}</small></span><span className="review-count">{t('review.viewEvidence')}</span></button><Button asChild variant="ghost" size="icon-sm" aria-label={t('published.openItemAria', { title: item.title })}><Link to={workspaceLink(`/items/${item.id}`)}><ArrowRight /></Link></Button></div>)}</div></section> : <Alert><Play /><AlertTitle>{t('published.readyTitle')}</AlertTitle><AlertDescription>{t('published.readyDescription')}</AlertDescription></Alert>}</div>
}
