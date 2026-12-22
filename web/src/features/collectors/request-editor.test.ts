import { expect, it } from 'vitest'
import { candidateRule } from '@/api/fixtures'
import { requestChanges, requestDraft } from './request-editor'

it('preserves stage metadata and supports JSON, forms, pagination and variant removal', () => {
  const candidate = structuredClone(candidateRule)
  const draft = requestDraft(candidate)
  expect(requestChanges(candidate,draft,false)).toEqual({})
  Object.assign(draft.list,{method:'POST',body:'{"q":"books"}',pagination:'{"location":"body","pageParam":"offset","step":20}'})
  Object.assign(draft.detail!,{method:'POST',contentType:'application/x-www-form-urlencoded',body:'{"mode":"full"}'})
  draft.variants.push({id:'a',label:'A',overrides:'{"body":{"region":1}}'})
  expect(requestChanges(candidate,draft,true)).toMatchObject({
    listRequest:{method:'POST',contentType:'application/json',entrypointIndex:0,body:{q:'books'},pagination:{step:20}},
    detailRequest:{method:'POST',urlTemplate:'{{detailUrl}}',body:{mode:'full'}},
    filterVariants:[{id:'a',label:'A',body:{region:1}}],
  })
  candidate.gatherSpec.collect.list.filterVariants = [{id:'a',label:'A',queryParams:{}}]
  draft.variants = []
  expect(requestChanges(candidate,draft,true)?.filterVariants).toBeNull()
})

it('rejects unsafe headers, invalid bodies, invalid pagination and non-unique or excessive variants', () => {
  const draft = requestDraft(candidateRule)
  for (const patch of [{headers:'{"Cookie":"x"}'},{headers:'{"Authorization":"x"}'},{method:'POST',body:'['},{method:'POST',body:'[]'},
    {method:'POST',contentType:'application/x-www-form-urlencoded',body:'{"q":[]}'},{queryParams:'{"token":"x"}'},{pagination:'{"location":"body"}'},{pagination:'{"pageSize":12}'}]) {
    expect(requestChanges(candidateRule,{...draft,list:Object.assign({},draft.list,patch)},true)).toBeNull()
  }
  const variant = {id:'one',label:'A',overrides:'{"queryParams":{"region":1}}'}
  expect(requestChanges(candidateRule,{...draft,variants:[variant,variant]},false)).toBeNull()
  expect(requestChanges(candidateRule,{...draft,variants:Array.from({length:11},(_,i)=>({...variant,id:String(i)}))},false)).toBeNull()
})

it('permits click selectors only in Browser and prohibits Browser POST', () => {
  const candidate = structuredClone(candidateRule)
  const draft = requestDraft(candidate)
  draft.variants.push({id:'a',label:'A',overrides:'{"clickSelectors":[".region"]}'})
  expect(requestChanges(candidate,draft,false)).toBeNull()
  candidate.gatherSpec.sourceContext.transport = 'browser'
  expect(requestChanges(candidate,draft,false)?.filterVariants).toHaveLength(1)
  draft.list.method = 'POST'
  expect(requestChanges(candidate,draft,false)).toBeNull()
})

it('checks page size against the inherited edited parameter unless explicitly overridden', () => {
  const draft = requestDraft(candidateRule)
  draft.list.pagination = '{"location":"query","pageSizeParam":"offset","pageSize":20}'
  expect(requestChanges(candidateRule,draft,true,'offset')).toBeNull()
  expect(requestChanges(candidateRule,draft,true,'page')).not.toBeNull()
})
