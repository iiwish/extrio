import { AgentPromptCopy, McpGuide } from '@/components/mcp-guide'
import { useQuery } from '@tanstack/react-query'
import { Copy, KeyRound, Plus, RefreshCw } from 'lucide-react'
import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '@/api/client'
import type { AgentToken, AgentTokenInput, UserRole } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { useAuth } from '@/features/auth/auth-gate'
import './agent-tokens.css'

const scopes = {
  'data:export': 'export', 'ai:explore': 'explore', 'analytics:query': 'analytics', 'data:read': 'data',
  'read:all': 'all', 'collections:write': 'collections', 'collectors:write': 'collectors',
  'runs:trigger': 'trigger', 'runs:cancel': 'cancel', 'proposals:create': 'proposals',
} as const satisfies Record<AgentTokenInput['scopes'][number], string>
const choices = Object.keys(scopes) as AgentTokenInput['scopes']
const readScopes: AgentTokenInput['scopes'] = ['read:all', 'data:read', 'analytics:query', 'data:export']
const roles: UserRole[] = ['viewer', 'reviewer', 'engineer', 'administrator']
type Mode = 'create' | 'issued' | AgentToken | null

export function AgentTokens() {
  const { t, i18n } = useTranslation('settings')
  const { isSandbox } = useAuth()
  const query = useQuery({ queryKey: ['agent-tokens'], queryFn: api.agentTokens, gcTime: 0, retry: false })
  const [mode, setMode] = useState<Mode>(null)
  const collections = useQuery({ queryKey: ['token-collections'], queryFn: api.collections, enabled: mode === 'create', retry: false })
  const [role, setRole] = useState<UserRole>('viewer')
  const [selected, setSelected] = useState<AgentTokenInput['scopes']>(['data:read'])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  // The one-time secret never enters the query or mutation cache.
  const [secret, setSecret] = useState('')
  const [copied, setCopied] = useState(false)
  const date = (value: string) => new Date(value).toLocaleString(i18n.language, { dateStyle: 'short', timeStyle: 'short' })

  function close() {
    if (busy) return
    setMode(null)
    setError('')
    setCopied(false)
    setSecret('')
    setRole('viewer')
    setSelected(['data:read'])
  }

  async function rotate(row: AgentToken) {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      const result = await api.rotateAgentToken(row.id)
      setSecret(result.token)
      setMode('issued')
      void query.refetch()
    } catch {
      setError(t('tokens.failure'))
    } finally {
      setBusy(false)
    }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || !mode || mode === 'issued') return
    setError('')
    setBusy(true)
    try {
      if (mode === 'create') {
        const form = new FormData(event.currentTarget)
        const result = await api.createAgentToken({
          role, name: String(form.get('name')).trim(), scopes: selected,
          expiresInDays: Number(form.get('days')),
          ownerType: form.get('owner') === 'service' ? 'service' : 'user',
          allowedCollectionIds: form.getAll('collection').map(String),
        })
        setSecret(result.token)
        setMode('issued')
      } else {
        await api.revokeAgentToken(mode.id)
        setMode(null)
      }
      void query.refetch()
    } catch {
      setError(t('tokens.failure'))
    } finally {
      setBusy(false)
    }
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(secret)
      setCopied(true)
      setError('')
    } catch { setError(t('tokens.copyError')) }
  }

  return <section className="settings-users agent-tokens">
    <header className="settings-users-toolbar">
      <div><h2><KeyRound />{t('tokens.title')}</h2></div>
      <div className="token-actions flex flex-wrap items-center gap-2">
        <AgentPromptCopy />
        <Button variant="outline" size="icon-sm" aria-label={t('tokens.refresh')} disabled={query.isFetching} onClick={() => void query.refetch()}><RefreshCw /></Button>
        <Button size="sm" disabled={busy || isSandbox} title={isSandbox ? t('common:sandbox.readOnlyNotice') : undefined} onClick={() => { setError(''); setMode('create') }}><Plus />{t('tokens.create')}</Button>
      </div>
    </header>
    {isSandbox && <p className="mb-3 text-xs text-muted-foreground">{t('common:sandbox.readOnlyNotice')}</p>}
    {!mode && error && <p role="alert" className="text-destructive">{error}</p>}
    {query.isError ? <p role="alert">{t('tokens.failure')}</p> : query.isPending ? <p>{t('tokens.load')}</p> :
      <table aria-label={t('tokens.title')}>
        <thead><tr>{(['identity', 'role', 'scopes', 'expires', 'last', 'status', 'actions'] as const).map(key =>
          <th key={key}>{t(`tokens.${key}`)}</th>)}</tr></thead>
        <tbody>{query.data.map(row => <tr key={row.id}>
          <td><strong>{row.name}</strong><code>{row.tokenPrefix}…</code>
            <small>{t(`tokens.${row.ownerType}`)} · {row.allowedCollectionIds?.length
              ? t('tokens.count', { total: row.allowedCollectionIds.length }) : t('tokens.allCollections')}</small></td>
          <td>{t(`roles.${row.role}`, { ns: 'common' })}</td>
          <td>{row.scopes.map(scope => <code key={scope}>{scope}</code>)}</td>
          <td>{row.graceUntil ? <>{date(row.graceUntil)}<small>{t('tokens.grace')}</small></> :
            row.expiresAt ? date(row.expiresAt) : t('tokens.never')}</td>
          <td>{row.lastUsedAt ? date(row.lastUsedAt) : t('tokens.unused')}</td>
          <td><span className={row.status === 'active' ? 'text-success' : 'text-muted-foreground'}>{t(`tokens.${row.status}`)}</span>
            {row.revokedAt && <small>{date(row.revokedAt)}</small>}</td>
          <td><div className="grid gap-1">
            {row.status === 'active' && !row.replacedByTokenId &&
              <Button size="sm" variant="outline" disabled={busy || isSandbox} title={isSandbox ? t('common:sandbox.readOnlyNotice') : t('tokens.rotateHint')} onClick={() => void rotate(row)}>
                {t('tokens.rotate')}
              </Button>}
            {(row.status === 'active' || row.status === 'issuer_inactive') && <Button size="sm" variant="outline" onClick={() => { setError(''); setMode(row) }} disabled={busy || isSandbox} title={isSandbox ? t('common:sandbox.readOnlyNotice') : undefined}>{t('tokens.revoke')}</Button>}
          </div></td>
        </tr>)}
        {!query.data.length && <tr><td colSpan={7} className="text-center text-muted-foreground">{t('tokens.empty')}</td></tr>}</tbody>
      </table>}
    <McpGuide />
    <Dialog open={mode !== null} onOpenChange={open => { if (!open) close() }}>
      <DialogContent className="settings-dialog model-settings-dialog agent-dialog" showCloseButton={!busy}>
        <DialogHeader>
          <DialogTitle>{mode === 'create' ? t('tokens.create') : mode === 'issued' ? t('tokens.once') : t('tokens.confirm')}</DialogTitle>
          <DialogDescription>{mode === 'create' ? t('tokens.description') : mode === 'issued' ? t('tokens.warning') :
            t('tokens.confirmText', { name: mode?.name })}</DialogDescription>
        </DialogHeader>
        {mode === 'issued' ? <>
          <Input readOnly aria-label={t('tokens.secret')} className="font-mono" value={secret} onFocus={event => event.target.select()} />
          <p className="text-xs text-muted-foreground">{t('mcp.next')}</p>
        </> :
          <form id="agent-form" className="settings-dialog-form" onSubmit={submit}>
            {mode === 'create' && <>
              <div className="grid grid-cols-2 gap-4">
                <label className="field-group">{t('tokens.name')}<Input name="name" pattern=".*\S.*" maxLength={100} required /></label>
                <label className="field-group">{t('tokens.role')}
                  <select value={role} onChange={event => {
                    const next = event.target.value as UserRole
                    setRole(next)
                    if (next === 'viewer' || next === 'reviewer') setSelected(selected.filter(scope => readScopes.includes(scope)))
                  }}>{roles.map(value => <option key={value} value={value}>{t(`roles.${value}`, { ns: 'common' })}</option>)}</select>
                </label>
              </div>
              <div className="grid grid-cols-2 gap-4">
                <label className="field-group">{t('tokens.owner')}
                  <select name="owner" defaultValue="user">
                    <option value="user">{t('tokens.user')}</option>
                    <option value="service">{t('tokens.service')}</option>
                  </select>
                </label>
                <label className="field-group">{t('tokens.days')}
                  <Input type="number" name="days" defaultValue={30} required min={1} max={90} />
                </label>
              </div>
              <fieldset><legend>{t('tokens.scopes')}</legend>
                <div className="grid grid-cols-2 gap-2">{choices.map(scope => {
                  const disabled = ['viewer', 'reviewer'].includes(role) && !readScopes.includes(scope)
                  return <label key={scope} className="settings-checkbox" aria-disabled={disabled}>
                    <input type="checkbox" disabled={disabled} checked={selected.includes(scope)} onChange={event =>
                      setSelected(event.target.checked ? [...selected, scope] : selected.filter(value => value !== scope))} />
                    <span>{t(`tokens.scopeLabels.${scopes[scope]}`)}<code>{scope}</code></span>
                  </label>
                })}</div>
              </fieldset>
              <fieldset>
                <legend>{t('tokens.collections')}</legend>
                <p className="mb-2 text-xs text-muted-foreground">{t('tokens.hint')}</p>
                {collections.isError ? <p role="alert">{t('tokens.failure')}</p> : collections.isPending
                  ? <p>{t('tokens.loadingCollections')}</p> :
                  <div className="grid grid-cols-2 gap-2">
                    {collections.data.map(row => <label key={row.id} className="settings-checkbox min-w-0 max-w-full">
                      <input type="checkbox" name="collection" value={row.id} className="shrink-0" />
                      <span className="truncate" title={row.id}>{row.name}</span>
                    </label>)}
                  </div>}
              </fieldset>
            </>}
          </form>}
        {error && <p role="alert" className="text-destructive">{error}</p>}
        <DialogFooter>
          <Button variant="outline" disabled={busy} onClick={close}>{mode === 'issued' ? t('tokens.done') : t('common:action.cancel')}</Button>
          {mode === 'issued' ? <Button onClick={copy}><Copy />{copied ? t('tokens.copied') : t('tokens.copy')}</Button> :
            <Button type="submit" form="agent-form" variant={mode === 'create' ? 'default' : 'destructive'}
              disabled={busy || (mode === 'create' && (!selected.length || !collections.isSuccess))}>{mode === 'create' ? t('tokens.create') : t('tokens.confirm')}</Button>}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  </section>
}
