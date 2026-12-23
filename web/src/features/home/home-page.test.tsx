import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { HomePage } from './home-page'

function json(data: unknown) {
  return new Response(JSON.stringify(data), { headers: { 'Content-Type': 'application/json' } })
}

function renderPage() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={queryClient}><MemoryRouter><HomePage /></MemoryRouter></QueryClientProvider>)
}

describe('HomePage operational dashboard', () => {
  function summary(empty = false) {
    function series(length: number) {
      const step = (length === 24 ? 1 : 24) * 3600000
      return Array.from({ length }, (_, i) => ({
        start: new Date(i * step).toISOString(), end: new Date((i + 1) * step).toISOString(),
        records: i || empty ? 0 : 42, activeSources: 1, succeededRuns: 0, partialRuns: i || empty ? 0 : 1, failedRuns: 0,
      }))
    }
    const source = { collectorId: 'c1', name: '招标公告', host: 'example.org' }
    const counts = { total: empty ? 0 : 1, partial: empty ? 0 : 1, failed: 0 }
    return {
      generatedAt: '2026-01-01T07:34:00Z', collectorCount: 11, activeCollectorCount: 8,
      runs24h: counts, runs7d: counts, throughputSeries: { runs24h: series(24), runs7d: series(7) },
      verifiedRecordsTotal: 42, rulesVerified: true, pendingProposalsCount: 2, analyticsReady: true, analyticsRows: 56,
      incidentCount: 0, totalAttentionCount: 8, attention: [{ ...source, reason: 'partial' }],
      sourceHealth: empty ? [] : [{ ...source, status: 'partial', limitReached: true, recentStatuses: ['partial'], healthRate: 1, recentRecords: 42 }],
      dailySchedule: empty ? [] : [
        { ...source, state: 'completed', scheduledAt: '2026-01-01T07:00:00Z', recordsCount: 42 },
        { ...source, state: 'scheduled', scheduledAt: '2026-01-02T00:54:00Z', recordsCount: 0 },
      ],
    }
  }

  function respond(data: object) {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => json(url.endsWith('/runtime')
      ? { slots: { http: { used: 0, limit: 8 }, browser: { used: 1, limit: 2 } } } : data)))
  }

  beforeEach(() => respond(summary()))

  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('shows snapshot metrics, live slots and links without turning truncations into incidents', async () => {
    renderPage()
    expect(await screen.findByText('更新于 15:34')).toBeVisible()
    expect(screen.getByText('/ 11').parentElement).toHaveTextContent('8 / 11')
    expect(screen.getByText('规则 Ed25519 已验签')).toBeVisible()
    expect(screen.getByText('56 行')).toBeVisible()
    expect(screen.getByText('HTTP 0/8 · Browser 1/2')).toBeVisible()
    expect(screen.getByText('审核 →').closest('a')).toHaveAttribute('href', '/proposals')
    expect(screen.getByText('限额截断').closest('tr')?.querySelectorAll('i')).toHaveLength(14)
    expect(screen.getByText('100%')).toBeVisible()
    expect(screen.getByText('example.org').closest('a')).toHaveAttribute('href', '/collectors/c1')
    expect(screen.getByText('采得 42 条')).toBeVisible()
    expect(screen.getByText('17h 20m 后')).toBeVisible()
    expect(screen.queryByText(/个来源异常/)).toBeNull()
    expect(screen.getByRole('link', { name: '新建采集' })).toHaveAttribute('href', '/collectors/new')
  })

  it('uses Shanghai time for both ranges and shows exact counts on hover', async () => {
    renderPage()
    const chart = await screen.findByRole('group', { name: '采集吞吐与运行趋势' })
    expect(chart.querySelectorAll('linearGradient')).toHaveLength(1)
    expect(chart.querySelectorAll('.sample')).toHaveLength(24)
    fireEvent.mouseEnter(chart.querySelector('.sample')!)
    expect(screen.getByRole('tooltip')).toHaveTextContent('01/01 08:00 – 09:00 采得 42 条')
    fireEvent.click(screen.getByRole('button', { name: '7 天' }))
    expect(screen.getByRole('group', { name: '采集吞吐与运行趋势' }).querySelectorAll('.sample')).toHaveLength(7)
  })

  it('separates empty state and unverified rules from successful verification', async () => {
    respond({ ...summary(true), rulesVerified: false, analyticsReady: false })
    renderPage()
    expect(await screen.findByText('暂无运行')).toBeVisible()
    expect(screen.getByText('暂无活跃来源')).toBeVisible()
    expect(screen.getByText('暂无调度计划')).toBeVisible()
    expect(screen.getByText('待同步')).toBeVisible()
    expect(screen.queryByText(/Ed25519/)).toBeNull()
  })

  it('links a delivery incident directly to its source configuration', async () => {
    respond({ ...summary(), incidentCount: 1, attention: [{ collectorId: 'c1', reason: 'delivery_failed' }] })
    renderPage()
    expect(await screen.findByRole('link', { name: /1 个来源异常.*交付失败/ })).toHaveAttribute('href', '/collectors/c1?section=config')
  })

  it('does not report zero or healthy when the overview cannot load and offers retry', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({message:'Unavailable'}), {status:503})))
    renderPage()
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(screen.getByRole('button', {name:'刷新'})).toBeInTheDocument()
    expect(screen.queryByText('所有采集来源均已发布')).not.toBeInTheDocument()
    expect(screen.queryByText('运行正常')).not.toBeInTheDocument()
    expect(screen.queryByText('0 次运行 · 0 条拒绝')).not.toBeInTheDocument()
    expect(screen.queryByRole('img', { name: /成功/ })).not.toBeInTheDocument()
  })

  it('does not expose zero quality counts before overview data has loaded', () => {
    vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(() => {})))
    renderPage()
    expect(screen.queryByRole('img', { name: /成功/ })).not.toBeInTheDocument()
  })

})
