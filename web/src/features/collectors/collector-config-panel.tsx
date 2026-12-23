import { FrequencyFields, cronForDraft, scheduleDraft, scheduleLabel } from './frequency'
import { boundProfile, EffectiveRate, SourceNetwork, validRates } from './source-network'
import type { TFunction } from 'i18next'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Plus, CalendarRange, CalendarClock, Copy, ExternalLink, Globe2, ChevronDown, Settings2, LockKeyhole, LoaderCircle, Pencil, RefreshCw, Save, WandSparkles } from 'lucide-react'
import { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useSearchParams } from 'react-router-dom'
import { ApiRequestError, api } from '@/api/client'
import { useAuth } from '@/features/auth/auth-gate'
import { AccessProfileDialog, canReadProfiles, useProfiles } from '@/features/settings/access-profiles'
import { RuleEditorDialog } from './collector-rule-workspace'
import type { AccessProfile, ProfileBinding, CandidateRuleEditInput, CollectionPolicy, CollectionPolicyInput, CollectorDetail, CollectorSchedule, CollectorScheduleInput, ExplorationInput, UpdateCollectorInput } from '@/api/types'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Textarea } from '@/components/ui/textarea'
import { collectorDisplayName } from './collector-presentation'
import { ManagementError } from './collector-management'

type Translator = TFunction<'collectorDetail', undefined>

export function CollectorConfiguration({
  collector,
  disabled,
  definitionPending,
  binding,
  children,
  onSaveRule,
  onSaveDefinition,
  onRegenerate,
}: {
  collector: CollectorDetail
  disabled: boolean
  definitionPending: boolean
  binding: boolean
  children: React.ReactNode
  onSaveRule: (input: CandidateRuleEditInput) => Promise<CollectorDetail>
  onSaveDefinition: (input: UpdateCollectorInput, key: string) => Promise<CollectorDetail>
  onRegenerate: (input?: ExplorationInput) => Promise<void>
}) {
  const [params] = useSearchParams()
  const networkParams = new URLSearchParams(params)
  networkParams.delete('tab')
  networkParams.set('section', 'config')
  networkParams.set('edit', 'definition')
  networkParams.set('network', '1')
  const { t } = useTranslation('collectorDetail')
  const { user, authEnabled } = useAuth()
  const profiles = useProfiles()
  const ref = sourceBinding(collector)
  const current = profiles.data?.find(item => item.id === ref?.profileId)
  const accessLabel = ref ? `${current?.name ?? ref.profileId} · v${ref.version}` : t('settings:access.none')
  const stages = collector.candidate?.gatherSpec?.collect
  const summary = [
    collector.egressPolicy && collector.egressPolicy.mode !== 'direct' && t('settings:network.' + collector.egressPolicy.mode),
    collector.rateLimitOverride && t('config.limits'),
    stages && [stages.list.request, stages.detail?.request].some(request => request?.method === 'POST') && 'POST',
    !!stages?.list.filterVariants?.length && t('config.filters'),
  ].filter(Boolean).join(' · ')
  const [copyState, setCopyState] = useState<'idle' | 'copied' | 'failed'>('idle')
  const [copying, setCopying] = useState(false)
  const canOpenUrl = /^https?:\/\//i.test(collector.sourceUrl)

  async function copyUrl() {
    setCopying(true)
    try {
      await navigator.clipboard.writeText(collector.sourceUrl)
      setCopyState('copied')
    } catch {
      setCopyState('failed')
    } finally {
      setCopying(false)
    }
  }

  return (
    <>
    <section className="collector-configuration-grid" aria-label={t('config.entryAria')}>
      <article className="configuration-card definition-card">
        <div className="configuration-heading">
          <span className="configuration-icon teal"><Globe2 /></span>
          <div><h2>{t('config.entryTitle')}</h2></div>
          <DefinitionDialog
            accessLabel={accessLabel}
            collector={collector}
            disabled={disabled}
            pending={definitionPending}
            onSave={onSaveDefinition}
            onRegenerate={onRegenerate}
          />
        </div>
        <div className="source-entry-url">
          <code>{collector.sourceUrl}</code>
          <div className="source-entry-tools">
            <Button variant="ghost" size="icon-sm" disabled={copying} aria-label={t('config.copyUrl')} title={t('config.copyUrl')} onClick={() => void copyUrl()}><Copy /></Button>
            {canOpenUrl && <Button asChild variant="ghost" size="icon-sm"><a href={collector.sourceUrl} target="_blank" rel="noopener noreferrer" aria-label={t('config.openUrl')} title={t('config.openUrl')}><ExternalLink /></a></Button>}
          </div>
        </div>
        <p className="source-copy-feedback" role="status">{copyState === 'idle' ? '' : t(copyState === 'copied' ? 'config.urlCopied' : 'config.urlCopyFailed')}</p>
        <dl className="configuration-facts">
          <div><dt>{t('config.definition.intent')}</dt><dd>{collector.intent}</dd></div>
        </dl>
      </article>
    </section>
    {canReadProfiles(authEnabled, user.role) && <AccessRow collector={collector} profiles={profiles} current={current}
      label={accessLabel} disabled={disabled || binding || definitionPending} save={onSaveDefinition} />}
    {children}
    <details className="source-output-details source-advanced">
      <summary><Settings2 size={16} />{t('config.advanced')}<span className="text-xs text-muted-foreground">{summary}</span><ChevronDown size={16} /></summary>
      <div className="flex flex-wrap gap-2">
        {!disabled && <Button size="sm" variant="outline" asChild><Link to={'?' + networkParams}>{t('collectors:sites.network')}</Link></Button>}
        {collector.candidate && <RuleEditorDialog candidate={collector.candidate} disabled={disabled || binding} pending={binding} onSave={onSaveRule} />}
      </div>
        {['administrator', 'engineer'].includes(user.role) && <p className="my-2 text-sm">{t('settings:network.source')} · {t('settings:network.' + (collector.egressPolicy?.mode ?? 'direct'))} · {t('settings:network.summary', {
          concurrency: collector.rateLimitOverride?.maxConcurrency ?? t('settings:network.inherit'),
          rps: collector.rateLimitOverride?.requestsPerSecond ?? t('settings:network.inherit'),
        })}<EffectiveRate limit={collector.effectiveRateLimit} /></p>}
        <details className="source-contract-details"><summary><LockKeyhole size={14} />{t('config.definition.dataContract')}</summary><code>{collector.collectionVersion}</code></details>
        <details className="source-contract-details"><summary>{t('config.technical')}</summary>
          <code>{collector.id} · {collector.collectionId} · {collector.activeRuleVersion} · {collector.candidate?.digest}</code>
        </details>
    </details>
    </>
  )
}

function sourceBinding(collector: CollectorDetail) {
  const ref = collector.accessProfileRef ?? collector.candidate?.gatherSpec?.sourceContext?.accessProfileRef
  return ref && 'accessProfileId' in ref
    ? { profileId: ref.accessProfileId, version: ref.accessProfileVersionId, shapeDigest: undefined }
    : ref
}

function AccessRow({ collector, profiles, current, label, disabled, save }: {
  collector: CollectorDetail
  profiles: ReturnType<typeof useProfiles>
  current?: AccessProfile
  label: string
  disabled: boolean
  save: (input: UpdateCollectorInput, key: string) => Promise<CollectorDetail>
}) {
  const { t } = useTranslation('settings')
  const { user } = useAuth()
  const admin = user.role === 'administrator'
  const writable = admin || user.role === 'engineer'
  const ref = sourceBinding(collector)
  const [dialog, setDialog] = useState<'create' | 'verify'>()
  const [selection, setSelection] = useState('')
  const [createdFailed, setCreatedFailed] = useState(false)
  const submission = useRef<{ body: string; key: string } | null>(null)
  const active = profiles.data?.filter(item => item.secretState === 'configured' && !item.disabledAt)
  const selected = active?.find(item => item.id === selection)
  const valid = current && current.secretState === 'configured' && !current.disabledAt && current.version === ref?.version
    && (!ref.shapeDigest || current.shapeDigest === ref.shapeDigest)
  const pool = collector.egressPolicy?.mode === 'pool'
  const https = /^https:\/\//i.test(collector.sourceUrl) && URL.canParse(collector.sourceUrl)
  const blocked = disabled || pool || !https

  async function bind(profile: AccessProfile | null, created = false) {
    setCreatedFailed(false)
    if (profile && (profile.secretState !== 'configured' || profile.disabledAt || blocked)) {
      setCreatedFailed(created)
      return
    }
    const { name, sourceUrl, intent, managementRevision } = collector
    const accessProfileRef: ProfileBinding | null = profile
      ? { profileId: profile.id, version: profile.version, shapeDigest: profile.shapeDigest } : null
    const input = { name, sourceUrl, intent, managementRevision: managementRevision ?? 0, accessProfileRef }
    const body = JSON.stringify(input)
    if (submission.current?.body !== body) submission.current = { body, key: crypto.randomUUID() }
    try {
      await save(input, submission.current.key)
      submission.current = null
      setSelection('')
    } catch {
      // The page displays the PATCH error. Distinguish partial success from a failed create.
      setCreatedFailed(created)
    }
  }

  return <section aria-label={t('access.title')} className="flex min-w-0 flex-wrap items-center gap-2 rounded-lg border bg-card px-3.5 py-3 text-sm">
    <LockKeyhole size={16} className="text-muted-foreground" />
    <h2 className="font-semibold">{t('access.title')}</h2>
    <span className="min-w-0 max-w-60 truncate text-muted-foreground" title={label}>{label}</span>
    {ref && profiles.isSuccess && <span className={valid ? 'rounded bg-muted px-2 py-1 text-xs' : 'rounded bg-destructive/10 px-2 py-1 text-xs text-destructive'}>
      {t(valid ? 'access.valid' : 'access.invalid')}
    </span>}
    <div className="ml-auto flex flex-wrap items-center gap-2">
      {profiles.isError && <Button size="sm" variant="ghost" onClick={() => void profiles.refetch()}>{t('common:action.retry')}</Button>}
      {writable && <>
        <select className="h-8 w-44 rounded-md border bg-card px-2 text-xs" aria-label={t('access.choose')} value={selection}
          disabled={blocked || !profiles.isSuccess} onChange={e => setSelection(e.target.value)}>
          <option value="">{t('access.choose')}</option>
          {active?.map(item => <option key={item.id} value={item.id}>{item.name} · v{item.version}</option>)}
        </select>
        <Button size="sm" variant="outline" disabled={blocked || !selected || (valid && selected.id === current.id)}
          onClick={() => selected && void bind(selected)}>{t(ref ? 'access.switch' : 'access.bind')}</Button>
        {!ref && admin && <Button size="sm" disabled={blocked} onClick={() => setDialog('create')}><Plus />{t('access.create')}</Button>}
        {ref && <Button size="sm" variant="outline" disabled={disabled} onClick={() => void bind(null)}>{t('access.unbind')}</Button>}
        {ref && admin && <Button size="sm" variant="outline" disabled={!valid || blocked} onClick={() => setDialog('verify')}>{t('access.verify')}</Button>}
      </>}
      {ref && <Button size="sm" variant="ghost" asChild><Link to="/settings?tab=access">{t('access.manage')}</Link></Button>}
    </div>
    {writable && (pool || !https || collector.candidate) && <p className="basis-full text-xs text-muted-foreground">
      {t(pool ? 'network.beforeBind' : !https ? 'access.https' : 'access.candidate')}
    </p>}
    {createdFailed && <p role="alert" className="basis-full text-xs text-destructive">{t('access.partial')}</p>}
    {dialog === 'create' && admin && <AccessProfileDialog action={{ kind: 'create' }} sourceUrl={collector.sourceUrl}
      close={() => setDialog(undefined)} onCreated={profile => { setSelection(profile.id); void bind(profile, true) }} />}
    {dialog === 'verify' && admin && current && <AccessProfileDialog action={{ kind: 'verify', profile: current }}
      sourceUrl={collector.sourceUrl} close={() => setDialog(undefined)} />}
  </section>
}

function DefinitionDialog({ accessLabel, collector, disabled, pending: saving, onSave, onRegenerate }: {
  collector: CollectorDetail
  disabled: boolean
  accessLabel: string
  pending: boolean
  onSave: (input: UpdateCollectorInput, key: string) => Promise<CollectorDetail>
  onRegenerate: (input?: ExplorationInput) => Promise<void>
}) {
  const { t } = useTranslation('collectorDetail')
  const { user } = useAuth()
  const network = ['administrator', 'engineer'].includes(user.role)
  const displayName = collectorDisplayName(collector.name)
  const queryClient = useQueryClient()
  const [params, setParams] = useSearchParams()
  const open = params.get('edit') === 'definition' && !disabled
  const initialDraft = { name: displayName, intent: collector.intent, sourceUrl: collector.sourceUrl, managementRevision: collector.managementRevision ?? 0 }
  const [draft, setDraft] = useState<UpdateCollectorInput>(initialDraft)
  const [error, setError] = useState<Error | null>(null)
  const submission = useRef<{ body: string; key: string } | null>(null)
  const reload = useMutation({
    mutationFn: () => api.collector(collector.id),
    onSuccess: value => {
      queryClient.setQueryData(['collector', collector.id], value)
      setDraft({ name: collectorDisplayName(value.name), intent: value.intent, sourceUrl: value.sourceUrl, managementRevision: value.managementRevision ?? 0 })
      setError(null)
    },
  })
  const [wasOpen, setWasOpen] = useState(open)
  if (wasOpen !== open) {
    setWasOpen(open)
    if (open) {
      reload.reset()
      setDraft(initialDraft)
      setError(null)
    }
  }
  const pending = saving || reload.isPending
  const [action, setAction] = useState<'save' | 'regenerate' | null>(null)
  const changed = draft.egressPolicy !== undefined || draft.rateLimitOverride !== undefined || draft.name.trim() !== displayName || draft.intent.trim() !== collector.intent || draft.sourceUrl.trim() !== collector.sourceUrl
  const ruleInputChanged = draft.intent.trim() !== collector.intent || draft.sourceUrl.trim() !== collector.sourceUrl
  const rates = draft.rateLimitOverride
  const valid = !(boundProfile(collector) && (draft.egressPolicy ?? collector.egressPolicy)?.mode === 'pool')
    && validRates(rates)
    && Boolean(draft.name.trim() && draft.intent.trim() && draft.sourceUrl.trim())

  function handleOpenChange(nextOpen: boolean) {
    if (pending) return
    const next = new URLSearchParams(params)
    if (nextOpen) next.set('edit', 'definition')
    else { next.delete('edit'); next.delete('network') }
    setParams(next, { replace: true })
  }

  async function submit(regenerate: boolean) {
    if (pending || disabled || !changed || !valid) return
    setAction(regenerate ? 'regenerate' : 'save')
    setError(null)
    try {
      const input = { ...draft, name: draft.name.trim() === displayName ? collector.name : draft.name.trim(), intent: draft.intent.trim(), sourceUrl: draft.sourceUrl.trim() }
      const body = JSON.stringify(input)
      if (submission.current?.body !== body) submission.current = { body, key: crypto.randomUUID() }
      await onSave(input, submission.current.key)
      const next = new URLSearchParams(params); next.delete('edit'); next.delete('network'); setParams(next, { replace: true })
      if (regenerate) await onRegenerate({})
    } catch (reason) {
      setError(reason instanceof Error ? reason : new Error(String(reason)))
    } finally {
      setAction(null)
    }
  }

  return <Dialog open={open} onOpenChange={handleOpenChange}>
    <DialogTrigger asChild><Button variant="ghost" size="sm" disabled={disabled}><Pencil />{t('config.definition.edit')}</Button></DialogTrigger>
    <DialogContent className="definition-dialog" showCloseButton={!pending} onInteractOutside={event => event.preventDefault()} onEscapeKeyDown={event => { if (pending) event.preventDefault() }}>
      <DialogHeader><DialogTitle>{t('config.definition.dialogTitle')}</DialogTitle><DialogDescription>{t('config.definition.dialogDescription')}</DialogDescription></DialogHeader>
      <div className="definition-form">
        <label><span>{t('overview.facts.sourceUrl')}</span><Input disabled={pending} type="url" className="selector-input" value={draft.sourceUrl} onChange={event => setDraft(current => ({ ...current, sourceUrl: event.target.value }))} /></label>
        <label><span>{t('config.definition.name')}</span><Input disabled={pending} value={draft.name} onChange={event => setDraft(current => ({ ...current, name: event.target.value }))} /></label>
        <label><span>{t('config.definition.intent')}</span><Textarea disabled={pending} rows={5} value={draft.intent} onChange={event => setDraft(current => ({ ...current, intent: event.target.value }))} /></label>
        <p className="break-all text-xs text-muted-foreground">{t('settings:access.current', { label: accessLabel })}</p>
        {network && open && <details open={params.has('network')}><summary className="cursor-pointer text-sm">{t('collectors:sites.network')}</summary><SourceNetwork key={draft.managementRevision} collector={collector} draft={draft} disabled={pending} change={patch => setDraft(current => ({ ...current, ...patch }))} /></details>}
      </div>
      {ruleInputChanged && <Alert><RefreshCw /><AlertTitle>{t('config.definition.newRuleTitle')}</AlertTitle><AlertDescription>{t('config.definition.newRuleDescription')}</AlertDescription></Alert>}
      <ManagementError error={error} />
      {error instanceof ApiRequestError && error.code === 'COLLECTOR_CONFLICT' && <Button variant="outline" disabled={pending || reload.isPending} onClick={() => reload.mutate()}><RefreshCw />{t('collectors:management.reload')}</Button>}
      <ManagementError error={reload.error} />
      <DialogFooter><Button variant="ghost" onClick={() => handleOpenChange(false)} disabled={pending}>{t('common:action.cancel')}</Button><Button variant="outline" onClick={() => void submit(false)} disabled={!changed || !valid || pending}>{action === 'save' ? <LoaderCircle className="animate-spin" /> : <Save />}{ruleInputChanged ? t('config.definition.saveOnly') : t('config.definition.save')}</Button>{ruleInputChanged && <Button onClick={() => void submit(true)} disabled={!changed || !valid || pending}>{action === 'regenerate' ? <LoaderCircle className="animate-spin" /> : <WandSparkles />}{action === 'regenerate' ? t('config.action.generating') : t('config.definition.saveAndRegenerate')}</Button>}</DialogFooter>
    </DialogContent>
  </Dialog>
}

function scheduleTime(value: string | null, t: Translator, language: string) {
  if (!value) return t('schedule.pendingCalculation')
  return new Intl.DateTimeFormat(language, { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Shanghai' }).format(new Date(value))
}

export function SchedulePanel({ schedule, disabled, pending, onSave }: {
  schedule: CollectorSchedule
  disabled: boolean
  pending: boolean
  onSave: (input: CollectorScheduleInput) => void
}) {
  const { t, i18n } = useTranslation('collectorDetail')
  const initial = scheduleDraft(schedule)
  const [draft, setDraft] = useState(initial)
  const [open, setOpen] = useState(false)
  const cronExpression = !draft.enabled || cronForDraft(draft) === cronForDraft(initial)
    ? schedule.cronExpression : cronForDraft(draft)
  const input: CollectorScheduleInput = { enabled: draft.enabled, cronExpression, timezone: schedule.timezone, overlapPolicy: schedule.overlapPolicy }
  const current: CollectorScheduleInput = { enabled: schedule.enabled, cronExpression: schedule.cronExpression, timezone: schedule.timezone, overlapPolicy: schedule.overlapPolicy }
  const changed = JSON.stringify(input) !== JSON.stringify(current)
  const valid = (!draft.enabled || draft.preset === 'custom' || draft.preset === 'every_6h' || !!draft.time) && cronExpression.trim().split(/\s+/).length === 5

  function setDialogOpen(next: boolean) {
    if (next) setDraft(scheduleDraft(schedule))
    setOpen(next)
  }

  function submit() {
    onSave(input)
    setOpen(false)
  }

  return <section className="schedule-panel" aria-label={t('schedule.panelAria')}>
    <div className="collection-policy-heading">
      <span className="policy-icon schedule-icon"><CalendarClock /></span>
      <div><h2>{t('schedule.title')}</h2></div>
      <Dialog open={open} onOpenChange={setDialogOpen}><DialogTrigger asChild><Button variant="outline" size="sm" disabled={disabled}><Pencil />{t('schedule.configure')}</Button></DialogTrigger><DialogContent className="schedule-dialog"><DialogHeader><DialogTitle>{t('schedule.dialogTitle')}</DialogTitle><DialogDescription>{t('schedule.dialogDescription')}</DialogDescription></DialogHeader>
        <div className="schedule-controls">
          <label className="schedule-enabled"><Checkbox checked={draft.enabled} onCheckedChange={(checked) => setDraft((currentDraft) => ({ ...currentDraft, enabled: checked === true }))} /><span><strong>{t('schedule.enableAuto')}</strong><small>{t('schedule.enableAutoHint')}</small></span></label>
          <FrequencyFields draft={draft} setDraft={setDraft} />
          <div className="schedule-guardrails"><span><small>{t('schedule.timezone')}</small><strong>{schedule.timezone}</strong></span><span><small>{t('schedule.conflict')}</small><strong>{t('schedule.skipConflict')}</strong></span><span><small>{t('schedule.actualCron')}</small><code>{cronExpression}</code></span></div>
        </div>
        <DialogFooter><DialogClose asChild><Button variant="ghost">{t('common:action.cancel')}</Button></DialogClose><Button onClick={submit} disabled={disabled || !changed || !valid}>{pending ? <LoaderCircle className="animate-spin" /> : <Save />}{pending ? t('schedule.saving') : t('schedule.save')}</Button></DialogFooter>
      </DialogContent></Dialog>
    </div>
    <div className="policy-summary-grid schedule-summary-grid">
      <span><small>{t('schedule.frequencyLabel')}</small><strong>{schedule.enabled ? scheduleLabel(schedule.cronExpression, t) : schedule.pauseReason ? t('collectors:pause.' + schedule.pauseReason) : t('schedule.manualOnly')}</strong></span>
      {schedule.enabled && <span><small>{t('schedule.nextRun')}</small><strong>{scheduleTime(schedule.nextRunAt, t, i18n.language)}</strong></span>}
    </div>
  </section>
}

export function CollectionPolicyPanel({
  policy,
  disabled,
  pending,
  onSave,
}: {
  policy: CollectionPolicy | null
  disabled: boolean
  pending: boolean
  onSave: (input: CollectionPolicyInput) => void
}) {
  const { t } = useTranslation('collectorDetail')
  const initial: CollectionPolicyInput = policy
    ? {
        mode: policy.mode,
        initialWindowDays: policy.initialWindowDays,
        lookbackDays: policy.lookbackDays,
        consecutiveOlderPages: policy.consecutiveOlderPages,
        maxPages: policy.maxPages,
        maxItems: policy.maxItems,
        timezone: policy.timezone,
        ...(policy.checkpointMode ? { checkpointMode: policy.checkpointMode } : {}),
      }
    : {
        mode: 'rolling_incremental',
        initialWindowDays: 30,
        lookbackDays: 3,
        consecutiveOlderPages: 2,
        maxPages: 20,
        maxItems: 300,
        timezone: 'Asia/Shanghai',
      }
  const [draft, setDraft] = useState<CollectionPolicyInput>(initial)
  const [open, setOpen] = useState(false)
  const changed = JSON.stringify(draft) !== JSON.stringify(initial)
  const setNumber = (key: keyof CollectionPolicyInput, value: string) => {
    const parsed = Number(value)
    if (Number.isInteger(parsed)) setDraft((current) => ({ ...current, [key]: parsed }))
  }

  function setDialogOpen(next: boolean) {
    if (next) setDraft(initial)
    setOpen(next)
  }

  function submit() {
    onSave(draft)
    setOpen(false)
  }

  return (
    <section className="collection-policy-panel" aria-label={t('policy.panelAria')}>
      <div className="collection-policy-heading">
        <span className="policy-icon"><CalendarRange /></span>
        <div><h2>{t('policy.title')}</h2></div>
        <div className="policy-heading-actions"><Dialog open={open} onOpenChange={setDialogOpen}><DialogTrigger asChild><Button variant="outline" size="sm" disabled={disabled}><Pencil />{t('policy.edit')}</Button></DialogTrigger><DialogContent className="policy-dialog"><DialogHeader><DialogTitle>{t('policy.dialogTitle')}</DialogTitle><DialogDescription>{t('policy.dialogDescription')}</DialogDescription></DialogHeader><div className="policy-controls">
          <label><span>{t('policy.initialWindow')}</span><Select value={String(draft.initialWindowDays)} onValueChange={(value) => setNumber('initialWindowDays', value)} disabled={disabled}><SelectTrigger size="sm"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="7">{t('policy.recentDays', { days: 7 })}</SelectItem><SelectItem value="30">{t('policy.recentDays', { days: 30 })}</SelectItem><SelectItem value="90">{t('policy.recentDays', { days: 90 })}</SelectItem><SelectItem value="180">{t('policy.recentDays', { days: 180 })}</SelectItem></SelectContent></Select></label>
          <label><span>{t('policy.lookback')}</span><div className="number-control"><Input type="number" min={0} max={90} value={draft.lookbackDays} onChange={(event) => setNumber('lookbackDays', event.target.value)} disabled={disabled} /><small>{t('policy.unit.days')}</small></div></label>
          <label><span>{t('policy.stopAfterOldPages')}</span><div className="number-control"><Input type="number" min={1} max={10} value={draft.consecutiveOlderPages} onChange={(event) => setNumber('consecutiveOlderPages', event.target.value)} disabled={disabled} /><small>{t('policy.unit.pages')}</small></div></label>
          <label><span>{t('policy.maxPages')}</span><div className="number-control"><Input type="number" min={1} max={1000} value={draft.maxPages} onChange={(event) => setNumber('maxPages', event.target.value)} disabled={disabled} /><small>{t('policy.unit.pages')}</small></div></label>
          <label><span>{t('policy.maxItems')}</span><div className="number-control"><Input type="number" min={1} max={100000} value={draft.maxItems} onChange={(event) => setNumber('maxItems', event.target.value)} disabled={disabled} /><small>{t('policy.unit.items')}</small></div></label>
          <label><span>{t('policy.checkpointMode')}</span><Select value={draft.checkpointMode ?? 'accepted_only'} onValueChange={(value) => setDraft(current => ({ ...current, checkpointMode: value as 'accepted_only' | 'observed' }))} disabled={disabled}><SelectTrigger><SelectValue /></SelectTrigger><SelectContent><SelectItem value="accepted_only">{t('policy.acceptedMode')}</SelectItem><SelectItem value="observed">{t('policy.observedMode')}</SelectItem></SelectContent></Select></label>
        </div><DialogFooter><DialogClose asChild><Button variant="ghost">{t('common:action.cancel')}</Button></DialogClose><Button onClick={submit} disabled={disabled || !changed}>{pending ? <LoaderCircle className="animate-spin" /> : <Save />}{pending ? t('policy.saving') : t('policy.save')}</Button></DialogFooter></DialogContent></Dialog></div>
      </div>
      <div className="policy-summary-grid">
        <span><small>{t('policy.initialWindow')}</small><strong>{t('policy.recentDays', { days: initial.initialWindowDays })}</strong></span>
        <span><small>{t('policy.lookback')}</small><strong>{t('policy.daysValue', { days: initial.lookbackDays })}</strong></span>
        <span><small>{t('policy.stopCondition')}</small><strong>{t('policy.consecutiveOldPages', { total: initial.consecutiveOlderPages })}</strong></span>
        <span><small>{t('policy.runLimit')}</small><strong>{t('policy.runLimitValue', { pages: initial.maxPages, items: initial.maxItems })}</strong></span>
        <span><small>{t('policy.checkpointMode')}</small><strong>{t(initial.checkpointMode === 'observed' ? 'policy.observedMode' : 'policy.acceptedMode')}</strong></span>
      </div>
    </section>
  )
}
