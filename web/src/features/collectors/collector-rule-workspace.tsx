import { RequestEditor, requestChanges, requestDraft } from './request-editor'
import type { TFunction } from 'i18next'
import { ArrowRight, Braces, CircleAlert, Download, FileSearch, FileCheck2, ListTree, LoaderCircle, PanelRightOpen, Pencil, RefreshCw, Route, Rocket, Save, ShieldCheck, WandSparkles, Wrench } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import { DetailPanel } from '@/components/detail-panel'
import { useTranslation } from 'react-i18next'
import type { CandidateField, CandidateRule, CandidateRuleEditInput, CollectionField, CollectorDetail, ExplorationInput, FieldReviewDecision, HarvestItem, RepairInput } from '@/api/types'
import { useAuth } from '@/features/auth/auth-gate'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Textarea } from '@/components/ui/textarea'
import { SampleList } from './collector-overview'

type Translator = TFunction<'collectorDetail', undefined>

export function ValidationWorkspace({ candidate, sourceUrl, published, reviewDecisions, selectedField, onSelectField }: {
  candidate: CandidateRule
  sourceUrl: string
  published: boolean
  reviewDecisions: Record<string, FieldReviewDecision>
  selectedField?: CandidateField
  onSelectField: (field: CandidateField) => void
}) {
  const { t } = useTranslation('collectorDetail')
  const acceptedRisk = Object.values(reviewDecisions).filter((decision) => decision === 'risk_accepted').length
  const excluded = Object.values(reviewDecisions).filter((decision) => decision === 'excluded').length
  const decisionSummary = excluded > 0
    ? t('validation.decisionSummary.excluded', { total: excluded })
    : acceptedRisk > 0
      ? t('validation.decisionSummary.riskAccepted', { total: acceptedRisk })
      : t('validation.decisionSummary.allPassed')

  return <div className="validation-workspace">
    <section className="validation-summary">
      <div className="validation-summary-heading"><div><h2>{published ? t('validation.title.published') : t('validation.title.candidate')}</h2><p>{published ? t('validation.description.published') : t('validation.description.candidate')}</p></div><Badge variant="outline">{published ? t('common:status.published') : t('validation.badgeCandidate')}</Badge></div>
      <div className="validation-metrics">
        <span><strong>{candidate.passedChecks}</strong><small>{t('validation.metrics.passed')}</small></span>
        <span><strong>{candidate.warningChecks}</strong><small>{t('common:evidence.qualityWarning')}</small></span>
        <span><strong>{candidate.discovery.detailPagesValidated}</strong><small>{t('validation.metrics.detailSamples')}</small></span>
        <span><strong>{candidate.fields.length}</strong><small>{t('validation.metrics.outputFields')}</small></span>
      </div>
      <div className="validation-release-facts">
        <span><small>{t('validation.flowLabel')}</small><strong>{candidate.mode === 'single' ? t('overview.pagination.single') : t('validation.flowListDetail')}</strong></span>
        <span><small>{t('validation.decisionLabel')}</small><strong>{decisionSummary}</strong></span>
      </div>
    </section>

    <CollectionFlow candidate={candidate} sourceUrl={sourceUrl} />
    {published && <section aria-label={t('validation.metrics.outputFields')}>
      <div className="section-heading"><h2>{t('validation.metrics.outputFields')}</h2></div>
      <div className="field-table review-field-table">
        <div className="field-table-head"><span>{t('review.fieldsLabel')}</span><span>{t('common:evidence.extractSample')}</span><span>{t('common:evidence.confidence')}</span><span>{t('common:evidence.reviewDecision')}</span><span aria-hidden="true" /></div>
        {candidate.fields.map(field => <div className={`field-row ${selectedField?.key === field.key ? 'is-selected' : ''}`} key={field.key}>
          <div className="field-name-button"><strong>{field.label}</strong><small>{field.key} · {field.required ? t('review.required') : t('review.optional')}</small></div>
          <span className="truncate-cell">{field.sample}</span>
          <span className="confidence"><i style={{ width: `${field.confidence * 100}%` }} />{Math.round(field.confidence * 100)}%</span>
          <span>{t(`common:decision.${reviewDecisions[field.key] ?? 'pending'}`)}</span>
          <Button variant="ghost" size="icon-sm" aria-label={t('review.viewFieldEvidence', { label: field.label })} title={t('review.viewEvidence')} onClick={() => onSelectField(field)}><PanelRightOpen /></Button>
        </div>)}
      </div>
    </section>}
  </div>
}

export function CollectorRuleConfiguration({ collector, disabled, rulePending, onSaveRule, onRegenerate, children }: {
  children?: ReactNode
  collector: CollectorDetail
  disabled: boolean
  rulePending: boolean
  onSaveRule: (input: CandidateRuleEditInput) => Promise<CollectorDetail>
  onRegenerate: (input?: ExplorationInput) => Promise<void>
}) {
  const { t } = useTranslation('collectorDetail')
  const candidate = collector.candidate
  const stages = candidate?.gatherSpec.collect
  const showRequests = stages && (stages.list.filterVariants?.length || [stages.list.request, stages.detail?.request].some(
    request => request && (request.method === 'POST' || request.queryParams || request.headers || 'pagination' in request),
  ))
  const ruleState = !candidate ? t('config.ruleState.none') : collector.status === 'published' ? t('config.ruleState.active') : t('config.ruleState.candidate')
  const pagination = candidate?.pagination.type === 'next_link'
    ? t('config.pagination.nextLink', { maxPages: candidate.pagination.maxPages })
    : candidate?.pagination.type === 'page'
      ? t('config.pagination.pageParam', { parameter: candidate.pagination.parameter, maxPages: candidate.pagination.maxPages })
      : t('config.pagination.none')
  return <DetailPanel as="article" className="configuration-card rule-workspace-card">
        <div className="configuration-heading">
          <span className="configuration-icon blue"><Braces /></span>
          <div><h2>{t('config.rule.workspaceTitle')}</h2></div>
          <Badge variant={collector.status === 'published' ? 'default' : 'outline'}>{ruleState}</Badge>
        </div>
        {candidate ? <>
          <div className="rule-version-row"><span><small>{t('config.rule.statusLabel')}</small><strong>{collector.status === 'published' ? t('overview.facts.publishedFrozen') : t('config.rule.awaitingReview')}</strong></span><span><small>{t('config.rule.modeLabel')}</small><strong>{candidate.mode === 'single' ? t('config.rule.modeSingle') : t('config.rule.modeListDetail')}</strong></span><span><small>{t('config.rule.fieldsLabel')}</small><strong>{t('config.rule.fieldsCount', { total: candidate.fields.length })}</strong></span></div>
          <dl className="rule-facts"><div><dt>{t('config.rule.listSelector')}</dt><dd><code>{candidate.listSelector}</code></dd></div><div><dt>{t('config.rule.pagination')}</dt><dd>{pagination}</dd></div></dl>
          {showRequests && <details className="min-w-0 text-sm">
            <summary className="cursor-pointer">{t('request.list')} · {stages.list.request.method ?? 'GET'}
              {stages.detail && <> · {t('request.detail')} · {stages.detail.request.method ?? 'GET'}</>}
              {!!stages.list.filterVariants?.length && <> · {t('request.variants')} · {stages.list.filterVariants.length}</>}
            </summary>
            <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-all rounded-md bg-muted p-3 text-xs">{JSON.stringify({
              listRequest: stages.list.request, detailRequest: stages.detail?.request, filterVariants: stages.list.filterVariants,
            }, null, 2)}</pre>
          </details>}
        </> : <div className="rule-empty"><WandSparkles /><div><strong>{t('config.rule.emptyTitle')}</strong><p>{t('config.rule.emptyDescription')}</p></div></div>}
        {collector.status === 'draft' && collector.activeRuleVersion && <p className="rule-rebuild-warning">{t('config.rule.rebuildWarning')}</p>}
        <div className="configuration-actions">
          {children}
          <RegenerateRuleDialog disabled={disabled || rulePending} pending={rulePending} hasCandidate={Boolean(candidate)} onRegenerate={onRegenerate} />
          {candidate && <RuleEditorDialog candidate={candidate} disabled={disabled || rulePending} pending={rulePending} onSave={onSaveRule} />}
        </div>
      </DetailPanel>
}

export function RegenerateRuleDialog({ disabled, pending, hasCandidate, prominent = false, onRegenerate }: { disabled: boolean; pending: boolean; hasCandidate: boolean; prominent?: boolean; onRegenerate: (input: ExplorationInput) => Promise<void> }) {
  const { t } = useTranslation('collectorDetail')
  const [open, setOpen] = useState(false)
  const [guidance, setGuidance] = useState('')
  async function submit() {
    const input = { guidance: guidance.trim() || undefined }
    setOpen(false)
    setGuidance('')
    try {
      await onRegenerate(input)
    } catch {
      return
    }
  }
  function handleOpenChange(next: boolean) {
    if (!next && !pending) setGuidance('')
    setOpen(next)
  }
  return <Dialog open={open} onOpenChange={handleOpenChange}><DialogTrigger asChild><Button variant={hasCandidate ? 'outline' : 'default'} size={prominent ? 'lg' : 'default'} disabled={disabled}>{hasCandidate ? <RefreshCw /> : <Rocket />}{pending ? t('config.action.generating') : hasCandidate ? t('config.action.regenerate') : t('header.generateCandidates')}</Button></DialogTrigger><DialogContent><DialogHeader><DialogTitle>{hasCandidate ? t('config.regenerate.dialogTitle') : t('config.generate.dialogTitle')}</DialogTitle><DialogDescription>{hasCandidate ? t('config.regenerate.dialogDescription') : t('config.generate.dialogDescription')}</DialogDescription></DialogHeader><div className="definition-form"><label htmlFor="rule-generation-guidance"><span>{t('config.generate.guidanceLabel')}</span></label><Textarea id="rule-generation-guidance" rows={4} maxLength={500} value={guidance} onChange={(event) => setGuidance(event.target.value)} placeholder={t('config.generate.guidancePlaceholder')} /><small>{t('config.generate.guidanceHint')}</small></div><DialogFooter><Button variant="ghost" onClick={() => setOpen(false)} disabled={pending}>{t('common:action.cancel')}</Button><Button onClick={() => void submit()} disabled={pending}>{pending ? <LoaderCircle className="animate-spin" /> : <WandSparkles />}{pending ? t('config.action.generating') : hasCandidate ? t('config.regenerate.confirm') : t('config.generate.confirm')}</Button></DialogFooter></DialogContent></Dialog>
}

export function RepairRuleDialog({ disabled, pending, onRepair, initialNote = '', triggerLabel, triggerAria }: {
  disabled: boolean
  pending: boolean
  onRepair: (input: RepairInput) => Promise<void>
  initialNote?: string
  triggerLabel?: string
  triggerAria?: string
}) {
  const { t } = useTranslation('collectorDetail')
  const [open, setOpen] = useState(false)
  const [note, setNote] = useState(initialNote)
  async function submit() {
    const input = { note: note.trim() || undefined }
    setOpen(false)
    try {
      await onRepair(input)
      setNote(initialNote)
    } catch {
      return
    }
  }
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild><Button variant={triggerLabel ? 'default' : 'outline'} size={triggerLabel ? 'sm' : 'lg'} disabled={disabled} aria-label={triggerAria ?? t('repair.actionAria')}><Wrench />{triggerLabel ?? t('repair.action')}</Button></DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t('repair.dialogTitle')}</DialogTitle>
          <DialogDescription>{t('repair.dialogDescription')}</DialogDescription>
        </DialogHeader>
        <label className="definition-form">
          <span>{t('repair.noteLabel')}</span>
          <Textarea rows={3} maxLength={500} value={note} onChange={(event) => setNote(event.target.value)} placeholder={t('repair.notePlaceholder')} />
        </label>
        <DialogFooter>
          <Button variant="ghost" onClick={() => setOpen(false)} disabled={pending}>{t('common:action.cancel')}</Button>
          <Button onClick={() => void submit()} disabled={pending}>{pending ? <LoaderCircle className="animate-spin" /> : <Wrench />}{pending ? t('repair.repairing') : t('repair.confirm')}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

export function EvidenceExportButton({ pending, onExport }: { pending: boolean; onExport: () => void }) {
  const { t } = useTranslation('collectorDetail')
  return (
    <Button variant="outline" size="lg" disabled={pending} aria-label={t('evidence.exportAria')} onClick={onExport}>
      {pending ? <LoaderCircle className="animate-spin" /> : <Download />}{pending ? t('evidence.exporting') : t('evidence.export')}
    </Button>
  )
}

type GatherFieldRule = CandidateRule['gatherSpec']['collect']['list']['fields'][string]

type RuleFieldDraft = {
  key: string
  label: string
  selector: string
}

type RuleEditorDraft = {
  listSelector: string
  paginationType: 'none' | 'next_link' | 'page'
  paginationSelector: string
  pageParameter: string
  pageStart: number
  pageStep: number
  maxPages: number
  stopWhenNoItems: boolean
  listFields: RuleFieldDraft[]
  detailFields: RuleFieldDraft[]
}

function listFieldLabels(t: Translator): Record<string, string> {
  return {
    title: t('config.fieldLabels.title'),
    publishTime: t('config.fieldLabels.publishTime'),
    listTitle: t('config.fieldLabels.listTitle'),
    listPublishedAt: t('config.fieldLabels.listPublishedAt'),
    detailUrl: t('config.fieldLabels.detailUrl'),
  }
}

const systemManagedFieldKeys = new Set(['source', 'crawlTime', 'observedAt'])

function fieldDrafts(rules: Record<string, GatherFieldRule>, labels: Record<string, string>): RuleFieldDraft[] {
  return Object.entries(rules).map(([key, rule]) => ({
    key,
    label: labels[key] ?? key,
    selector: rule.selector,
  }))
}

function ruleEditorDraft(candidate: CandidateRule, t: Translator): RuleEditorDraft {
  const outputFields = candidate.mode === 'list_detail' && candidate.gatherSpec.collect.detail
    ? candidate.gatherSpec.collect.detail.fields
    : candidate.gatherSpec.collect.list.fields
  const outputLabels = Object.fromEntries(candidate.fields.map((field) => [field.key, field.label]))
  const pagination = candidate.pagination
  return {
    listSelector: candidate.listSelector,
    paginationType: pagination.type,
    paginationSelector: pagination.type === 'next_link' ? pagination.selector : '',
    pageParameter: pagination.type === 'page' ? pagination.parameter : 'page',
    pageStart: pagination.type === 'page' ? pagination.start : 1,
    pageStep: pagination.type === 'page' ? pagination.step : 1,
    maxPages: 'maxPages' in pagination ? pagination.maxPages : 1,
    stopWhenNoItems: pagination.type === 'page' ? pagination.stopWhenNoItems : true,
    listFields: candidate.mode === 'list_detail'
      ? fieldDrafts(candidate.gatherSpec.collect.list.fields, listFieldLabels(t))
      : [],
    detailFields: fieldDrafts(outputFields, outputLabels),
  }
}

export function candidateInput(candidate: CandidateRule, t: Translator) {
  return ruleEditInput(ruleEditorDraft(candidate, t), candidate.mode)
}

function ruleEditInput(draft: RuleEditorDraft, mode: CandidateRule['mode']): CandidateRuleEditInput {
  const pagination: CandidateRuleEditInput['pagination'] = mode === 'single' || draft.paginationType === 'none'
    ? { type: 'none' }
    : draft.paginationType === 'page'
      ? { type: 'page', parameter: draft.pageParameter.trim(), start: draft.pageStart, step: draft.pageStep, maxPages: draft.maxPages, stopWhenNoItems: draft.stopWhenNoItems }
      : { type: 'next_link', selector: draft.paginationSelector.trim(), maxPages: draft.maxPages, allowCrossHost: false }
  const detailLinkSelector = draft.listFields.find((field) => field.key === 'detailUrl')?.selector.trim() ?? null
  return {
    listSelector: draft.listSelector.trim(),
    detailLinkSelector: mode === 'single' ? null : detailLinkSelector,
    pagination,
    listFields: mode === 'list_detail'
      ? draft.listFields.map(({ key, selector }) => ({ key, selector: selector.trim() }))
      : undefined,
    fields: draft.detailFields.map(({ key, selector }) => ({ key, selector: selector.trim() })),
  }
}

function RuleFieldEditor({ field, onChange }: { field: RuleFieldDraft; onChange: (selector: string) => void }) {
  return <div className="rule-field-editor-row">
    <div className="rule-field-identity"><strong>{field.label}</strong>{field.label !== field.key && <code>{field.key}</code>}</div>
    <div className="rule-field-control"><Input aria-label={`${field.label} selector`} className="selector-input" value={field.selector} onChange={(event) => onChange(event.target.value)} /></div>
  </div>
}

function RuleEditorDialog({ candidate, disabled, pending, onSave }: { candidate: CandidateRule; disabled: boolean; pending: boolean; onSave: (input: CandidateRuleEditInput) => Promise<CollectorDetail> }) {
  const { t } = useTranslation('collectorDetail')
  const [open, setOpen] = useState(false)
  const [draft, setDraft] = useState<RuleEditorDraft>(() => ruleEditorDraft(candidate, t))
  const [requests, setRequests] = useState(() => requestDraft(candidate))
  const page = draft.paginationType === 'page'
  const changes = requestChanges(candidate, requests, page, draft.pageParameter.trim())
  const input = { ...ruleEditInput(draft, candidate.mode), ...changes }
  const original = ruleEditInput(ruleEditorDraft(candidate, t), candidate.mode)
  const changed = JSON.stringify(input) !== JSON.stringify(original)
  const allSelectors = [...(input.listFields ?? []), ...input.fields]
  const paginationValid = input.pagination.type === 'none'
    || ('maxPages' in input.pagination && input.pagination.maxPages > 0 && (input.pagination.type !== 'next_link' || input.pagination.selector.length >= 5))
  const valid = changes !== null && input.listSelector.length >= 5
    && allSelectors.every((field) => field.selector.length >= 5)
    && paginationValid
    && (candidate.mode === 'single' || Boolean(input.detailLinkSelector))
  const changeCount = [
    ...Object.keys(changes ?? {}),
    input.listSelector !== original.listSelector,
    JSON.stringify(input.pagination) !== JSON.stringify(original.pagination),
    ...(input.listFields ?? []).map((field, index) => field.selector !== original.listFields?.[index]?.selector),
    ...input.fields.map((field, index) => field.selector !== original.fields[index]?.selector),
  ].filter(Boolean).length
  function setField(group: 'listFields' | 'detailFields', index: number, selector: string) {
    setDraft((current) => ({
      ...current,
      [group]: current[group].map((field, fieldIndex) => fieldIndex === index ? { ...field, selector } : field),
    }))
  }

  function setDialogOpen(next: boolean) {
    if (next) setRequests(requestDraft(candidate))
    if (next) setDraft(ruleEditorDraft(candidate, t))
    setOpen(next)
  }

  async function submit() {
    try {
      await onSave(input)
      setOpen(false)
    } catch {
      return
    }
  }

  return <Dialog open={open} onOpenChange={setDialogOpen}>
    <DialogTrigger asChild><Button disabled={disabled}><Pencil />{t('config.editor.editRule')}</Button></DialogTrigger>
    <DialogContent className="rule-editor-dialog">
      <DialogHeader className="rule-editor-header">
        <div><DialogTitle>{t('config.editor.editRule')}</DialogTitle><DialogDescription>{t('config.editor.dialogDescription')}</DialogDescription></div>
      </DialogHeader>
      <Tabs defaultValue="edit" className="rule-editor-tabs">
        <div className="rule-editor-tabbar"><TabsList variant="line" aria-label={t('config.editor.viewsAria')}><TabsTrigger value="edit"><Pencil />{t('config.editor.editTab')}</TabsTrigger><TabsTrigger value="contract"><Braces />JSON</TabsTrigger></TabsList></div>
        <TabsContent value="edit" className="rule-editor-edit-panel">
      <div className="rule-editor-scroll">
          <section className="rule-stage-section">
            <div className="rule-stage-marker"><span>1</span></div>
            <div className="rule-stage-content">
              <header><h3>{candidate.mode === 'single' ? t('config.editor.stageSingleTitle') : t('config.editor.stageListTitle')}</h3></header>
              <RequestEditor candidate={candidate} draft={requests} onChange={setRequests} page={page} />
              <label className="rule-primary-selector"><span>Item selector</span><Input aria-label={t('config.editor.listSelectorAria')} className="selector-input" value={draft.listSelector} onChange={(event) => setDraft((current) => ({ ...current, listSelector: event.target.value }))} /></label>
              {candidate.mode === 'list_detail' && <div className="rule-subsection"><div className="rule-subsection-heading"><h4>{t('config.editor.listFields')}</h4></div><div className="rule-field-editor-list">{draft.listFields.map((field, index) => systemManagedFieldKeys.has(field.key) ? null : <RuleFieldEditor key={field.key} field={field} onChange={(selector) => setField('listFields', index, selector)} />)}</div></div>}
              {candidate.mode === 'list_detail' && <div className="rule-subsection pagination-workbench"><div className="rule-subsection-heading"><h4>{t('config.rule.pagination')}</h4></div><div className="pagination-editor"><label><span>{t('config.editor.method')}</span><Select value={draft.paginationType} onValueChange={(value) => setDraft((current) => ({ ...current, paginationType: value as RuleEditorDraft['paginationType'] }))}><SelectTrigger><SelectValue /></SelectTrigger><SelectContent><SelectItem value="next_link">{t('config.editor.nextLink')}</SelectItem><SelectItem value="page">{t('config.editor.pageParam')}</SelectItem></SelectContent></Select></label>{draft.paginationType === 'next_link' ? <label className="pagination-selector"><span>{t('config.editor.nextLinkSelector')}</span><Input aria-label={t('config.editor.nextLinkSelector')} className="selector-input" value={draft.paginationSelector} onChange={(event) => setDraft((current) => ({ ...current, paginationSelector: event.target.value }))} /></label> : <><label><span>{t('config.editor.parameterName')}</span><Input value={draft.pageParameter} onChange={(event) => setDraft((current) => ({ ...current, pageParameter: event.target.value }))} /></label><label><span>{t('config.editor.pageStart')}</span><Input type="number" min={0} value={draft.pageStart} onChange={(event) => setDraft((current) => ({ ...current, pageStart: Number(event.target.value) }))} /></label><label><span>{t('config.editor.pageStep')}</span><Input type="number" min={1} value={draft.pageStep} onChange={(event) => setDraft((current) => ({ ...current, pageStep: Number(event.target.value) }))} /></label></>}<label><span>{t('config.editor.maxPages')}</span><Input type="number" min={1} max={100000} value={draft.maxPages} onChange={(event) => setDraft((current) => ({ ...current, maxPages: Number(event.target.value) }))} /></label>{draft.paginationType === 'page' && <label className="pagination-check"><Checkbox checked={draft.stopWhenNoItems} onCheckedChange={(checked) => setDraft((current) => ({ ...current, stopWhenNoItems: checked === true }))} /><span>{t('config.editor.stopWhenNoItems')}</span></label>}</div></div>}
              {candidate.mode === 'single' && <div className="rule-subsection"><div className="rule-subsection-heading"><h4>{t('config.editor.outputFields')}</h4></div><div className="rule-field-editor-list">{draft.detailFields.map((field, index) => <RuleFieldEditor key={field.key} field={field} onChange={(selector) => setField('detailFields', index, selector)} />)}</div></div>}
            </div>
          </section>
          {candidate.mode === 'list_detail' && <>
            <div className="rule-stage-bridge"><code>detailUrl</code><ArrowRight /><span>{t('flow.detailCollection')}</span></div>
            <section className="rule-stage-section detail-rule-stage">
              <div className="rule-stage-marker"><span>2</span></div>
              <div className="rule-stage-content">
                <header><h3>{t('flow.detailCollection')}</h3></header>
                <RequestEditor detail candidate={candidate} draft={requests} onChange={setRequests} page={page} />
                <div className="rule-subsection"><div className="rule-subsection-heading"><h4>{t('config.editor.outputFields')}</h4></div><div className="rule-field-editor-list">{draft.detailFields.map((field, index) => <RuleFieldEditor key={field.key} field={field} onChange={(selector) => setField('detailFields', index, selector)} />)}</div></div>
              </div>
            </section>
          </>}
      </div>
      <div className="rule-editor-footer"><strong>{!changes ? t('request.invalid') : changed ? t('config.editor.changeCount', { total: changeCount }) : t('config.editor.noChanges')}</strong><DialogFooter><Button variant="ghost" onClick={() => setDialogOpen(false)} disabled={pending}>{t('common:action.cancel')}</Button><Button onClick={() => void submit()} disabled={!changed || !valid || pending}>{pending ? <LoaderCircle className="animate-spin" /> : <Save />}{pending ? t('config.editor.saving') : t('config.editor.saveAsCandidate')}</Button></DialogFooter></div>
        </TabsContent>
        <TabsContent value="contract" className="rule-editor-contract-panel"><ScrollArea className="rule-editor-contract-scroll"><pre className="contract-preview">{JSON.stringify(candidate.gatherSpec, null, 2)}</pre></ScrollArea></TabsContent>
      </Tabs>
    </DialogContent>
  </Dialog>
}

interface ReviewWorkspaceProps {
  candidate: CandidateRule
  collectionFields?: CollectionField[]
  previewItems: HarvestItem[]
  selectedField?: CandidateField
  decisions: Record<string, FieldReviewDecision>
  repairDisabled: boolean
  repairPending: boolean
  onRepair: (input: RepairInput) => Promise<void>
  onSelectField: (field: CandidateField) => void
  onSelectItem: (item: HarvestItem) => void
  onDecision: (key: string, decision: FieldReviewDecision) => void
}

export function ReviewWorkspace({ candidate, collectionFields, previewItems, selectedField, decisions, repairDisabled, repairPending, onRepair, onSelectField, onSelectItem, onDecision }: ReviewWorkspaceProps) {
  const { t } = useTranslation('collectorDetail')
  const decided = candidate.fields.filter((field) => (decisions[field.key] ?? 'pending') !== 'pending').length
  const unresolvedWarnings = candidate.fields.filter((field) => field.warning && (decisions[field.key] ?? 'pending') === 'pending')
  const pending = candidate.fields.length - decided

  const candidateKeys = new Set(candidate.fields.map((field) => field.key))
  const collectionList = collectionFields ?? []
  const hasCollectionContract = collectionList.length > 0
  const coveredCount = collectionList.filter((f) => candidateKeys.has(f.key)).length
  const missingCollectionFields = collectionList.filter((f) => !candidateKeys.has(f.key))
  const missingRequired = missingCollectionFields.filter((f) => f.required)

  return (
    <div className="review-workspace">
      {missingRequired.length > 0 ? (
        <section className="review-blocker">
          <span className="review-blocker-icon"><CircleAlert /></span>
          <div>
            <h2>{t('review.contractGapTitle', { total: missingRequired.length })}</h2>
            <p>
              <strong>{missingRequired.map((field) => field.label || field.key).join(t('review.warningJoin'))}</strong>
              {t('review.contractGapDetail')}
            </p>
          </div>
        </section>
      ) : unresolvedWarnings.length > 0 ? (
        <section className="review-blocker has-recovery">
          <span className="review-blocker-icon"><CircleAlert /></span>
          <div>
            <h2>{t('review.blockingTitle', { total: unresolvedWarnings.length })}</h2>
            <p>{t('review.recoveryExplanation')}</p>
            <div className="review-warning-list">
              {unresolvedWarnings.map((field) => (
                <div className="review-warning-row" key={field.key}>
                  <div className="review-warning-detail">
                    <strong>{field.label}</strong><code>{field.key}</code>
                    <p>{field.warning}</p>
                  </div>
                  <div className="review-warning-actions">
                    <RepairRuleDialog
                      key={`${candidate.digest}:${field.key}`}
                      disabled={repairDisabled}
                      pending={repairPending}
                      onRepair={onRepair}
                      triggerLabel={t('review.repairField')}
                      triggerAria={t('review.repairFieldAria', { key: field.key })}
                      initialNote={t('review.repairGuidance', {
                        key: field.key.slice(0, 80),
                        label: field.label.slice(0, 100),
                        warning: (field.warning ?? '').slice(0, 160),
                      }).slice(0, 500)}
                    />
                    <Button variant="outline" size="sm" onClick={() => onSelectField(field)} aria-label={t('review.viewFieldEvidence', { label: field.label })}>
                      <PanelRightOpen />{t('review.viewEvidence')}
                    </Button>
                  </div>
                </div>
              ))}
            </div>
            <p className="review-recovery-consequence">{t('review.recoveryConsequence')}</p>
          </div>
        </section>
      ) : (
        <section className="review-blocker is-clear">
          <span className="review-blocker-icon"><ShieldCheck /></span>
          <div>
            <h2>{t('review.clearTitle')}</h2>
            <p>{t('review.clearDescription')}</p>
          </div>
        </section>
      )}
      <div role="group" className="review-summary-strip" aria-label={t('review.summaryAria')}>
        <span><strong>{candidate.fields.length}</strong><small>{t('review.fieldsLabel')}</small></span>
        <span><strong>{decided}</strong><small>{t('review.decidedLabel')}</small></span>
        <span className={pending > 0 ? 'attention' : ''}><strong>{pending}</strong><small>{t('review.pendingLabel')}</small></span>
        {hasCollectionContract && (
          <span>
            <strong>{coveredCount}/{collectionList.length}</strong>
            <small>{t('review.contractCoverageLabel')}</small>
          </span>
        )}
        {missingRequired.length > 0 && (
          <span className="attention">
            <strong>{missingRequired.length}</strong>
            <small>{t('review.missingRequiredLabel')}</small>
          </span>
        )}
        <span><strong>{previewItems.length}</strong><small>{t('review.validatedSamples')}</small></span>
      </div>
      <Tabs defaultValue="fields" className="review-content-tabs">
        <TabsList variant="line"><TabsTrigger value="fields">{t('review.fieldsTab')}</TabsTrigger><TabsTrigger value="samples">{t('review.samplesTab')} <span className="tab-count neutral">{previewItems.length}</span></TabsTrigger></TabsList>
        <TabsContent value="fields">
          <section className="review-field-section">
            <div className="section-heading"><div><h2>{t('review.sectionTitle')}</h2><p>{t('review.sectionDescription')}</p></div><span className="review-count">{t('review.decidedCount', { decided, total: candidate.fields.length })}</span></div>
            <div className="field-table review-field-table">
              <div className="field-table-head"><span>{t('review.fieldsLabel')}</span><span>{t('common:evidence.extractSample')}</span><span>{t('common:evidence.confidence')}</span><span>{t('common:evidence.reviewDecision')}</span><span aria-hidden="true" /></div>
              {candidate.fields.map((field) => (
                <div className={`field-row ${selectedField?.key === field.key ? 'is-selected' : ''}`} key={field.key}>
                  <div className="field-name-button">
                    <strong>{field.label}</strong>
                    <small>
                      {field.key} · {field.required ? t('review.required') : t('review.optional')}
                      {hasCollectionContract && (
                        collectionList.some((cf) => cf.key === field.key)
                          ? ` · ${t('review.matchedContract')}`
                          : ` · ${t('review.extraField')}`
                      )}
                      {field.warning ? t('review.warningSuffix') : ''}
                    </small>
                  </div>
                  <span className="truncate-cell">{field.sample}</span>
                  <span className="confidence"><i style={{ width: `${field.confidence * 100}%` }} />{Math.round(field.confidence * 100)}%</span>
                  <span className="decision-cell">
                    <Select value={decisions[field.key] ?? 'pending'} onValueChange={(value) => onDecision(field.key, value as FieldReviewDecision)}>
                      <SelectTrigger size="sm" aria-label={t('review.decisionAria', { label: field.label })}><SelectValue /></SelectTrigger>
                      <SelectContent>
                        <SelectItem value="pending">{t('review.pendingOption')}</SelectItem>
                        {!field.warning && <SelectItem value="approved">{t('review.approveOption')}</SelectItem>}
                        {field.warning && <SelectItem value="risk_accepted">{t('review.riskAcceptOption')}</SelectItem>}
                        {!field.required && <SelectItem value="excluded">{t('review.excludeOption')}</SelectItem>}
                      </SelectContent>
                    </Select>
                  </span>
                  <Button variant="ghost" size="icon-sm" aria-label={t('review.viewFieldEvidence', { label: field.label })} title={t('review.viewEvidence')} onClick={() => onSelectField(field)}><PanelRightOpen /></Button>
                </div>
              ))}
            </div>
            {missingCollectionFields.length > 0 && (
              <div className="missing-fields-section" style={{ marginTop: '1.75rem', paddingTop: '1.25rem', borderTop: '1px solid var(--border)' }}>
                <div className="section-heading">
                  <div>
                    <h2>{t('review.missingFieldsTitle')}</h2>
                    <p>{t('review.missingFieldsDescription')}</p>
                  </div>
                  <span className="review-count">{t('review.missingCount', { total: missingCollectionFields.length })}</span>
                </div>
                <div className="field-table review-field-table">
                  <div className="field-table-head">
                    <span>{t('review.fieldsLabel')}</span>
                    <span>{t('review.requirementStatus')}</span>
                    <span>{t('review.runtimeTreatment')}</span>
                    <span>{t('review.gapSeverity')}</span>
                    <span aria-hidden="true" />
                  </div>
                  {missingCollectionFields.map((field) => (
                    <div className="field-row" style={{ opacity: 0.85 }} key={field.key}>
                      <div className="field-name-button">
                        <strong>{field.label || field.key}</strong>
                        <small>{field.key} · {field.type}</small>
                      </div>
                      <span className="truncate-cell text-muted-foreground">{t('review.sourceNotProvided')}</span>
                      <span className="truncate-cell font-mono text-xs text-muted-foreground">{t('review.fillsNull')}</span>
                      <span className="decision-cell">
                        {field.required ? (
                          <Badge variant="destructive">{t('review.gapBlocker')}</Badge>
                        ) : (
                          <Badge variant="secondary">{t('review.gapOptional')}</Badge>
                        )}
                      </span>
                      <span aria-hidden="true" />
                    </div>
                  ))}
                </div>
              </div>
            )}
          </section>
        </TabsContent>
        <TabsContent value="samples"><section className="review-sample-section"><div className="section-heading"><div><h2>{t('review.samplesTitle')}</h2><p>{t('review.samplesDescription')}</p></div></div><SampleList items={previewItems} onSelect={onSelectItem} /></section></TabsContent>
      </Tabs>
    </div>
  )
}

function CollectionFlow({ candidate, sourceUrl }: { candidate: CandidateRule; sourceUrl: string }) {
  const { t } = useTranslation('collectorDetail')
  const entrypoint = candidate.gatherSpec.sourceContext.entrypoints[candidate.gatherSpec.collect.list.request.entrypointIndex ?? 0] ?? sourceUrl
  const pagination = candidate.pagination.type === 'page'
    ? t('flow.paginationPage', { parameter: candidate.pagination.parameter, start: candidate.pagination.start, maxPages: candidate.pagination.maxPages })
    : candidate.pagination.type === 'next_link'
    ? t('flow.paginationNextLink', { selector: candidate.pagination.selector, maxPages: candidate.pagination.maxPages })
    : t('flow.paginationNone')
  const singleStage = candidate.mode === 'single'
  const listPublishedAtSelector = !singleStage && 'listPublishedAt' in candidate.gatherSpec.collect.list.fields
    ? candidate.gatherSpec.collect.list.fields.listPublishedAt?.selector
    : undefined
  return <section className="crawl-plan" aria-label={singleStage ? t('flow.singleAria') : t('flow.listDetailAria')}>
    <div className="crawl-plan-heading"><div><h2>{singleStage ? t('flow.singleTitle') : t('flow.listDetailTitle')}</h2><p>{singleStage ? t('flow.singleDescription') : t('flow.listDetailDescription')}</p></div><Badge variant="outline">{singleStage ? '1 STAGE' : '2 STAGES'}</Badge></div>
    <div className={`crawl-stage-grid ${singleStage ? 'single-stage' : ''}`}>
      <article className="crawl-stage-card list-stage">
        <div className="crawl-stage-title"><span>{singleStage ? <FileSearch /> : <ListTree />}</span><div><small>STAGE 01</small><h3>{singleStage ? t('flow.stageDirect') : t('flow.stageList')}</h3></div></div>
        <dl><div><dt>{t('common:evidence.entryUrl')}</dt><dd><code>{entrypoint}</code></dd></div><div><dt>Item selector</dt><dd><code>{candidate.listSelector}</code></dd></div>{!singleStage && <div><dt>{t('flow.detailLink')}</dt><dd><code>{candidate.detailLinkSelector}</code></dd></div>}{listPublishedAtSelector && <div><dt>{t('flow.listTime')}</dt><dd><code>{listPublishedAtSelector}</code></dd></div>}<div><dt>{t('common:evidence.paginationStrategy')}</dt><dd>{pagination}</dd></div></dl>
        <p>{singleStage ? <ShieldCheck /> : <Route />}{singleStage ? t('flow.singleQualityNote') : t('flow.listSampleNote', { listPages: candidate.discovery.listPagesSampled, detailUrls: candidate.discovery.detailUrlsDiscovered })}</p>
      </article>
      {!singleStage && <><ArrowRight className="crawl-stage-arrow" aria-hidden="true" />
      <article className="crawl-stage-card detail-stage">
        <div className="crawl-stage-title"><span><FileSearch /></span><div><small>STAGE 02</small><h3>{t('flow.detailCollection')}</h3></div></div>
        <dl><div><dt>{t('flow.requestInput')}</dt><dd>{t('flow.requestInputValue')}</dd></div><div><dt>{t('flow.fieldExtraction')}</dt><dd>{t('flow.fieldExtractionValue', { total: candidate.fields.length })}</dd></div><div><dt>{t('flow.qualityFinalization')}</dt><dd>{t('flow.qualityFinalizationValue')}</dd></div><div><dt>{t('flow.validationCoverage')}</dt><dd>{t('flow.validationCoverageValue', { validated: candidate.discovery.detailPagesValidated, total: candidate.discovery.detailPagesValidated })}</dd></div></dl>
        <p><ShieldCheck />{t('flow.detailBoundaryNote')}</p>
      </article></>}
    </div>
    {!singleStage && <div className="detail-url-samples"><span>{t('flow.detailUrlSamples')}</span>{candidate.discovery.detailUrlSamples.map((url) => <code key={url}>{url}</code>)}</div>}
  </section>
}

export function isSingleStageSource(sourceUrl: string) {
  return /(?:single|detail-only)/.test(new URL(sourceUrl).pathname)
}

export function PublishDialog({ candidate, decisions, pending, disabled, lockReason, onPublish }: { candidate: CandidateRule; decisions: Record<string, FieldReviewDecision>; pending: boolean; disabled: boolean; lockReason?: string | null; onPublish: () => void }) {
  const { t } = useTranslation('collectorDetail')
  const { user } = useAuth()
  const accepted = Object.values(decisions).filter((decision) => decision === 'approved').length
  const riskAccepted = Object.values(decisions).filter((decision) => decision === 'risk_accepted').length
  const excluded = Object.values(decisions).filter((decision) => decision === 'excluded').length
  return <Dialog><DialogTrigger asChild><Button size="lg" disabled={disabled || pending || Boolean(lockReason)} title={lockReason ?? undefined}>{pending ? <><LoaderCircle className="animate-spin" />{t('publish.inProgress')}</> : <><FileCheck2 />{t('publish.trigger')}</>}</Button></DialogTrigger><DialogContent><DialogHeader><DialogTitle>{t('publish.title')}</DialogTitle><DialogDescription>{t('publish.description')}</DialogDescription></DialogHeader><div className="dialog-proof"><span><strong>{t('publish.reviewer')}</strong>{user.displayName || user.username}</span><span><strong>{t('publish.fieldDecisions')}</strong>{t('publish.decisionSummary', { approved: accepted, riskAccepted, excluded })}</span><span><strong>{t('publish.qualityChecks')}</strong>{t('publish.qualitySummary', { passed: candidate.passedChecks, warnings: candidate.warningChecks })}</span></div><DialogFooter><DialogClose asChild><Button variant="ghost">{t('publish.backToReview')}</Button></DialogClose><DialogClose asChild><Button onClick={onPublish} disabled={pending || disabled}>{pending ? t('publish.confirming') : t('publish.confirm')}</Button></DialogClose></DialogFooter></DialogContent></Dialog>
}
