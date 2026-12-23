import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Pencil, Plus, Trash2 } from 'lucide-react'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, ApiRequestError } from '@/api/client'
import type { DeliveryTarget, DeliveryTargetInput } from '@/api/types'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'

const engines = { postgres: 'PostgreSQL', mysql: 'MySQL' }
const queryKey = ['delivery-targets']
const identity = ['kind', 'host', 'port', 'databaseName', 'username', 'sslMode'] as const
const selectStyle = 'h-9 w-full rounded-md border bg-background px-2'

export function DeliveryTargets({ writable }: { writable: boolean }) {
  const { t } = useTranslation('settings', { keyPrefix: 'destinations' })
  const targets = useQuery({ queryKey, queryFn: api.deliveryTargets })
  const [editor, setEditor] = useState<DeliveryTarget | 'new' | null>(null)
  const [removing, setRemoving] = useState<DeliveryTarget | null>(null)
  const client = useQueryClient()
  const refresh = () => client.invalidateQueries({ queryKey })
  const remove = useMutation({
    mutationFn: api.deleteDeliveryTarget,
    onSuccess: () => { setRemoving(null); void refresh() },
  })
  const probe = useMutation({
    mutationFn: api.testDeliveryTarget,
    onError: () => { void refresh() },
    onSuccess: (result, id) => {
      client.setQueryData<DeliveryTarget[]>(queryKey, rows => rows?.map(row => row.id === id
        ? { ...row, lastTestOk: result.ok, lastTestError: result.error, lastTestedAt: result.testedAt }
        : row))
    },
  })
  const conflict = remove.error instanceof ApiRequestError && remove.error.code === 'DELIVERY_TARGET_IN_USE'
    ? t('inUse', { references: remove.error.details?.referenceCount ?? '—' }) : remove.error?.message
  return <section className="rounded-lg border bg-card text-sm">
    <header className="mb-4 flex items-center justify-between gap-2">
      <div><h2 className="font-semibold">{t('title')}</h2><p className="text-xs text-muted-foreground">{t('intro')}</p></div>
      {writable && <Button size="sm" onClick={() => setEditor('new')}><Plus />{t('add')}</Button>}
    </header>
    {targets.isLoading && <Skeleton className="h-16" />}
    {targets.error && <p role="alert" className="text-destructive">{targets.error.message}</p>}
    {targets.data?.length === 0 && <div className="card-empty">{t('empty')}</div>}
    {!!targets.data?.length && <table className="w-full table-fixed text-left text-xs [overflow-wrap:anywhere] [&_td]:py-3 [&_td]:pr-2 [&_th]:py-2">
      <thead className="text-muted-foreground"><tr>
        <th>{t('name')}</th><th className="w-[26%]">{t('connection')}</th><th>{t('account')}</th><th>{t('last')}</th>
        {writable && <th className="w-40" />}
      </tr></thead>
      <tbody>{targets.data.map(row => {
        const testing = probe.variables === row.id && probe.isPending
        const result = probe.variables === row.id && probe.data?.testedAt === row.lastTestedAt ? probe.data : null
        return <tr key={row.id} className="border-t">
          <td><strong className="block text-sm">{row.name}</strong><Badge variant="secondary">{engines[row.kind]}</Badge></td>
          <td><code>{row.host}:{row.port}</code><div>{row.databaseName}{row.schemaName && ' / ' + row.schemaName}</div></td>
          <td>{row.username} · {row.sslMode}
            <div className="mt-1 flex flex-wrap items-center gap-1">
              <Badge variant="outline" className={row.hasPassword ? '' : 'text-warning'}>{t(row.hasPassword ? 'configured' : 'missing')}</Badge>
              <span className={row.enabled ? 'text-success' : 'text-muted-foreground'}>{t(row.enabled ? 'enabled' : 'disabled')}</span>
            </div>
          </td>
          <td aria-live="polite">
            <span className={row.lastTestOk === null ? 'text-muted-foreground' : row.lastTestOk ? 'text-success' : 'text-destructive'}>
              {t(row.lastTestOk === null ? 'untested' : row.lastTestOk ? 'passed' : 'failed')}
              {result && ' · ' + result.latencyMs + ' ms'}
            </span>
            {row.lastTestedAt && <div className="text-muted-foreground">{new Date(row.lastTestedAt).toLocaleString(undefined, { dateStyle: 'short', timeStyle: 'short' })}</div>}
            {row.lastTestError && <div className="text-destructive">{row.lastTestError}</div>}
          </td>
          {writable && <td><div className="flex items-center justify-end gap-1">
            <Button size="sm" variant="outline" disabled={probe.isPending} onClick={() => probe.mutate(row.id)}>{t(testing ? 'testing' : 'test')}</Button>
            <Button size="icon-sm" variant="ghost" aria-label={t('edit') + ' ' + row.name} onClick={() => setEditor(row)}><Pencil /></Button>
            <Button size="icon-sm" variant="ghost" aria-label={t('delete') + ' ' + row.name} onClick={() => { remove.reset(); setRemoving(row) }}><Trash2 /></Button>
          </div></td>}
        </tr>
      })}</tbody>
    </table>}
    {probe.error && <p role="alert" className="text-destructive">{probe.error instanceof ApiRequestError && probe.error.code === 'DELIVERY_TARGET_CHANGED' ? t('changed') : probe.error.message}</p>}
    {writable && editor && <TargetEditor row={editor === 'new' ? undefined : editor} close={() => setEditor(null)} />}
    {writable && removing && <Dialog open onOpenChange={() => setRemoving(null)}>
      <DialogContent>
        <DialogHeader><DialogTitle>{t('delete')}</DialogTitle><DialogDescription className="break-all">{t('confirm', { name: removing.name })}</DialogDescription></DialogHeader>
        {remove.error && <p role="alert" className="text-destructive">{conflict}</p>}
        <DialogFooter><Button variant="destructive" disabled={remove.isPending} onClick={() => remove.mutate(removing.id)}>{t('delete')}</Button></DialogFooter>
      </DialogContent>
    </Dialog>}
  </section>
}

function TargetEditor({ row, close }: { row?: DeliveryTarget; close: () => void }) {
  const { t } = useTranslation('settings', { keyPrefix: 'destinations' })
  const client = useQueryClient()
  const [draft, setDraft] = useState({
    name: row?.name ?? '', host: row?.host ?? '', port: String(row?.port ?? 5432),
    databaseName: row?.databaseName ?? '', schemaName: row?.schemaName ?? 'public',
    username: row?.username ?? '', kind: row?.kind ?? 'postgres',
    sslMode: row?.sslMode ?? 'require', enabled: row?.enabled ?? true,
  })
  const [clear, setClear] = useState(false)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<Error>()
  const input = { ...draft, port: Number(draft.port) }
  const changed = row && identity.some(key => input[key] !== row[key])
  // Keep the write-only value out of component state and the mutation cache.
  async function submit(form: HTMLFormElement) {
    const field = form.elements.namedItem('password') as HTMLInputElement
    const payload: DeliveryTargetInput = { ...input }
    if (clear) payload.password = null
    else if (field.value) payload.password = field.value
    field.value = ''
    setPending(true)
    setError(undefined)
    try {
      if (row) {
        // A disable-only PATCH is allowed even if the host left the allowlist.
        const disableOnly = !payload.enabled && !changed && payload.password === undefined &&
          payload.name === row.name && payload.schemaName === row.schemaName
        await api.updateDeliveryTarget(row.id, disableOnly ? { enabled: false } : payload)
      } else await api.createDeliveryTarget(payload)
      void client.invalidateQueries({ queryKey })
      close()
    } catch (err) {
      setError(err as Error)
      setPending(false)
    }
  }
  return <Dialog open onOpenChange={() => { if (!pending) close() }}>
    <DialogContent className="sm:max-w-xl">
      <DialogHeader><DialogTitle>{t(row ? 'edit' : 'add')}</DialogTitle><DialogDescription>{t('hint')}</DialogDescription></DialogHeader>
      <form onSubmit={event => { event.preventDefault(); void submit(event.currentTarget) }}>
        <fieldset disabled={pending} className="grid grid-cols-2 gap-3 [&_label]:grid [&_label]:gap-1">
          <label>{t('kind')}<select className={selectStyle} value={draft.kind} onChange={event => {
            const kind = event.target.value as DeliveryTarget['kind']
            setDraft({ ...draft, kind, port: kind === 'mysql' ? '3306' : '5432', schemaName: kind === 'mysql' ? '' : 'public' })
          }}>{Object.entries(engines).map(([kind, name]) => <option key={kind} value={kind}>{name}</option>)}</select></label>
          {(['name', 'host', 'port', 'databaseName', 'username'] as const).map(key =>
            <label key={key}>{t(key)}<Input required value={draft[key]} onChange={event => setDraft({ ...draft, [key]: event.target.value })}
              {...(key === 'port' ? { type: 'number', min: 1, max: 65535 } : { maxLength: key === 'name' ? 120 : key === 'host' ? 253 : 128 })} /></label>)}
          <label>{t('tls')}<select className={selectStyle} value={draft.sslMode} onChange={event => setDraft({ ...draft, sslMode: event.target.value as DeliveryTarget['sslMode'] })}>
            {['require', 'prefer', 'disable'].map(mode => <option key={mode}>{mode}</option>)}
          </select></label>
          {draft.kind === 'postgres' && <label>{t('schemaName')}<Input value={draft.schemaName} required pattern="[A-Za-z_][A-Za-z0-9_]{0,62}" maxLength={63} placeholder="public" onChange={event => setDraft({ ...draft, schemaName: event.target.value })} /></label>}
          <label className="col-span-2">{t('password')}<Input key={String(clear)} name="password" type="password" maxLength={4096} autoComplete="new-password"
            disabled={clear} required={changed && !clear} placeholder={row?.hasPassword && !changed && !clear ? t('keep') : ''} /></label>
          <label className="grid-flow-col justify-start"><input type="checkbox" checked={draft.enabled} onChange={event => setDraft({ ...draft, enabled: event.target.checked })} />{t('enabled')}</label>
          {row && <label className="grid-flow-col justify-start"><input type="checkbox" checked={clear} onChange={event => setClear(event.target.checked)} />{t('clear')}</label>}
          {changed && <p className="col-span-2 text-warning">{t('warning')}</p>}
          {error && <p className="col-span-2 text-destructive" role="alert">{error instanceof ApiRequestError && error.pointer === '/password' ? t('warning') : error.message}</p>}
        </fieldset>
        <DialogFooter className="mt-4 mx-0 mb-0 border-0 bg-transparent p-0"><Button disabled={pending} type="submit">{t('save')}</Button></DialogFooter>
      </form>
    </DialogContent>
  </Dialog>
}
