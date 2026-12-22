import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '@/api/client'
import type { AccessProfile, AccessProfileInput } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { useAuth } from '@/features/auth/auth-gate'

export function canReadProfiles(enabled: boolean, role: string) {
  return enabled && ['administrator', 'engineer', 'reviewer'].includes(role)
}

export function useProfiles() {
  const { user, authEnabled } = useAuth()
  return useQuery({
    queryKey: ['access-profiles', user.id], queryFn: api.accessProfiles,
    enabled: canReadProfiles(authEnabled, user.role), retry: false,
  })
}

type Action = { kind: 'create', profile?: undefined } | { kind: 'edit' | 'rotate' | 'disable', profile: AccessProfile }
const types = ['bearer', 'basic', 'api_key_header', 'cookie_session'] as const

function ProfileDialog({ action, close }: { action: Action, close: () => void }) {
  const { t } = useTranslation('settings')
  const cache = useQueryClient()
  const { kind, profile } = action
  const [type, setType] = useState<AccessProfile['authType']>(profile?.authType ?? 'bearer')
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  const custom = type === 'api_key_header' || type === 'cookie_session'

  // Keep credential fields uncontrolled and out of the mutation cache, including on errors.
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const data = new FormData(form)
    form.querySelectorAll<HTMLInputElement>('input[type=password]').forEach(field => { field.value = '' })
    const value = (key: string) => String(data.get(key) ?? '')
    const list = (key: string) => value(key).trim().split(/[\s,]+/).filter(Boolean)
    setBusy(true)
    setFailed(false)
    try {
      if (kind === 'disable') await api.disableProfile(profile.id)
      else {
        const secret = type === 'basic' ? { username: value('username'), password: value('secret') } : value('secret')
        if (kind === 'rotate') await api.rotateProfile(profile.id, secret)
        else {
          const input: AccessProfileInput = {
            name: value('name').trim(), authType: type, allowedOrigins: list('origins'), allowedPathPrefixes: list('paths'),
            injectionSpec: { location: type === 'cookie_session' ? 'cookie' : 'header', name: custom ? value('key').trim() : 'Authorization' },
            authProbe: { loginPaths: list('login'), ssoOrigins: list('sso') },
            modelExposure: data.has('exposure') ? 'redacted_samples' : 'deny', secret,
          }
          await api.saveProfile(input, profile?.id)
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
        <fieldset className="grid gap-3 text-sm" disabled={busy}>
          {(kind === 'create' || kind === 'edit') && <>
            <label>{t('access.name')}<Input name="name" required maxLength={100} defaultValue={profile?.name} /></label>
            <label>{t('access.type')}<select className="block w-full rounded-md border bg-card p-2" value={type} onChange={e => setType(e.target.value as AccessProfile['authType'])}>
              {types.map(item => <option key={item} value={item}>{t('access.' + item)}</option>)}
            </select></label>
            {custom && <label key={type}>{t('access.key')}<Input required name="key" defaultValue={type === profile?.authType ? profile.injectionSpec.name : ''} /></label>}
            <label>{t('access.origins')}<Input name="origins" required defaultValue={profile?.allowedOrigins.join(', ')} /></label>
            <label>{t('access.paths')}<Input name="paths" required defaultValue={profile?.allowedPathPrefixes.join(', ')} /></label>
            <details><summary>{t('access.probe')}</summary>
              <label>{t('access.login')}<Input name="login" defaultValue={profile?.authProbe?.loginPaths?.join(', ')} /></label>
              <label>{t('access.sso')}<Input name="sso" defaultValue={profile?.authProbe?.ssoOrigins?.join(', ')} /></label>
            </details>
            <label><input type="checkbox" name="exposure" defaultChecked={profile?.modelExposure === 'redacted_samples'} /> {t('access.exposure')}</label>
          </>}
          {kind !== 'disable' && <div key={type}>
            {type === 'basic' && <label>{t('access.username')}<Input type="password" name="username" autoComplete="new-password" required /></label>}
            <label>{t(type === 'cookie_session' ? 'access.cookie' : 'access.secret')}<Input type="password" autoComplete="new-password" name="secret" required /></label>
          </div>}
          {failed && <p role="alert" className="text-destructive">{t('access.failed')}</p>}
          <DialogFooter><Button type="button" variant="ghost" onClick={close}>{t('common:action.cancel')}</Button>
            <Button variant={kind === 'disable' ? 'destructive' : 'default'} type="submit">{t('access.' + kind)}</Button>
          </DialogFooter>
        </fieldset>
      </form>
    </DialogContent>
  </Dialog>
}

export function AccessProfiles() {
  const { t } = useTranslation('settings')
  const { user, authEnabled } = useAuth()
  const query = useProfiles()
  const [action, setAction] = useState<Action>()
  if (!canReadProfiles(authEnabled, user.role)) return null
  const manage = user.role === 'administrator'
  return <section className="mt-4 rounded-lg border bg-card p-5 text-sm">
    <header className="flex items-center justify-between"><h2 className="font-semibold">{t('tabs.access')}</h2>
      {manage && <Button onClick={() => setAction({ kind: 'create' })}>{t('access.create')}</Button>}
    </header>
    {query.isLoading && <p role="status">{t('common:state.loading')}</p>}
    {query.isError && <Button variant="outline" onClick={() => void query.refetch()}>{t('common:action.retry')}</Button>}
    {query.data?.length === 0 && <p className="py-6 text-muted-foreground">{t('access.empty')}</p>}
    {query.data?.map(profile => <div key={profile.id} className="mt-3 flex items-center gap-4 border-t pt-3">
      <div className="min-w-0 flex-1"><strong className="break-all">{profile.name} · v{profile.version}</strong>
        <p className="truncate text-xs text-muted-foreground" title={profile.allowedOrigins.join(', ')}>{t('access.' + profile.authType)} · {profile.allowedOrigins.join(', ')}</p>
      </div>
      <span className="rounded bg-muted px-2 py-1 text-xs">{t('access.' + profile.secretState)}</span>
      {manage && !profile.disabledAt && (['edit', 'rotate', 'disable'] as const).map(kind =>
        <Button key={kind} variant="outline" size="sm" onClick={() => setAction({ kind, profile })}>{t('access.' + kind)}</Button>)}
    </div>)}
    {action && <ProfileDialog action={action} close={() => setAction(undefined)} />}
  </section>
}
