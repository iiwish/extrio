import { boundProfile, SourceNetwork, validRates } from './source-network'
import type { TFunction } from 'i18next'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { CalendarRange, CalendarClock, Copy, ExternalLink, Globe2, Layers3, LockKeyhole, LoaderCircle, Pencil, RefreshCw, Save, WandSparkles } from 'lucide-react'
import { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useSearchParams } from 'react-router-dom'
import { ApiRequestError, api } from '@/api/client'
import { useAuth } from '@/features/auth/auth-gate'
import { canReadProfiles, useProfiles } from '@/features/settings/access-profiles'
import { candidateInput } from './collector-rule-workspace'
import type { CandidateRuleEditInput, CollectionPolicy, CollectionPolicyInput, CollectorDetail, CollectorSchedule, CollectorScheduleInput, ExplorationInput, UpdateCollectorInput } from '@/api/types'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Textarea } from '@/components/ui/textarea'
import { collectorDisplayName } from './collector-presentation'
import { useWorkspaceLink } from '@/lib/workspace-navigation'
import { ManagementError } from './collector-management'

type Translator = TFunction<'collectorDetail', undefined>

export function CollectorConfiguration({
  collector,
  disabled,
  definitionPending,
  onBind,
  binding,
  onSaveDefinition,
  onRegenerate,
}: {
  collector: CollectorDetail
  disabled: boolean
  definitionPending: boolean
  binding: boolean
  onBind: (input: CandidateRuleEditInput) => void
  onSaveDefinition: (input: UpdateCollectorInput, key: string) => Promise<CollectorDetail>
  onRegenerate: (input?: ExplorationInput) => Promise<void>
}) {
  const workspaceLink = useWorkspaceLink()
  const { t } = useTranslation('collectorDetail')
  const { user, authEnabled } = useAuth()
  const profiles = useProfiles()
  const ref = collector.accessProfileRef
  const [selection, setSelection] = useState('')
  const selected = profiles.data?.find(item => item.id === selection && item.secretState === 'configured')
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
    <section className="collector-configuration-grid" aria-label={t('config.entryAria')}>
      <article className="configuration-card definition-card">
        <div className="configuration-heading">
          <span className="configuration-icon teal"><Globe2 /></span>
          <div><h2>{t('config.entryTitle')}</h2></div>
          <DefinitionDialog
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
          <div><dt>{t('config.definition.requirement')}</dt><dd><Link className="configuration-collection-link" to={workspaceLink(`/collections/${encodeURIComponent(collector.collectionId)}`)}><Layers3 />{collector.collectionName}</Link></dd></div>
          {canReadProfiles(authEnabled, user.role) && <div>
            <dt>{t('settings:tabs.access')}</dt>
            <dd>{ref ? <span className="break-all">{profiles.data?.find(item => item.id === ref.profileId)?.name ?? ref.profileId} · v{ref.version}</span> : t('settings:access.none')}
              {profiles.isError && <Button variant="ghost" onClick={() => void profiles.refetch()}>{t('common:action.retry')}</Button>}
              {['administrator', 'engineer'].includes(user.role) && <div className="mt-2 grid gap-2">
                <small>{t('settings:access.candidate')}</small>
                {collector.candidate && <>
                  <select className="min-w-0 rounded border bg-card p-1" aria-label={t('settings:access.choose')} value={selection} disabled={disabled || binding} onChange={e => setSelection(e.target.value)}>
                    <option value="">{t('settings:access.choose')}</option>
                    {profiles.data?.filter(item => item.secretState === 'configured').map(item => <option key={item.id} value={item.id}>{item.name} · v{item.version}</option>)}
                  </select>
                  {collector.egressPolicy?.mode === 'pool' && <p>{t('settings:network.beforeBind')}</p>}
                  <Button size="sm" variant="outline" disabled={disabled || binding || collector.egressPolicy?.mode === 'pool' || !selected || (ref?.profileId === selected.id && ref.version === selected.version)}
                    onClick={() => selected && collector.candidate && onBind({ ...candidateInput(collector.candidate, t), accessProfileRef: { profileId: selected.id, version: selected.version, shapeDigest: selected.shapeDigest } })}>
                    {t('settings:access.bind')}
                  </Button>
                </>}
              </div>}
            </dd>
          </div>}
        </dl>
        {['administrator', 'engineer'].includes(user.role) && <p className="my-2 text-sm">{t('settings:network.source')} · {t('settings:network.' + (collector.egressPolicy?.mode ?? 'direct'))} · {t('settings:network.summary', {
          concurrency: collector.rateLimitOverride?.maxConcurrency ?? t('settings:network.inherit'),
          rps: collector.rateLimitOverride?.requestsPerSecond ?? t('settings:network.inherit'),
        })}</p>}
        <details className="source-contract-details"><summary><LockKeyhole size={14} />{t('config.definition.dataContract')}</summary><code>{collector.collectionVersion}</code></details>
      </article>
    </section>
  )
}

function DefinitionDialog({ collector, disabled, pending: saving, onSave, onRegenerate }: {
  collector: CollectorDetail
  disabled: boolean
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
    if (nextOpen) { setDraft(initialDraft); setError(null) }
    const next = new URLSearchParams(params)
    if (nextOpen) next.set('edit', 'definition')
    else next.delete('edit')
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
      const next = new URLSearchParams(params); next.delete('edit'); setParams(next, { replace: true })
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
        {network && open && <SourceNetwork key={draft.managementRevision} collector={collector} draft={draft} disabled={pending} change={patch => setDraft(current => ({ ...current, ...patch }))} />}
      </div>
      {ruleInputChanged && <Alert><RefreshCw /><AlertTitle>{t('config.definition.newRuleTitle')}</AlertTitle><AlertDescription>{t('config.definition.newRuleDescription')}</AlertDescription></Alert>}
      <ManagementError error={error} />
      {error instanceof ApiRequestError && error.code === 'COLLECTOR_CONFLICT' && <Button variant="outline" disabled={pending || reload.isPending} onClick={() => reload.mutate()}><RefreshCw />{t('collectors:management.reload')}</Button>}
      <ManagementError error={reload.error} />
      <DialogFooter><Button variant="ghost" onClick={() => handleOpenChange(false)} disabled={pending}>{t('common:action.cancel')}</Button><Button variant="outline" onClick={() => void submit(false)} disabled={!changed || !valid || pending}>{action === 'save' ? <LoaderCircle className="animate-spin" /> : <Save />}{ruleInputChanged ? t('config.definition.saveOnly') : t('config.definition.save')}</Button>{ruleInputChanged && <Button onClick={() => void submit(true)} disabled={!changed || !valid || pending}>{action === 'regenerate' ? <LoaderCircle className="animate-spin" /> : <WandSparkles />}{action === 'regenerate' ? t('config.action.generating') : t('config.definition.saveAndRegenerate')}</Button>}</DialogFooter>
    </DialogContent>
  </Dialog>
}

type SchedulePreset = 'every_6h' | 'daily' | 'weekdays' | 'weekly' | 'custom'

type ScheduleDraft = {
  enabled: boolean
  preset: SchedulePreset
  time: string
  weekday: string
  customCron: string
}

function scheduleDraft(schedule: CollectorSchedule): ScheduleDraft {
  const parts = schedule.cronExpression.trim().split(/\s+/)
  const time = parts.length === 5 && /^\d+$/.test(parts[0]) && /^\d+$/.test(parts[1])
    ? `${parts[1].padStart(2, '0')}:${parts[0].padStart(2, '0')}`
    : '08:00'
  const preset: SchedulePreset = schedule.cronExpression === '0 */6 * * *'
    ? 'every_6h'
    : parts[4] === '1-5'
      ? 'weekdays'
      : /^\d$/.test(parts[4] ?? '')
        ? 'weekly'
        : parts[2] === '*' && parts[3] === '*' && parts[4] === '*'
          ? 'daily'
          : 'custom'
  return { enabled: schedule.enabled, preset, time, weekday: /^\d$/.test(parts[4] ?? '') ? parts[4] : '1', customCron: schedule.cronExpression }
}

function cronForDraft(draft: ScheduleDraft) {
  if (draft.preset === 'every_6h') return '0 */6 * * *'
  if (draft.preset === 'custom') return draft.customCron.trim()
  const [hour = '8', minute = '0'] = draft.time.split(':')
  const day = draft.preset === 'weekdays' ? '1-5' : draft.preset === 'weekly' ? draft.weekday : '*'
  return `${Number(minute)} ${Number(hour)} * * ${day}`
}

export function scheduleLabel(cron: string, t: Translator) {
  const parts = cron.trim().split(/\s+/)
  if (cron === '0 */6 * * *') return t('schedule.every6h')
  if (parts.length === 5 && /^\d+$/.test(parts[0]) && /^\d+$/.test(parts[1])) {
    const time = `${parts[1].padStart(2, '0')}:${parts[0].padStart(2, '0')}`
    if (parts[4] === '*') return t('schedule.dailyAt', { time })
    if (parts[4] === '1-5') return t('schedule.weekdaysAt', { time })
    const weekday = [0, 1, 2, 3, 4, 5, 6].map((day) => t(`schedule.weekday.${day}`))[Number(parts[4])]
    if (weekday) return t('schedule.weekdayAt', { weekday, time })
  }
  return t('schedule.customCron', { cron })
}

function scheduleTime(value: string | null, t: Translator) {
  if (!value) return t('schedule.pendingCalculation')
  return new Intl.DateTimeFormat('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Shanghai' }).format(new Date(value))
}

export function SchedulePanel({ schedule, disabled, pending, onSave }: {
  schedule: CollectorSchedule
  disabled: boolean
  pending: boolean
  onSave: (input: CollectorScheduleInput) => void
}) {
  const { t } = useTranslation('collectorDetail')
  const initial = scheduleDraft(schedule)
  const [draft, setDraft] = useState<ScheduleDraft>(initial)
  const [open, setOpen] = useState(false)
  const cronExpression = cronForDraft(draft)
  const input: CollectorScheduleInput = { enabled: draft.enabled, cronExpression, timezone: 'Asia/Shanghai', overlapPolicy: 'forbid' }
  const current: CollectorScheduleInput = { enabled: schedule.enabled, cronExpression: schedule.cronExpression, timezone: schedule.timezone, overlapPolicy: schedule.overlapPolicy }
  const changed = JSON.stringify(input) !== JSON.stringify(current)
  const valid = cronExpression.trim().split(/\s+/).length === 5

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
      <div><h2>{t('schedule.title')}</h2><p>{t('schedule.description')}</p></div>
      <Dialog open={open} onOpenChange={setDialogOpen}><DialogTrigger asChild><Button variant="outline" size="sm" disabled={disabled}><Pencil />{t('schedule.configure')}</Button></DialogTrigger><DialogContent className="schedule-dialog"><DialogHeader><DialogTitle>{t('schedule.dialogTitle')}</DialogTitle><DialogDescription>{t('schedule.dialogDescription')}</DialogDescription></DialogHeader>
        <div className="schedule-controls">
          <label className="schedule-enabled"><Checkbox checked={draft.enabled} onCheckedChange={(checked) => setDraft((currentDraft) => ({ ...currentDraft, enabled: checked === true }))} /><span><strong>{t('schedule.enableAuto')}</strong><small>{t('schedule.enableAutoHint')}</small></span></label>
          <label><span>{t('schedule.frequency')}</span><Select value={draft.preset} onValueChange={(value) => setDraft((currentDraft) => ({ ...currentDraft, preset: value as SchedulePreset }))} disabled={!draft.enabled}><SelectTrigger><SelectValue /></SelectTrigger><SelectContent><SelectItem value="every_6h">{t('schedule.every6h')}</SelectItem><SelectItem value="daily">{t('schedule.daily')}</SelectItem><SelectItem value="weekdays">{t('schedule.weekdays')}</SelectItem><SelectItem value="weekly">{t('schedule.weekly')}</SelectItem><SelectItem value="custom">{t('schedule.custom')}</SelectItem></SelectContent></Select></label>
          {draft.preset !== 'every_6h' && draft.preset !== 'custom' && <label><span>{t('schedule.time')}</span><Input type="time" value={draft.time} onChange={(event) => setDraft((currentDraft) => ({ ...currentDraft, time: event.target.value }))} disabled={!draft.enabled} /></label>}
          {draft.preset === 'weekly' && <label><span>{t('schedule.weekdayLabel')}</span><Select value={draft.weekday} onValueChange={(value) => setDraft((currentDraft) => ({ ...currentDraft, weekday: value }))} disabled={!draft.enabled}><SelectTrigger><SelectValue /></SelectTrigger><SelectContent><SelectItem value="1">{t('schedule.weekday.1')}</SelectItem><SelectItem value="2">{t('schedule.weekday.2')}</SelectItem><SelectItem value="3">{t('schedule.weekday.3')}</SelectItem><SelectItem value="4">{t('schedule.weekday.4')}</SelectItem><SelectItem value="5">{t('schedule.weekday.5')}</SelectItem><SelectItem value="6">{t('schedule.weekday.6')}</SelectItem><SelectItem value="0">{t('schedule.weekday.0')}</SelectItem></SelectContent></Select></label>}
          {draft.preset === 'custom' && <label className="schedule-custom-cron"><span>{t('schedule.cronExpression')}</span><Input className="selector-input" value={draft.customCron} onChange={(event) => setDraft((currentDraft) => ({ ...currentDraft, customCron: event.target.value }))} placeholder="0 8 * * *" disabled={!draft.enabled} /><small>{t('schedule.cronFormatHint')}</small></label>}
          <div className="schedule-guardrails"><span><small>{t('schedule.timezone')}</small><strong>{t('schedule.timezoneValue')}</strong></span><span><small>{t('schedule.conflict')}</small><strong>{t('schedule.skipConflict')}</strong></span><span><small>{t('schedule.actualCron')}</small><code>{cronExpression}</code></span></div>
        </div>
        <DialogFooter><DialogClose asChild><Button variant="ghost">{t('common:action.cancel')}</Button></DialogClose><Button onClick={submit} disabled={disabled || !changed || !valid}>{pending ? <LoaderCircle className="animate-spin" /> : <Save />}{pending ? t('schedule.saving') : t('schedule.save')}</Button></DialogFooter>
      </DialogContent></Dialog>
    </div>
    <div className="policy-summary-grid schedule-summary-grid">
      <span><small>{t('schedule.statusLabel')}</small><strong>{schedule.enabled ? t('schedule.autoEnabled') : t('schedule.manualOnly')}</strong></span>
      <span><small>{t('schedule.frequencyLabel')}</small><strong>{schedule.enabled ? scheduleLabel(schedule.cronExpression, t) : t('schedule.notSet')}</strong></span>
      <span><small>{t('schedule.nextRun')}</small><strong>{schedule.enabled ? scheduleTime(schedule.nextRunAt, t) : '—'}</strong></span>
      <span><small>{t('schedule.conflict')}</small><strong>{t('schedule.skipWhenRunning')}</strong></span>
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
        <div><h2>{t('policy.title')}</h2><p>{t('policy.description')}</p></div>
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
