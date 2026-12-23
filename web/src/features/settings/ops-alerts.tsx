import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '@/api/client'
import type { OpsAlertChannel, OpsAlertPatch, OpsAlertTestResult } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { useAuth } from '@/features/auth/auth-gate'

const events: OpsAlertChannel['events'] = ['auth_expired', 'consecutive_failures', 'proxy_pool_tripped', 'schedule_overdue']
type Action = { kind: 'create', channel?: undefined } | { kind: 'edit' | 'delete', channel: OpsAlertChannel }

function ChannelDialog({ action, close, saved }: { action: Action, close: () => void, saved: () => void }) {
  const { t } = useTranslation('settings')
  const { kind, channel } = action
  const [clear, setClear] = useState(false)
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  const [selected, setSelected] = useState(channel?.events ?? events)

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const data = new FormData(form)
    form.querySelectorAll<HTMLInputElement>('input[type=password]').forEach(field => { field.value = '' })
    setBusy(true)
    setFailed(false)
    try {
      if (kind === 'delete') await api.deleteOpsAlert(channel.id)
      else {
        const name = String(data.get('name')).trim()
        const url = String(data.get('url')).trim()
        const secret = String(data.get('secret') ?? '')
        const cooldownMinutes = Number(data.get('cooldown'))
        const enabled = data.has('enabled')
        if (!channel) {
          await api.createOpsAlert({ name, url, enabled, cooldownMinutes, events: selected, secret: secret || undefined })
        } else {
          const patch: OpsAlertPatch = {}
          if (name !== channel.name) patch.name = name
          if (url) patch.url = url
          if (clear || secret) patch.secret = clear ? null : secret
          if (enabled !== channel.enabled) patch.enabled = enabled
          if (cooldownMinutes !== channel.cooldownMinutes) patch.cooldownMinutes = cooldownMinutes
          if (events.some(key => selected.includes(key) !== channel.events.includes(key))) patch.events = selected
          if (Object.keys(patch).length) await api.updateOpsAlert(channel.id, patch)
        }
      }
      saved()
    } catch {
      setFailed(true)
      setBusy(false)
    }
  }

  return <Dialog open onOpenChange={open => { if (!open && !busy) close() }}>
    <DialogContent className="max-h-[90vh] overflow-auto" showCloseButton={!busy}>
      <DialogHeader>
        <DialogTitle className="break-all">{t('alerts.' + kind)} {channel?.name}</DialogTitle>
        <DialogDescription className="[overflow-wrap:anywhere]">{kind === 'delete' ? t('alerts.confirm', { name: channel.name }) : t('alerts.hint')}</DialogDescription>
      </DialogHeader>
      <form autoComplete="off" onSubmit={submit}>
        <fieldset disabled={busy} className="grid gap-3 text-sm">
          {kind !== 'delete' && <>
            <label>{t('alerts.name')}<Input name="name" required maxLength={100} defaultValue={channel?.name} /></label>
            <label>{t('alerts.url')}<Input type="password" autoComplete="new-password" name="url" required={!channel} maxLength={2048} placeholder={channel?.urlOrigin} /></label>
            <label>{t('alerts.secret')}<Input type="password" autoComplete="new-password" name="secret" maxLength={8192} disabled={clear} /></label>
            {channel?.hasSecret && <label><input type="checkbox" checked={clear} onChange={e => setClear(e.target.checked)} /> {t('alerts.clear')}</label>}
            <fieldset className="grid grid-cols-2 gap-2"><legend className="mb-1 font-medium">{t('alerts.events')}</legend>
              {events.map(key => <label key={key}><input type="checkbox" checked={selected.includes(key)}
                onChange={e => setSelected(e.target.checked ? [...selected, key] : selected.filter(item => item !== key))} /> {t('alerts.' + key)}</label>)}
            </fieldset>
            <div className="flex items-end gap-4">
              <label>{t('alerts.cooldown')}<Input name="cooldown" type="number" min={1} max={10080} required defaultValue={channel?.cooldownMinutes ?? 30} /></label>
              <label className="pb-2"><input name="enabled" type="checkbox" defaultChecked={channel?.enabled ?? true} /> {t('alerts.enabled')}</label>
            </div>
          </>}
          {failed && <p role="alert" className="text-destructive">{t('alerts.failed')}</p>}
          <DialogFooter>
            <Button type="button" variant="ghost" onClick={close}>{t('common:action.cancel')}</Button>
            <Button type="submit" disabled={!selected.length} variant={kind === 'delete' ? 'destructive' : 'default'}>{t(kind === 'delete' ? 'alerts.delete' : 'alerts.save')}</Button>
          </DialogFooter>
        </fieldset>
      </form>
    </DialogContent>
  </Dialog>
}

function ChannelActions({ channel, edit }: { channel: OpsAlertChannel, edit: (action: Action) => void }) {
  const { t } = useTranslation('settings')
  const cache = useQueryClient()
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<OpsAlertTestResult>()
  async function test() {
    setBusy(true)
    setResult(undefined)
    try {
      setResult(await api.testOpsAlert(channel.id))
      void cache.invalidateQueries({ queryKey: ['ops-alerts'] })
    } catch {
      setResult({ ok: false, statusCode: null, error: null })
    } finally {
      setBusy(false)
    }
  }
  return <div className="text-right">
    <fieldset disabled={busy} className="flex justify-end gap-1">
      <Button size="sm" variant="outline" onClick={test}>{t(busy ? 'alerts.testing' : 'alerts.test')}</Button>
      <Button size="sm" variant="outline" onClick={() => edit({ kind: 'edit', channel })}>{t('alerts.edit')}</Button>
      <Button size="sm" variant="ghost" className="text-destructive" onClick={() => edit({ kind: 'delete', channel })}>{t('alerts.delete')}</Button>
    </fieldset>
    {result && <p role="status" className={result.ok ? 'text-primary' : 'text-destructive'}>
      {t(result.ok ? 'alerts.sent' : 'alerts.notSent')} {result.statusCode} {result.error}
    </p>}
  </div>
}

export function OpsAlerts({ writable }: { writable: boolean }) {
  const { user } = useAuth()
  const { t, i18n } = useTranslation('settings')
  const cache = useQueryClient()
  const query = useQuery({ queryKey: ['ops-alerts', user.id], queryFn: api.opsAlerts, retry: false })
  const [action, setAction] = useState<Action>()
  const close = () => setAction(undefined)
  return <section className="rounded-lg border bg-card p-3 text-sm">
    <header className="flex items-center justify-between">
      <h2 className="font-semibold">{t('alerts.title')}</h2>
      {writable && <Button onClick={() => setAction({ kind: 'create' })}>{t('alerts.create')}</Button>}
    </header>
    {query.isLoading && <p role="status">{t('common:state.loading')}</p>}
    {query.isError && <Button variant="outline" onClick={() => void query.refetch()}>{t('common:action.retry')}</Button>}
    {query.data?.length === 0 && <p className="py-6 text-muted-foreground">{t('alerts.empty')}</p>}
    {query.data?.map(channel => <article key={channel.id} className="ops-alert-row mt-3 border-t pt-3 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <strong className="break-all text-sm">{channel.name}</strong>
        <span className={channel.enabled ? 'text-primary' : 'text-muted-foreground'}>{t(channel.enabled ? 'alerts.enabled' : 'alerts.disabled')}</span>
        <span className="rounded border px-1">{t(channel.hasSecret ? 'alerts.signed' : 'alerts.unsigned')}</span>
        <span className="break-all text-muted-foreground">{channel.urlOrigin}</span>
      </div>
      {writable && <ChannelActions key={channel.updatedAt} channel={channel} edit={setAction} />}
      <div className="ops-alert-meta flex flex-wrap items-center gap-2 text-muted-foreground">
        {channel.events.map(key => <span key={key} title={key} className="rounded bg-muted px-1.5 py-0.5 text-foreground">{t('alerts.' + key)}</span>)}
        <span>{t('alerts.minutes', { count: channel.cooldownMinutes })}</span>
        <span>{t('alerts.last')} · {channel.lastSentAt ? new Date(channel.lastSentAt).toLocaleString(i18n.language) : '—'}</span>
        <span className={channel.lastError ? 'break-all text-destructive' : ''}>{t('alerts.error')} · {channel.lastError ?? '—'}</span>
      </div>
    </article>)}
    {writable && action && <ChannelDialog action={action} close={close} saved={() => {
      close()
      void cache.invalidateQueries({ queryKey: ['ops-alerts'] })
    }} />}
  </section>
}
