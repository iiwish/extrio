import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '@/api/client'
import type { AccessProfile, AccessProfileInput, AccessProfileVerification } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { cookieKeys } from './cookie-session'
import { useAuth } from '@/features/auth/auth-gate'

export function canReadProfiles(enabled: boolean, role: string, isSandbox = false) {
  return isSandbox || (enabled && ['administrator', 'engineer', 'reviewer'].includes(role))
}

export function useProfiles() {
  const { user, authEnabled, isSandbox } = useAuth()
  return useQuery({
    queryKey: ['access-profiles', user.id, isSandbox], queryFn: api.accessProfiles,
    enabled: canReadProfiles(authEnabled, user.role, isSandbox), retry: false,
  })
}

type Action = { kind: 'create', profile?: undefined } | { kind: 'edit' | 'rotate' | 'disable' | 'verify', profile: AccessProfile }
const probeSummaries = new Map([
  ['验证请求成功', 'access.probeOk'],
  ['验证地址返回非成功状态', 'access.probeStatus'],
  ['来源拒绝访问或要求重新登录', 'access.probeDenied'],
  ['验证地址不可达或未通过网络安全检查', 'access.probeUnreachable'],
])
const types = ['bearer', 'basic', 'api_key_header', 'cookie_session'] as const

export function AccessProfileDialog({ action, close, sourceUrl, onCreated }: {
  action: Action
  close: () => void
  sourceUrl?: string
  onCreated?: (profile: AccessProfile) => void
}) {
  const { t } = useTranslation('settings')
  const cache = useQueryClient()
  const { kind, profile } = action
  const [type, setType] = useState<AccessProfile['authType']>(profile?.authType ?? 'bearer')
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  const [result, setResult] = useState<AccessProfileVerification>()
  const summaryKey = result && probeSummaries.get(result.summary)
  const [keys, setKeys] = useState<string[] | null>([])
  const expected = kind === 'rotate' && type === 'cookie_session' ? profile.injectionSpec : undefined
  const isCookie = type === 'cookie_session'
  const origin = kind === 'create' && sourceUrl ? new URL(sourceUrl).origin : undefined

  // Keep credential fields uncontrolled and out of the mutation cache, including on errors.
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const data = new FormData(form)
    form.querySelectorAll<HTMLInputElement>('input[type=password]').forEach(field => { field.value = '' })
    const value = (key: string) => String(data.get(key) ?? '')
    const list = (key: string) => value(key).trim().split(/[\s,]+/).filter(Boolean)
    const names = isCookie && kind !== 'disable' && kind !== 'verify' ? cookieKeys(value('secret'), expected) : []
    setKeys(names ? [] : null)
    if (!names) return
    setBusy(true)
    setFailed(false)
    try {
      if (kind === 'verify') {
        setResult(undefined)
        setResult(await api.verifyAccessProfile(profile.id, value('targetUrl').trim()))
        setBusy(false)
        return
      }
      if (kind === 'disable') await api.disableProfile(profile.id)
      else {
        const secret = type === 'basic' ? { username: value('username'), password: value('secret') } : value('secret')
        if (kind === 'rotate') {
          // The legacy single-name importer only strips the canonical prefix.
          const replacement = expected && 'name' in expected ? value('secret').replace(/^Cookie:/i, 'Cookie:') : secret
          await api.rotateProfile(profile.id, replacement)
        } else {
          const input: AccessProfileInput = {
            name: value('name').trim(), authType: type, allowedOrigins: list('origins'), allowedPathPrefixes: list('paths'),
            injectionSpec: isCookie
              ? { location: 'cookie', cookieNames: names }
              : { location: 'header', name: type === 'api_key_header' ? value('key').trim() : 'Authorization' },
            authProbe: { loginPaths: list('login'), ssoOrigins: list('sso') },
            modelExposure: data.has('exposure') ? 'redacted_samples' : 'deny', secret,
          }
          const saved = await api.saveProfile(input, profile?.id)
          if (kind === 'create') onCreated?.(saved)
        }
      }
      void cache.invalidateQueries({ queryKey: ['access-profiles'] })
      close()
    } catch {
      setFailed(true)
      setBusy(false)
    }
  }

  return <Dialog open onOpenChange={open => { if (!open && !busy) close() }}>
    <DialogContent className="max-h-[90vh] overflow-auto" showCloseButton={!busy}>
      <DialogHeader><DialogTitle>{t('access.' + kind)} {profile?.name}</DialogTitle>
        <DialogDescription>{t('access.' + kind + 'Hint')}</DialogDescription>
      </DialogHeader>
      <form autoComplete="off" onSubmit={submit}>
        <fieldset className="grid min-w-0 gap-3 text-sm" disabled={busy}>
          {(kind === 'create' || kind === 'edit') && <>
            <label>{t('access.name')}<Input name="name" required maxLength={100} defaultValue={profile?.name} /></label>
            <label>{t('access.type')}<select className="block w-full rounded-md border bg-card p-2" value={type} onChange={e => { setType(e.target.value as AccessProfile['authType']); setKeys([]) }}>
              {types.map(item => <option key={item} value={item}>{t('access.' + item)}</option>)}
            </select></label>
            {type === 'api_key_header' && <label key={type}>{t('access.key')}<Input required name="key" defaultValue={type === profile?.authType && 'name' in profile.injectionSpec ? profile.injectionSpec.name : ''} /></label>}
            <label>{t('access.origins')}<Input name="origins" required defaultValue={profile?.allowedOrigins.join(', ') ?? origin} /></label>
            <label>{t('access.paths')}<Input name="paths" required defaultValue={profile?.allowedPathPrefixes.join(', ') ?? (origin ? '/' : '')} /></label>
            <details><summary>{t('access.probe')}</summary>
              <label>{t('access.login')}<Input name="login" defaultValue={profile?.authProbe?.loginPaths?.join(', ')} /></label>
              <label>{t('access.sso')}<Input name="sso" defaultValue={profile?.authProbe?.ssoOrigins?.join(', ')} /></label>
            </details>
            <label><input type="checkbox" name="exposure" defaultChecked={profile ? profile.modelExposure === 'redacted_samples' : !!sourceUrl} /> {t('access.exposure')}</label>
          </>}
          {kind === 'verify' && <>
            <p className="break-all text-xs text-muted-foreground">{profile.allowedOrigins.join(', ')} · {profile.allowedPathPrefixes.join(', ')}</p>
            <label>{t('access.target')}<Input name="targetUrl" defaultValue={sourceUrl} type="url" pattern="https://.+" required maxLength={2048} onChange={() => setResult(undefined)} /></label>
            {result && <div role="status" className="grid gap-1 break-all rounded-md bg-muted p-3">
              <strong>{t(result.ok ? 'access.success' : 'access.failure')} · HTTP {result.statusCode ?? '—'} · {result.latencyMs} ms</strong>
              <span className={result.authSuspectedExpired ? 'text-destructive' : ''}>{t(result.authSuspectedExpired ? 'access.suspect' : 'access.unsuspected')}</span>
              <span>{t('access.redirect')} · {result.redirectLocation ?? '—'}</span>
              <p>{summaryKey ? t(summaryKey) : result.summary}</p>
            </div>}
          </>}
          {kind !== 'verify' && kind !== 'disable' && <div key={type}>
            {type === 'basic' && <label>{t('access.username')}<Input type="password" name="username" autoComplete="new-password" required /></label>}
            <label>{t(isCookie ? 'access.cookie' : 'access.secret')}
              <Input type="password" autoComplete="new-password" name="secret" required
                onChange={isCookie ? e => setKeys(e.target.value ? cookieKeys(e.target.value, expected) : []) : undefined}
                onPaste={isCookie ? e => {
                  // Password inputs strip line breaks before onChange.
                  const raw = e.clipboardData.getData('text')
                  if (!/[\r\n]/.test(raw)) return
                  e.preventDefault()
                  const parsed = cookieKeys(raw, expected)
                  e.currentTarget.value = parsed ? raw.replaceAll('\n', '; ') : ''
                  setKeys(parsed)
                } : undefined} />
            </label>
            {isCookie && <div className="mt-1 break-all text-xs text-muted-foreground" aria-live="polite">
              {t('access.cookieHint')}
              {expected && <p>{t('access.requiredKeys')} {('name' in expected ? [expected.name] : expected.cookieNames).join(', ')}</p>}
              {keys === null ? <p role="alert" className="text-destructive">{t('access.invalidCookie')}</p>
                : keys.length > 0 && <p>{t('access.preview')} {keys.join(', ')}</p>}
            </div>}
          </div>}
          {failed && <p role="alert" className="text-destructive">{t(kind === 'verify' ? 'access.verifyFailed' : 'access.failed')}</p>}
          <DialogFooter><Button type="button" variant="ghost" onClick={close}>{t(result ? 'access.close' : 'common:action.cancel')}</Button>
            <Button variant={kind === 'disable' ? 'destructive' : 'default'} type="submit" disabled={isCookie && keys === null}>{t(onCreated ? 'access.createBind' : 'access.' + kind)}</Button>
          </DialogFooter>
        </fieldset>
      </form>
    </DialogContent>
  </Dialog>
}

export function AccessProfiles() {
  const { t } = useTranslation('settings')
  const { user, authEnabled, isSandbox } = useAuth()
  const query = useProfiles()
  const [action, setAction] = useState<Action>()
  if (!canReadProfiles(authEnabled, user.role, isSandbox)) return null
  const manage = !isSandbox && user.role === 'administrator'
  return <section className="rounded-lg border bg-card p-3 text-sm">
    <header className="flex items-center justify-between"><h2 className="font-semibold">{t('tabs.access')}</h2>
      {manage && <Button onClick={() => setAction({ kind: 'create' })}>{t('access.create')}</Button>}
    </header>
    {query.isLoading && <p role="status">{t('common:state.loading')}</p>}
    {query.isError && <Button variant="outline" onClick={() => void query.refetch()}>{t('common:action.retry')}</Button>}
    {query.data?.length === 0 && <p className="py-6 text-muted-foreground">{t('access.empty')}</p>}
    {query.data?.map(profile => <div key={profile.id} className="mt-2 flex items-center gap-2 border-t pt-2">
      <div className="min-w-0 flex-1"><strong className="break-all">{profile.name} · v{profile.version}</strong>
        <p className="truncate text-xs text-muted-foreground" title={profile.allowedOrigins.join(', ')}>{t('access.' + profile.authType)} · {profile.allowedOrigins.join(', ')}</p>
      </div>
      <span className="rounded bg-muted px-2 py-1 text-xs">{t('access.' + profile.secretState)}</span>
      {manage && !profile.disabledAt && <Button variant="outline" size="sm" disabled={profile.secretState !== 'configured'}
        title={profile.secretState !== 'configured' ? t('access.needsSecret') : undefined}
        onClick={() => setAction({ kind: 'verify', profile })}>{t('access.verify')}</Button>}
      {manage && !profile.disabledAt && (['edit', 'rotate', 'disable'] as const).map(kind =>
        <Button key={kind} variant="outline" size="sm" onClick={() => setAction({ kind, profile })}>{t('access.' + kind)}</Button>)}
    </div>)}
    {action && <AccessProfileDialog action={action} close={() => setAction(undefined)} />}
  </section>
}
