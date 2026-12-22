import { useTranslation } from 'react-i18next'
import type { CollectorDetail, SiteNetworkInput, EgressPolicy, RateLimitOverride, UpdateCollectorInput } from '@/api/types'
import { Input } from '@/components/ui/input'
import { QueryError } from '@/components/query-error'
import { usePools } from '../settings/use-pools'

export function validRates(rates?: RateLimitOverride) {
  return !rates || (Object.values(rates).every(n => n > 0 && n <= 32) && Number.isInteger(rates.maxConcurrency ?? 1))
}

export function boundProfile(collector: CollectorDetail) {
  return Boolean(collector.accessProfileRef || collector.candidate?.gatherSpec?.sourceContext?.accessProfileRef)
}

export function SourceNetwork({ collector, draft, change, disabled }: {
  collector: CollectorDetail
  draft: UpdateCollectorInput
  change: (input: Partial<UpdateCollectorInput>) => void
  disabled: boolean
}) {
  const policy = draft.egressPolicy ?? collector.egressPolicy ?? { mode: 'direct' }
  const rates = draft.rateLimitOverride === undefined ? collector.rateLimitOverride : draft.rateLimitOverride
  return <NetworkFields bound={boundProfile(collector)} policy={policy} rates={rates} change={change} disabled={disabled} />
}

export function NetworkFields({ bound, policy, rates, change, disabled, keep }: {
  bound: boolean
  policy?: EgressPolicy
  rates?: RateLimitOverride
  change: (input: SiteNetworkInput) => void
  disabled: boolean
  keep?: string
}) {
  const { t } = useTranslation('settings')
  const pools = usePools()
  const options: { policy: EgressPolicy, label: string, disabled?: boolean }[] = [
    { policy: { mode: 'direct' }, label: t('network.direct') },
  ]
  for (const pool of pools.data ?? []) {
    options.push({ policy: { mode: 'pool', poolId: pool.id }, label: t('network.pool') + ' · ' + pool.name, disabled: bound || !pool.enabled })
    if (pool.mode === 'static_pool') for (const node of pool.endpoints) {
      options.push({ policy: { mode: 'endpoint', endpointId: node.id }, label: t('network.endpoint') + ' · ' + pool.name + ' · ' + node.host + ':' + node.port, disabled: !pool.enabled || node.state === 'disabled' })
    }
  }
  const selected = !policy ? -1 : options.findIndex(({ policy: item }) => policy.mode === 'pool' ? item.mode === 'pool' && item.poolId === policy.poolId :
    policy.mode === 'endpoint' ? item.mode === 'endpoint' && item.endpointId === policy.endpointId : item.mode === 'direct')
  return <fieldset disabled={disabled} className="grid min-w-0 grid-cols-2 gap-2 border-t pt-3 text-sm">
    <legend className="font-semibold">{t('network.source')}</legend>
    <label className="col-span-2 min-w-0">{t('network.egress')}
      <select className="block w-full min-w-0 rounded border bg-card p-2" value={selected} onChange={event => change({ egressPolicy: options[Number(event.target.value)]?.policy })}>
        {keep && <option value={-1}>{keep}</option>}
        {policy && selected < 0 && <option disabled value={-1}>{policy.mode === 'pool' ? policy.poolId : policy.mode === 'endpoint' ? policy.endpointId : ''}</option>}
        {options.map((item, index) => <option key={index} value={index} disabled={item.disabled}>{item.label}</option>)}
      </select>
    </label>
    {bound && <p className="col-span-2">{t('network.bound')}</p>}
    <div className="col-span-2"><QueryError error={pools.error} onRetry={() => void pools.refetch()} /></div>
    {(['maxConcurrency', 'requestsPerSecond'] as const).map(key => <label key={key}>{t('network.' + key)}
      <Input type="number" min={key === 'maxConcurrency' ? 1 : 0} step={key === 'maxConcurrency' ? 1 : 'any'} max={32}
        placeholder={t('network.inherit')} defaultValue={rates?.[key]} onChange={event => {
          const next = { ...rates }
          if (event.target.value === '' && !event.target.validity.badInput) delete next[key]
          else next[key] = event.target.valueAsNumber
          change({ rateLimitOverride: Object.keys(next).length ? next : null })
        }} />
    </label>)}
    {!validRates(rates) && <p role="alert" className="col-span-2 text-destructive">{t('network.range')}</p>}
  </fieldset>
}
