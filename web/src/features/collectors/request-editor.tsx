import { useTranslation } from 'react-i18next'
import type { CandidateRule, CandidateRuleEditInput } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'

type Request = NonNullable<CandidateRuleEditInput['listRequest']>
const format = (value: unknown) => JSON.stringify(value, null, 2) ?? ''
function stageDraft(request: Request) {
  return {
    method: request.method ?? 'GET', contentType: request.contentType ?? 'application/json',
    headers: format(request.headers), queryParams: format(request.queryParams),
    body: format(request.body ?? {}), pagination: format(request.pagination),
  }
}
export function requestDraft({ gatherSpec: { collect } }: CandidateRule) {
  return {
    list: stageDraft(collect.list.request),
    detail: collect.detail && stageDraft(collect.detail.request),
    variants: (collect.list.filterVariants ?? []).map(({id,label,...overrides}) =>
      ({id,label, overrides: format(overrides)})),
  }
}
type Draft = ReturnType<typeof requestDraft>
type Stage = Draft['list']
function check(condition: unknown): asserts condition {
  if (!condition) throw new Error()
}
function object(value: unknown): asserts value is Record<string, unknown> {
  check(value && typeof value === 'object' && !Array.isArray(value))
}
function key(name: unknown) {
  check(typeof name === 'string' && /^[\p{L}\p{N}_.[\]-]{1,128}$/u.test(name) && !/authorization|cookie|password|passwd|secret|token|api[-_]?key|session[-_]?id/i.test(name))
}
function jsonValue(value: unknown, depth = 0) {
  check(depth <= 8)
  if (Array.isArray(value)) {
    check(value.length <= 256)
    value.forEach(item => jsonValue(item, depth + 1))
  } else if (value && typeof value === 'object') {
    check(Object.keys(value).length <= 128)
    for (const [name,item] of Object.entries(value)) { key(name); jsonValue(item, depth + 1) }
  } else if (typeof value === 'number') check(Number.isFinite(value) && (!Number.isInteger(value) || Number.isSafeInteger(value)))
  else if (typeof value === 'string') check(!value.includes('\0'))
}
function params(value: unknown, limit: number) {
  object(value)
  check(Object.keys(value).length <= 64)
  const encoded = new URLSearchParams()
  for (const [name,item] of Object.entries(value)) {
    key(name)
    check(['string','boolean','number'].includes(typeof item))
    jsonValue(item)
    encoded.append(name,String(item))
  }
  check(encoded.toString().length <= limit)
}
function validatePayload(stage: Stage, query: unknown, body: unknown) {
  if (query !== undefined) params(query,8192)
  if (stage.method === 'POST') {
    object(body)
    if (stage.contentType === 'application/json') {
      jsonValue(body)
      check(new TextEncoder().encode(JSON.stringify(body)).length <= 65536)
    } else params(body,65536)
  } else check(body === undefined)
}
function parse(stage: Stage, base: Request, page: boolean, pageParameter?: string) {
  const result = {...base, method: stage.method}
  delete result.contentType
  delete result.body
  delete result.pagination
  delete result.headers
  delete result.queryParams
  if (stage.method === 'POST') {
    result.contentType = stage.contentType
    result.body = JSON.parse(stage.body)
    object(result.body)
  }
  if (stage.queryParams.trim()) result.queryParams = JSON.parse(stage.queryParams)
  if (stage.headers.trim()) {
    const headers = JSON.parse(stage.headers)
    object(headers)
    const names = Object.keys(headers)
    check(new Set(names.map(name => name.toLowerCase())).size === names.length)
    for (const [name,value] of Object.entries(headers)) {
      check(/^(accept|accept-language|x-requested-with|referer)$/i.test(name))
      check(typeof value === 'string' && /^[ -~]{1,4096}$/.test(value) && value.trim() === value)
      if (name.toLowerCase() === 'referer') {
        const url = new URL(value)
        check(/^https?:$/.test(url.protocol) && !url.username && !url.password && !url.search && !url.hash && !value.includes('\\'))
      }
    }
    result.headers = headers as Record<string,string>
  }
  if (page && stage.pagination.trim()) {
    const config = JSON.parse(stage.pagination)
    object(config)
    check(Object.keys(config).every(name => ['location','pageParam','pageSizeParam','pageSize','startPage','step'].includes(name)))
    if ('location' in config) check(config.location === 'query' || (stage.method === 'POST' && config.location === 'body'))
    if ('pageParam' in config) key(config.pageParam)
    if ('pageSizeParam' in config || 'pageSize' in config) {
      key(config.pageSizeParam)
      check(config.pageSizeParam !== (config.pageParam ?? pageParameter) && 'pageSize' in config)
    }
    for (const [name,max] of Object.entries({startPage:2**31,step:100000,pageSize:10000})) {
      const n = config[name]
      if (n !== undefined) check(typeof n === 'number' && Number.isInteger(n) && n >= (name === 'startPage' ? 0 : 1) && n <= max)
    }
    result.pagination = config
  }
  validatePayload(stage,result.queryParams,result.body)
  return result
}

export function requestChanges(candidate: CandidateRule, draft: Draft, page: boolean, pageParameter = candidate.pagination.type === 'page' ? candidate.pagination.parameter : 'page') {
  const {collect,sourceContext} = candidate.gatherSpec
  const original = requestDraft(candidate)
  const changes: Partial<CandidateRuleEditInput> = {}
  const differs = (a: unknown,b: unknown) => JSON.stringify(a) !== JSON.stringify(b)
  try {
    const list = parse(draft.list,collect.list.request,page,pageParameter)
    check(sourceContext.transport !== 'browser' || list.method === 'GET')
    if (differs(draft.list,original.list) || (!page && original.list.pagination)) changes.listRequest = list
    if (draft.detail && collect.detail && differs(draft.detail,original.detail)) {
      const detail = parse(draft.detail,collect.detail.request,false)
      check((collect.detail.transport ?? sourceContext.transport) !== 'browser' || detail.method === 'GET')
      check(!collect.detail.resolution || (detail.method === 'GET' && !detail.queryParams))
      changes.detailRequest = detail
    }
    const ids = new Set<string>()
    check(draft.variants.length <= 10)
    const variants = draft.variants.map(({id,label,overrides}) => {
      check(/^[\p{L}\p{N}_.-]{1,64}$/u.test(id) && !ids.has(id) && label.trim() && label.length <= 128)
      ids.add(id)
      const data = JSON.parse(overrides)
      object(data)
      check(Object.keys(data).length && Object.keys(data).every(k => ['queryParams','body','clickSelectors'].includes(k)))
      if ('clickSelectors' in data) {
        const clicks = data.clickSelectors
        check(sourceContext.transport === 'browser' && Array.isArray(clicks) && clicks.length >= 1 && clicks.length <= 5)
        check(clicks.every(v => typeof v === 'string' && v.trim() && !v.includes('>>') && /^[\p{L}\p{N}_.#[\]= ':"()>-]{1,256}$/u.test(v)))
      }
      if ('queryParams' in data) params(data.queryParams,8192)
      if ('body' in data) { object(data.body); check(list.method === 'POST') }
      validatePayload(draft.list,{...list.queryParams,...data.queryParams as object},list.body && {...list.body,...data.body as object})
      return {id,label,...data}
    })
    if (differs(draft.variants,original.variants)) changes.filterVariants = variants.length ? variants : null
    return changes
  } catch { return null }
}

export function RequestEditor({draft,onChange,candidate,page,detail=false}: {
  draft: Draft; onChange: (value: Draft) => void; candidate: CandidateRule; page: boolean; detail?: boolean
}) {
  const {t} = useTranslation('collectorDetail')
  const stage = detail ? draft.detail : draft.list
  if (!stage) return null
  const {collect,sourceContext} = candidate.gatherSpec
  const browser = (detail ? collect.detail?.transport ?? sourceContext.transport : sourceContext.transport) === 'browser'
  const fixed = detail && collect.detail?.resolution
  const update = (patch: Partial<Stage>) => onChange({...draft,[detail ? 'detail' : 'list']:{...stage,...patch}})
  const field = (name: 'queryParams'|'body'|'headers'|'pagination', placeholder = '{}') =>
    <label>{t('request.' + name)}<Textarea className="font-mono" placeholder={placeholder} value={stage[name]} onChange={e => update({[name]:e.target.value})} /></label>
  return <div className="grid gap-2 text-sm">
    <details>
      <summary className="cursor-pointer py-2 font-medium">{t(detail ? 'request.detail' : 'request.list')} · {stage.method}</summary>
      <div className="grid grid-cols-2 gap-3 rounded-md border p-3">
        <label>{t('request.method')}<select className="block w-full rounded border bg-background p-2" disabled={browser || !!fixed} value={stage.method} onChange={e => update({method:e.target.value as Stage['method']})}><option>GET</option><option>POST</option></select></label>
        {stage.method === 'POST' && <label>{t('request.type')}<select className="block w-full rounded border bg-background p-2" value={stage.contentType} onChange={e => update({contentType:e.target.value as Stage['contentType']})}><option>application/json</option><option>application/x-www-form-urlencoded</option></select></label>}
        <p className="col-span-2 text-xs text-muted-foreground">{t('request.safe')}</p>
        {!fixed && field('queryParams')}
        {field('headers')}
        {stage.method === 'POST' && field('body')}
        {!detail && page && field('pagination','{"location":"query","pageParam":"page","startPage":1,"step":1,"pageSizeParam":"limit","pageSize":20}')}
      </div>
    </details>
    {!detail && candidate.mode === 'list_detail' && <details>
      <summary className="cursor-pointer py-2 font-medium">{t('request.variants')} · {draft.variants.length}/10</summary>
      <p className="text-xs text-muted-foreground">{t('request.overrides')} {browser && t('request.clicks')}</p>
      {draft.variants.map((item,index) => {
        const change = (patch: Partial<typeof item>) => onChange({...draft,variants:draft.variants.map((v,i) => i === index ? {...v,...patch} : v)})
        return <div className="my-2 grid grid-cols-[1fr_2fr_auto] items-end gap-2 rounded-md border p-2" key={index}>
          <label>{t('request.id')}<Input maxLength={64} value={item.id} onChange={e => change({id:e.target.value})}/></label>
          <label>{t('request.label')}<Input maxLength={128} value={item.label} onChange={e => change({label:e.target.value})}/></label>
          <Button variant="outline" onClick={() => onChange({...draft,variants:draft.variants.filter((_,i) => i !== index)})}>{t('request.remove')}</Button>
          <label className="col-span-3">{t('request.override')}<Textarea className="font-mono" value={item.overrides} onChange={e => change({overrides:e.target.value})}/></label>
        </div>
      })}
      <Button className="mt-2" variant="outline" disabled={draft.variants.length >= 10} onClick={() => onChange({...draft,variants:[...draft.variants,{id:'',label:'',overrides:'{"queryParams":{}}'}]})}>{t('request.add')}</Button>
    </details>}
  </div>
}
