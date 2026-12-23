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
  await user.click(await screen.findByText(/Example/))
  expect(await screen.findByText('Timeout')).toBeInTheDocument()
  expect(screen.queryByRole('link')).toBeNull()
  await user.click(screen.getByRole('button',{name:'重试'}))
  expect(await screen.findByRole('link')).toHaveAttribute('href','/collectors/s?section=rule')
  expect(screen.queryByText('重试')).toBeNull()
  expect(fetch.mock.calls.map(([path]) => path)).toEqual(expect.arrayContaining(['/api/v1/intake-batches?page=1&limit=20','/api/v1/intake-batches/b']))
  expect(fetch).toHaveBeenCalledWith('/api/v1/intake-batches/b/retry-failed',expect.objectContaining({method:'POST',headers:expect.objectContaining({'Idempotency-Key':expect.stringMatching(/^.{16,128}$/)})}))
})

it('localizes proxy errors in both languages', () => {
  for (const key of ['PROXY_UNAVAILABLE','PROXY_NOT_FOUND'] as const) {
    expect(en.network[key]).toMatch(/proxy/i)
    expect(zh.network[key]).toContain('代理')
  }
})

it('only offers review for ready sources and scopes retries to the failed set', async () => {
  const statuses = ['created', 'exploring', 'ready_for_review', 'failed', 'failed', 'duplicate', 'invalid']
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({
    id: 'b', name: 'Import', counts: { total: 7, failed: 2, exploring: 1, readyForReview: 1 },
    items: statuses.map((status, index) => ({ id: String(index), collectorId: 'source-' + index, sourceUrl: 'https://example.org/' + index, status })),
  })))
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter initialEntries={['/collectors?batch=b']}><IntakeBatches /></MemoryRouter></QueryClientProvider>)
  expect(await screen.findByRole('link', { name: '去审核' })).toHaveAttribute('href', expect.stringContaining('/collectors/source-2?section=rule'))
  expect(screen.getAllByRole('link')).toHaveLength(1)
  expect(screen.getByText('探索中')).toBeVisible()
  expect(screen.getByRole('button', { name: '重试全部失败项' })).toBeVisible()
})
