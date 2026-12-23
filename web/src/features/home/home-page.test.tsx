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
  beforeEach(() => {
    function window(hours: number, total: number) {
      const counts = { total, successful: total - 4, partial: 1, failed: 2 }
      const step = (hours === 24 ? 1 : 24) * 3600000
      return { ...counts, trend: Array.from({ length: hours }, (_, index) => ({
        start: new Date(index * step).toISOString(), end: new Date((index + 1) * step).toISOString(),
        ...(index ? { total: 0, successful: 0, partial: 0, failed: 0 } : counts),
      })) }
    }
    vi.stubGlobal('fetch', vi.fn(async () => json({
      generatedAt: new Date().toISOString(), collectorCount: 820, activeCollectorCount: 700, activeScheduleCount: 300,
      pausedScheduleCount: 90, trippedScheduleCount: 60, overdueScheduleCount: 25,
      runs24h: window(24, 2050), runs7d: window(7, 8000), totalAttentionCount: 122,
      attention: ['delivery_failed', 'overdue', 'consecutive_failures'].map((reason, i) => ({
        collectorId: 'c' + i, name: 'Source ' + i, host: 'example.org', reason, deliveryFailureCount: i ? 0 : 3,
      })),
    })))
  })

  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('uses the full aggregate even when the attention sample is shorter', async () => {
    renderPage()
    expect(await screen.findByText('700/820')).toBeVisible()
    expect(screen.getByText('122 个来源需要关注')).toBeVisible()
    expect(screen.getByText('启用调度 300 · 暂停 90')).toBeVisible()
    expect(screen.getByText('调度逾期 25 · 熔断 60')).toBeVisible()
    expect(screen.getByText('交付失败 3 笔').closest('a')).toHaveAttribute('href', '/collectors/c0?section=config')
    expect(screen.getByText('连败熔断')).toBeVisible()
    expect(screen.getByText('调度逾期')).toBeVisible()
    expect(screen.getByRole('link', { name: '新建采集' })).toHaveAttribute('href', '/collectors/new')
    expect(vi.mocked(fetch).mock.calls.map(([url]) => String(url))).toEqual([expect.stringMatching(/overview\/summary\?limit=50$/)])
  })

  it('switches between hourly and daily UTC buckets while preserving the KPIs', async () => {
    renderPage()
    const day = await screen.findByRole('group', { name: /最近 24 小时 2050 次运行/ })
    expect(day.querySelectorAll('.overview-chart-point')).toHaveLength(24)
    expect(screen.getByRole('img', { name: '2046 成功，1 部分成功，2 失败' })).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: '最近 7 天' }))
    expect(screen.getByRole('group', { name: /最近 7 天 8000 次运行/ }).querySelectorAll('.overview-chart-point')).toHaveLength(7)
    expect(screen.getByText('2050')).toBeVisible()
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
