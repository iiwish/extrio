import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { api, ApiRequestError } from '@/api/client'
import type { NetworkSettings, ProxyEndpoint, ProxyPool } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { QueryError } from '@/components/query-error'
import { usePools } from './use-pools'

const limits = { httpSlots: 32, browserSlots: 8, aiSlots: 16, defaultHostMaxConcurrency: 32, defaultHostMaxRps: 32 }
const states = ['healthy', 'degraded', 'tripped', 'disabled'] as const
type Action = { kind: 'pool', pool?: ProxyPool } | { kind: 'endpoint', pool: ProxyPool, node?: ProxyEndpoint }
  | { kind: 'remove', pool: ProxyPool, node?: ProxyEndpoint }

function Failure({ error }: { error: unknown }) {
  const { t } = useTranslation('settings')
  if (!error) return null
  return <p role="alert" className="text-destructive">{error instanceof ApiRequestError
    ? t('network.' + error.code, { defaultValue: error.message }) + ' · ' + error.code : t('network.failed')}</p>
}

export function RateInput({ name, value, required = false }: { name: string, value?: number, required?: boolean }) {
  const { t } = useTranslation('settings')
  return <Input type="number" name={name} defaultValue={value} required={required} min={0} max={32} step="any"
    onInput={event => event.currentTarget.setCustomValidity(event.currentTarget.valueAsNumber <= 0 ? t('network.range') : '')} />
}

function Limits({ settings, writable }: { settings: NetworkSettings, writable: boolean }) {
  const { t } = useTranslation('settings')
  const cache = useQueryClient()
  const [error, setError] = useState<unknown>()
  const [busy, setBusy] = useState(false)
  const [saved, setSaved] = useState(false)
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!writable || busy) return
    const data = new FormData(event.currentTarget)
    const input = { ...settings }
    for (const key of Object.keys(limits) as (keyof NetworkSettings)[]) input[key] = Number(data.get(key))
    setBusy(true)
    setError(null)
    try {
      cache.setQueryData(['network-settings'], await api.saveNetwork(input))
      setSaved(true)
    } catch (reason) { setError(reason) } finally { setBusy(false) }
  }
  return <form onSubmit={submit} onChange={() => setSaved(false)}>
    <fieldset disabled={!writable || busy} className="grid grid-cols-5 gap-2">
      {(Object.keys(limits) as (keyof NetworkSettings)[]).map(key => <label key={key} className="flex min-w-0 flex-col justify-between gap-2">
        {t('network.' + key)}
        {key === 'defaultHostMaxRps' ? <RateInput name={key} value={settings[key]} required /> :
          <Input name={key} required type="number" min={1} max={limits[key]} defaultValue={settings[key]} />}
      </label>)}
    </fieldset>
    <div className="mt-3 flex items-center justify-end gap-3">
      <Failure error={error} />
      {saved && <span role="status">{t('network.saved')}</span>}
      {writable && <Button size="sm" disabled={busy}>{t('network.save')}</Button>}
    </div>
  </form>
}

function Editor({ action, close }: { action: Action, close: () => void }) {
  const { t } = useTranslation('settings')
  const cache = useQueryClient()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>()
  const [auth, setAuth] = useState('keep')
  const { kind, pool } = action
  const node = kind === 'pool' ? undefined : action.node
  const title = kind === 'remove' ? 'remove' : kind === 'pool' ? pool ? 'editPool' : 'addPool' : node ? 'editNode' : 'addNode'
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const form = event.currentTarget
    const data = new FormData(form)
    // Never put credentials in React state or the mutation cache.
    form.querySelectorAll<HTMLInputElement>('input[type=password]').forEach(field => { field.value = '' })
    const field = (key: string) => String(data.get(key) ?? '')
    const enabled = data.has('enabled')
    setBusy(true)
    setError(null)
    try {
      if (kind === 'remove') {
        if (node) await api.deleteEndpoint(node.id)
        else await api.deletePool(pool.id)
      } else if (kind === 'pool') {
        await api.savePool({
          name: field('name').trim(), mode: field('mode') as ProxyPool['mode'], enabled,
          defaultRpsPerEgress: Number(field('rps')), maxConcurrencyPerEgress: Number(field('max')),
          stickyTtlSeconds: Number(field('ttl')),
        }, pool?.id)
      } else {
        const scheme = field('scheme') as ProxyEndpoint['scheme']
        const host = field('host').trim()
        const port = Number(field('port'))
        if (node?.hasAuth && auth === 'keep' && (node.scheme !== scheme || node.host !== host || node.port !== port)) {
          form.querySelector<HTMLSelectElement>('[name="auth"]')?.focus()
          setAuth('replace')
          return
        }
        await api.saveEndpoint(pool.id, {
          scheme, host, port, enabled, regionTag: field('region').trim() || null,
          ...(auth === 'clear' ? { auth: null } : auth === 'replace' ? { auth: { username: field('username'), password: field('password') } } : {}),
        }, node?.id)
      }
      await cache.invalidateQueries({ queryKey: ['proxy-pools'] })
      close()
    } catch (reason) { setError(reason) } finally { setBusy(false) }
  }
  return <Dialog open onOpenChange={open => { if (!open && !busy) close() }}>
    <DialogContent className="max-h-[90vh] overflow-y-auto text-sm" showCloseButton={!busy}>
      <DialogHeader><DialogTitle>{t('network.' + title)}</DialogTitle>
        <DialogDescription className="break-all">{kind === 'remove' ? t('network.confirm', { name: node ? node.host + ':' + node.port : pool.name }) :
          kind === 'pool' ? t('network.poolHint') : pool.name}</DialogDescription>
      </DialogHeader>
      <form onSubmit={submit} autoComplete="off">
        <fieldset disabled={busy} className="grid grid-cols-2 gap-3 [&_select]:w-full [&_select]:rounded-md [&_select]:border [&_select]:bg-card [&_select]:p-2">
          {kind === 'pool' && <>
            <label>{t('network.name')}<Input name="name" required pattern=".*\S.*" maxLength={120} defaultValue={pool?.name} /></label>
            <label>{t('network.mode')}<select name="mode" defaultValue={pool?.mode ?? 'static_pool'}>
              <option value="static_pool">{t('network.static_pool')}</option><option value="tunnel">{t('network.tunnel')}</option>
            </select></label>
            <label>{t('network.max')}<Input name="max" type="number" required min={1} max={32} defaultValue={pool?.maxConcurrencyPerEgress ?? 2} /></label>
            <label>{t('network.rps')}<RateInput name="rps" required value={pool?.defaultRpsPerEgress ?? 2} /></label>
            <label>{t('network.ttl')}<Input name="ttl" type="number" required min={0} max={86400} defaultValue={pool?.stickyTtlSeconds ?? 300} /></label>
          </>}
          {kind === 'endpoint' && <>
            <label>{t('network.scheme')}<select name="scheme" defaultValue={node?.scheme}>{['http','https','socks5'].map(s => <option key={s}>{s}</option>)}</select></label>
            <label>{t('network.host')}<Input name="host" pattern="[a-zA-Z0-9.:\-]+" required maxLength={253} defaultValue={node?.host} /></label>
            <label>{t('network.port')}<Input name="port" type="number" required min={1} max={65535} defaultValue={node?.port} /></label>
            <label>{t('network.region')}<Input name="region" maxLength={64} defaultValue={node?.regionTag ?? ''} /></label>
            {node?.hasAuth && <p className="col-span-2 text-muted-foreground">{t('network.PROXY_AUTH_REQUIRED')}</p>}
            <label className="col-span-2">{t('network.auth')}<select name="auth" value={auth} onChange={event => setAuth(event.target.value)}>
              <option value="keep">{t(node?.hasAuth ? 'network.keep' : 'network.none')}</option>
              <option value="replace">{t('network.replace')}</option>
              {node?.hasAuth && <option value="clear">{t('network.clear')}</option>}
            </select></label>
            {auth === 'replace' && ['username', 'password'].map(key => <label key={key}>{t('network.' + key)}
              <Input type="password" pattern={key === 'username' ? '[ -9;-~]+' : '[ -~]+'} autoComplete="new-password" name={key} maxLength={255} required /></label>)}
          </>}
          {kind !== 'remove' && <label className="flex items-center gap-2"><input name="enabled" type="checkbox" defaultChecked={kind === 'pool' ? pool?.enabled ?? true : node?.state !== 'disabled'} />{t('network.enabled')}</label>}
          <div className="col-span-2 flex items-center justify-end gap-3"><Failure error={error} />
            <Button variant={kind === 'remove' ? 'destructive' : 'default'}>{t(kind === 'remove' ? 'network.remove' : 'network.save')}</Button>
          </div>
        </fieldset>
      </form>
    </DialogContent>
  </Dialog>
}

export function NetworkPanel({ writable }: { writable: boolean }) {
  const { t, i18n } = useTranslation('settings')
  const pools = usePools()
  const settings = useQuery({ queryKey: ['network-settings'], queryFn: api.networkSettings })
  const [action, setAction] = useState<Action>()
  const [testing, setTesting] = useState('')
  const [result, setResult] = useState('')
  const [error, setError] = useState<unknown>()
  async function probe(node: ProxyEndpoint) {
    setTesting(node.id)
    setError(null)
    setResult('')
    try {
      const checked = await api.testEndpoint(node.id)
      setResult(checked.host + ':' + checked.port + ' · ' + (checked.lastErrorCode ?? t('network.' + checked.state)))
      await pools.refetch()
    } catch (reason) { setError(reason) } finally { setTesting('') }
  }
  return <div className="grid min-w-0 gap-3 text-sm">
    <section className="rounded-lg border bg-card p-3">
      <h2 className="mb-2 font-semibold">{t('network.limits')}</h2>
      <QueryError error={settings.error} onRetry={() => void settings.refetch()} />
      {settings.data && <Limits settings={settings.data} writable={writable} />}
    </section>
    <section className="grid min-w-0 gap-2 rounded-lg border bg-card p-3">
      <header className="flex items-center justify-between"><h2 className="font-semibold">{t('network.pools')}</h2>
        {writable && <Button size="sm" onClick={() => setAction({ kind: 'pool' })}>{t('network.addPool')}</Button>}</header>
      <QueryError error={pools.error} onRetry={() => void pools.refetch()} />
      {pools.data?.length === 0 && <p>{t('network.empty')}</p>}
      {writable && !!pools.data?.length && <p className="text-muted-foreground">{t('network.testHint')}</p>}
      <Failure error={error} />
      {result && <p role="status" className="break-all">{result}</p>}
      {pools.data?.map(pool => <article key={pool.id} className="min-w-0 border-t">
        <header className="flex flex-wrap items-center gap-2 py-2">
          <strong className="break-all">{pool.name}</strong>{t('network.' + pool.mode)} · {t(pool.enabled ? 'network.enabled' : 'network.disabled')}
          {writable && <div className="ml-auto">
            <Button variant="ghost" size="sm" onClick={() => setAction({ kind: 'pool', pool })}>{t('network.editPool')}</Button>
            <Button variant="ghost" size="sm" onClick={() => setAction({ kind: 'remove', pool })}>{t('network.remove')}</Button>
            <Button variant="outline" size="sm" onClick={() => setAction({ kind: 'endpoint', pool })}>{t('network.addNode')}</Button>
          </div>}
          <p className="w-full text-muted-foreground">{states.map(state => t('network.' + state) + ' ' + pool.endpoints.filter(n => n.state === state).length).join(' · ')}</p>
        </header>
        {pool.endpoints.map(node => <div key={node.id} className="flex flex-wrap items-center gap-3 border-t p-3">
          <code className="break-all">{node.scheme}://{node.host}:{node.port}</code>
          <span className="break-all">{node.regionTag}</span>
          {node.hasAuth && <span className="rounded bg-muted px-2 text-xs">{t('network.hasAuth')}</span>}
          <span>{t('network.' + node.state)}</span>
          {node.cooldownUntil && <span>{t('network.until')} {new Date(node.cooldownUntil).toLocaleString(i18n.language)}</span>}
          <code className="break-all">{node.lastErrorCode}</code>
          {writable && <div className="ml-auto">
            <Button size="sm" variant="ghost" disabled={!!testing || !pool.enabled || node.state === 'disabled'} onClick={() => void probe(node)}>{t(testing === node.id ? 'network.testing' : 'network.test')}</Button>
            <Button size="sm" variant="ghost" onClick={() => setAction({ kind: 'endpoint', pool, node })}>{t('network.editNode')}</Button>
            <Button size="sm" variant="ghost" onClick={() => setAction({ kind: 'remove', pool, node })}>{t('network.remove')}</Button>
          </div>}
        </div>)}
      </article>)}
    </section>
    {action && <Editor action={action} close={() => setAction(undefined)} />}
  </div>
}
