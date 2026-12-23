import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { seedCollectors, candidateRule } from '@/api/fixtures'
import { CollectorsPage } from './collectors-page'
import { CollectorRuleConfiguration } from './collector-rule-workspace'

const auth = vi.hoisted(() => ({ user: { role: 'engineer', id: 'qa' } }))
vi.mock('../auth/auth-gate', () => ({ useAuth: () => auth }))
afterEach(() => { cleanup(); vi.unstubAllGlobals(); auth.user.role = 'engineer' })

function mount(view: string) {
  const host = 'example.org'
  const fetcher = vi.fn(async (url: string, _init?: RequestInit) => {
    const path = url.split('?')[0]
    if (path.endsWith('/pause-schedules')) return Response.json({host, pausedCount: 2})
    if (path.endsWith('/resume-schedules')) return Response.json({host, resumedCount: 1, skippedAuthExpiredCount: 3})
    if (path.endsWith('/network-policy')) return Response.json({host, updatedCount: 5})
    if (path.endsWith('/proxy-pools')) return Response.json({items:[{id:'p',name:'Tunnel',mode:'tunnel',enabled:true}]})
    if (path.endsWith('/failure-clusters')) return Response.json({items:[{host,errorCode:'TIMEOUT',sampleRunId:'r1',sampleErrorMessage:'[redacted]',latestFailedAt:'2026-12-01T00:00:00Z',failureCount:3,affectedCollectorCount:2}]})
    if (path.endsWith('/sites')) return Response.json({items:[{host,health:'healthy',collectorCount:5,authenticatedCollectorCount:2,activeScheduleCount:2,pausedScheduleCount:4,egressSummary:'direct',recentRuns:9,successRate:1,rateLimitOverrideCount:0}],pagination:{page:1,total:1,totalPages:1}})
    return Response.json({items:[],total:0})
  })
  vi.stubGlobal('fetch', fetcher)
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter initialEntries={['/collectors?view='+view]}><CollectorsPage /></MemoryRouter></QueryClientProvider>)
  return fetcher
}

it('filters sites and reports actual schedule counts', async () => {
  const fetcher = mount('sites')
  expect(await screen.findByText('100%')).toBeVisible()
  fireEvent.change(screen.getByLabelText('健康状态'), {target:{value:'healthy'}})
  fireEvent.change(screen.getByLabelText('域名'), {target:{value:'example'}})
  await waitFor(() => expect(fetcher.mock.calls.at(-1)?.[0]).toMatch(/host=example.*health=healthy/))
  fireEvent.click(await screen.findByText('暂停'))
  expect(await screen.findByText(/已暂停 2 个调度/)).toBeVisible()
  fireEvent.click(screen.getByText('恢复'))
  expect(await screen.findByText(/已恢复 1 个调度，跳过登录过期 3 个/)).toBeVisible()
})

it('blocks pool routes for authenticated hosts and sends explicit clearing only', async () => {
  const fetcher = mount('sites')
  fireEvent.click(await screen.findByText('代理与限流'))
  expect(await screen.findByText(/Tunnel/)).toBeDisabled()
  expect(screen.getByText('批量应用')).toBeDisabled()
  fireEvent.click(screen.getByText('清除全部限流覆盖'))
  fireEvent.click(screen.getByText('应用并清除限流覆盖'))
  expect(await screen.findByText(/已更新 5 个来源/)).toBeVisible()
  expect(fetcher).toHaveBeenCalledWith(expect.stringMatching(/sites\/example.org\/network-policy$/),expect.objectContaining({method:'POST',body:'{"rateLimitOverride":null}'}))
})

it('keeps focus when entering a new rate after clearing overrides', async () => {
  mount('sites')
  fireEvent.click(await screen.findByText('代理与限流'))
  const rate = () => screen.getAllByRole('spinbutton').find(input => input.getAttribute('max') === '32')!
  fireEvent.change(rate(), { target: { value: '4' } })
  fireEvent.click(screen.getByText('清除全部限流覆盖'))
  expect(rate()).toHaveValue(null)
  rate().focus()
  fireEvent.change(rate(), { target: { value: '1' } })
  expect(rate()).toHaveFocus()
})

it('filters failure clusters, links to a sample and pauses the host', async () => {
  const fetcher = mount('clusters')
  expect(await screen.findByText('样本运行')).toHaveAttribute('href','/runs/r1')
  fireEvent.change(screen.getByLabelText('统计窗口'),{target:{value:'168'}})
  fireEvent.change(screen.getByLabelText('完整错误码'),{target:{value:'TIMEOUT'}})
  await waitFor(() => expect(fetcher.mock.calls.at(-1)?.[0]).toMatch(/windowHours=168.*errorCode=TIMEOUT/))
  fireEvent.click(await screen.findByText('暂停该站调度'))
  expect(await screen.findByText(/已暂停 2 个调度/)).toBeVisible()
})

it.each(['viewer','reviewer'])('avoids privileged API calls for %s', async role => {
  auth.user.role = role
  const fetcher = mount('sites')
  await waitFor(() => expect(fetcher).toHaveBeenCalled())
  expect(fetcher.mock.calls.some(([url]) => /sites|failure-clusters/.test(url))).toBe(false)
  expect(screen.queryByText('站点治理')).toBeNull()
})

it('shows request details for GET headers alone', () => {
  const candidate = structuredClone(candidateRule)
  const { list } = candidate.gatherSpec.collect
  list.request = { ...list.request, method:'GET', headers:{ Accept:'text/html' } }
  render(<CollectorRuleConfiguration collector={{...seedCollectors[0],candidate}} disabled rulePending={false} onSaveRule={vi.fn()} onRegenerate={vi.fn()} />)
  expect(screen.getByText(/text\/html/).closest('details')).toBeInTheDocument()
})

it('applies direct egress and rate overrides together', async () => {
  const fetcher = mount('sites')
  fireEvent.click(await screen.findByText('代理与限流'))
  const select = (await screen.findByText(/Tunnel/)).closest('select')!
  fireEvent.change(select, {target:{value:'0'}})
  fireEvent.change(screen.getAllByRole('spinbutton').find(input => input.getAttribute('max') === '32')!, {target:{value:'4'}})
  fireEvent.click(screen.getByText('批量应用'))
  expect(await screen.findByText(/已更新 5 个来源/)).toBeVisible()
  const request = fetcher.mock.calls.find(([url]) => url.endsWith('/network-policy'))
  expect(JSON.parse(String(request?.[1]?.body))).toEqual({egressPolicy:{mode:'direct'},rateLimitOverride:{maxConcurrency:4}})
})
