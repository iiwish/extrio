import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { IntakeBatches } from './intake-batches'
import en from '@/i18n/locales/en/settings.json'
import zh from '@/i18n/locales/zh/settings.json'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

it('lists, opens and retries failed sources with an idempotent POST', async () => {
  const counts = {total:1,created:0,exploring:0,failed:1,duplicate:0,invalid:0,readyForReview:0}
  const batch = {id:'b',name:'Example',createdAt:'2026-09-09',counts,items:[{id:'i',collectorId:'s',sourceUrl:'https://example.org',status:'failed',errorMessage:'Timeout'}]}
  let failed = true
  const fetch = vi.fn(async (path:string, init:RequestInit) => {
    if (init.method === 'POST') failed = false
    return Response.json(path.includes('?') ? {items:[batch],pagination:{totalPages:1}} : failed ? batch :
      {...batch,counts:{...counts,failed:0,readyForReview:1},items:[{...batch.items[0],status:'ready_for_review',errorMessage:null}]})
  })
  vi.stubGlobal('fetch',fetch)
  const user = userEvent.setup()
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><IntakeBatches /></MemoryRouter></QueryClientProvider>)
  await user.click(screen.getByRole('button',{name:'批量探索'}))
  await user.click(await screen.findByText(/Example/))
  expect(await screen.findByText('Timeout')).toBeInTheDocument()
  expect(screen.getByRole('link')).toHaveAttribute('href','/collectors/s?section=rule')
  await user.click(screen.getByRole('button',{name:'重跑失败项'}))
  await screen.findByText('待审核')
  expect(screen.queryByText('重跑失败项')).toBeNull()
  expect(fetch.mock.calls.map(([path]) => path)).toEqual(expect.arrayContaining(['/api/v1/intake-batches?page=1&limit=20','/api/v1/intake-batches/b']))
  expect(fetch).toHaveBeenCalledWith('/api/v1/intake-batches/b/retry-failed',expect.objectContaining({method:'POST',headers:expect.objectContaining({'Idempotency-Key':expect.stringMatching(/^.{16,128}$/)})}))
})

it('localizes proxy errors in both languages', () => {
  for (const key of ['PROXY_UNAVAILABLE','PROXY_NOT_FOUND'] as const) {
    expect(en.network[key]).toMatch(/proxy/i)
    expect(zh.network[key]).toContain('代理')
  }
})
