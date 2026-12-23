import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { seedAiRuns } from '@/api/fixtures'
import { AiRunPage } from './ai-run-page'

function renderPage(search = '') {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[`/ai-runs/${seedAiRuns[0].id}${search}`]}>
        <Routes><Route path="/ai-runs/:aiRunId" element={<AiRunPage />} /></Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('AiRunPage', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(seedAiRuns[0]), { headers: { 'Content-Type': 'application/json' } })))
  })

  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('leads with the source and review outcome while keeping technical ids collapsed', async () => {
    renderPage()

    expect(await screen.findByRole('heading', { name: 'https://www.zfcg.sh.gov.cn' })).toBeInTheDocument()
    expect(screen.getByText('候选规则等待审核')).toBeInTheDocument()
    expect(screen.getByLabelText('AI 任务摘要')).toHaveClass('detail-panel')
    expect(screen.getByRole('heading', { name: '产出与审核' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /审核候选规则/ })).toBeInTheDocument()
    expect(screen.queryByText(seedAiRuns[0].operationId)).not.toBeInTheDocument()
  })

  it('opens a deep link and keeps the selected tab in the review return URL', async () => {
    renderPage('?tab=process')
    expect(await screen.findByRole('tab', { name: '执行过程', selected: true })).toBeVisible()
    await userEvent.click(screen.getByRole('tab', { name: /模型调用/ }))
    const link = screen.getByRole('link', { name: /审核候选规则/ })
    expect(new URL(link.getAttribute('href')!, 'http://localhost').searchParams.get('returnTo')).toBe(`/ai-runs/${seedAiRuns[0].id}?tab=models`)
    expect(screen.queryByLabelText('AI 任务摘要')).not.toBeInTheDocument()
  })

  it('shows model usage metadata without exposing prompts or response bodies', async () => {
    const user = userEvent.setup()
    renderPage()
    await screen.findByText('候选规则等待审核')
    await user.click(screen.getByRole('tab', { name: /模型调用/ }))

    expect(screen.getByText('页面结构发现')).toBeInTheDocument()
    expect(screen.getByText('规则编译')).toBeInTheDocument()
    expect(screen.getByText('不保存原始提示词与响应正文', { exact: false })).toBeInTheDocument()
  })

  it('shows bounded operator guidance and structured activity instead of a chat transcript', async () => {
    const user = userEvent.setup()
    renderPage()
    await screen.findByText('候选规则等待审核')
    await user.click(screen.getByRole('tab', { name: '执行过程' }))

    expect(screen.getByText('本次操作指引')).toBeInTheDocument()
    expect(screen.getByText('优先识别公告标题、发布日期和每行的详情入口。')).toBeInTheDocument()
    expect(screen.getByText('AI 分析页面结构')).toBeInTheDocument()
    expect(screen.getByText('识别分页与详情链接')).toBeInTheDocument()
    expect(screen.getByText('验证候选规则')).toBeInTheDocument()
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
  })

  it('retains a deleted-source candidate as history without an actionable review link', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ ...seedAiRuns[0], collectorDeleted: true }), { headers: { 'Content-Type': 'application/json' } })))
    renderPage()
    expect(await screen.findByText('来源已删除')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /审核候选规则|查看采集来源/ })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('tab', { name: /模型调用/ }))
    expect(screen.getByText('规则编译')).toBeInTheDocument()
  })
})
