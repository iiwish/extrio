import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { seedRuns } from '@/api/fixtures'
import { ItemsPage } from './items-page'

function json(data: unknown) {
  return new Response(JSON.stringify(data), { headers: { 'Content-Type': 'application/json' } })
}

function renderPage(initialUrl = '/') {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[initialUrl]}>
        <ItemsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('ItemsPage operational list', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ items: seedRuns[0].items, page: { nextCursor: null } })))
  })

  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
    delete (URL as unknown as { createObjectURL?: unknown }).createObjectURL
    delete (URL as unknown as { revokeObjectURL?: unknown }).revokeObjectURL
  })

  it('uses a filter-first toolbar and renders fixed-column rows instead of cards', async () => {
    renderPage()

    const toolbar = screen.getByRole('group', { name: '数据工具栏' })
    const list = await screen.findByLabelText('Item 列表')
    const rows = await within(list).findAllByRole('link')
    expect(screen.getByRole('heading', { name: '数据' })).toHaveClass('sr-only')
    expect(screen.queryByLabelText('数据概览')).not.toBeInTheDocument()
    expect(toolbar.compareDocumentPosition(list) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(within(toolbar).getByRole('combobox', { name: '按站点域名筛选' }).compareDocumentPosition(within(toolbar).getByRole('textbox', { name: '搜索 Item' })) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(within(list).getByText('变化 / Revision')).toBeInTheDocument()
    expect(rows[0]).toHaveClass('object-row')
    expect(rows[0]).not.toHaveClass('entity-card')
    const sourceContext = rows[0].querySelector('.object-primary small')?.textContent ?? ''
    expect(sourceContext.split(seedRuns[0].items[0].sourceHost)).toHaveLength(2)
  })

  it('loads the full text on demand and returns to the same list', async () => {
    const user = userEvent.setup()
    const item = { ...seedRuns[0].items[0], content: 'First paragraph' }
    const content = item.content + '\n' + 'Second paragraph'.repeat(100)
    vi.stubGlobal('fetch', vi.fn(async () => json({ ...item, content }))
      .mockResolvedValueOnce(json({ items: [item], page: { nextCursor: null } })))
    renderPage()
    await user.click(await screen.findByRole('button', { name: /正文视图/ }))
    const drawer = await screen.findByRole('dialog')
    await waitFor(() => expect(drawer.querySelector('p')?.textContent).toBe(content))
    await user.keyboard('{Escape}')
    expect(screen.getByText(item.content)).toBeVisible()
  })

  it('previews long plain notices without interpreting email addresses or literal tags', async () => {
    const content = '联系 <user@example.com>，禁用 <script> 标签。' + '文'.repeat(199_950)
    const items = seedRuns[0].items.map(item => ({ ...item, content }))
    vi.stubGlobal('fetch', vi.fn(async () => json({ items, page: { nextCursor: null } })))
    renderPage()
    const previews = await screen.findAllByText(content.slice(0, 120) + '…')
    expect(previews).toHaveLength(items.length)
    expect(document.querySelector('.item-list-row script')).toBeNull()
  })

  it('shows a bounded, inert preview without truncating stored text', async () => {
    const item = { ...seedRuns[0].items[0], content: '<script>unsafe()</script><p>采购范围</p><p>' + '设备'.repeat(100) + '</p>' }
    vi.stubGlobal('fetch', vi.fn(async () => json({ items: [item], page: { nextCursor: null } })))
    renderPage()
    const preview = await screen.findByText(/^采购范围 设备/)
    expect(preview).toHaveClass('item-body-preview')
    expect(preview.textContent).toHaveLength(121)
    expect(preview.textContent).toMatch(/…$/)
    expect(item.content).toContain('设备'.repeat(100))
  })

  it('searches the list while leaving source, collector, and decision filters available', async () => {
    const user = userEvent.setup()
    renderPage()

    const list = await screen.findByLabelText('Item 列表')
    const rows = await within(list).findAllByRole('link')
    const targetTitle = rows[0].querySelector('strong')?.textContent ?? ''
    await user.type(screen.getByRole('textbox', { name: '搜索 Item' }), targetTitle.slice(0, 5))

    expect(within(list).getAllByRole('link').length).toBeGreaterThanOrEqual(1)
    expect(screen.getByRole('combobox', { name: '按站点域名筛选' })).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: '按采集来源筛选' })).toBeInTheDocument()
    expect(screen.getByRole('group', { name: '质量决定筛选' })).toBeInTheDocument()
  })

  it.each(['CSV', 'DuckDB', 'Parquet'])('exports %s with the current filters', async (label) => {
    const user = userEvent.setup()
    URL.createObjectURL = vi.fn(() => 'blob:export-mock')
    URL.revokeObjectURL = vi.fn()
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://localhost')
      if (url.pathname === '/api/v1/items/export') {
        return new Response('entityKey,decision\n', { status: 200, headers: { 'Content-Type': 'text/csv' } })
      }
      return json({ items: seedRuns[0].items, page: { nextCursor: null } })
    }))
    renderPage('/items?collector=collector_shanghai_procurement&decision=accepted&source=example.com&q=KEY-2026&page=3&pageSize=20')

    await user.click(screen.getByRole('button', { name: '导出当前筛选的数据' }))
    await user.click(await screen.findByText('导出 ' + label))

    await waitFor(() => {
      const exportCall = vi.mocked(fetch).mock.calls.find(([input]) => String(input).includes('/items/export'))
      expect(exportCall).toBeTruthy()
    })
    const exportUrl = new URL(String(vi.mocked(fetch).mock.calls.find(([input]) => String(input).includes('/items/export'))?.[0]), 'http://localhost')
    expect(exportUrl.searchParams.get('format')).toBe(label.toLowerCase())
    expect(exportUrl.searchParams.get('collectorId')).toBe('collector_shanghai_procurement')
    expect(exportUrl.searchParams.get('decision')).toBe('accepted')
    expect(exportUrl.searchParams.get('q')).toBe('KEY-2026')
    expect(exportUrl.searchParams.get('sourceHost')).toBe('example.com')
    expect(exportUrl.searchParams.get('view')).toBe('entities')
    expect(exportUrl.searchParams.has('entityKey')).toBe(false)
    expect(exportUrl.searchParams.has('page')).toBe(false)
    expect(exportUrl.searchParams.has('limit')).toBe(false)
    expect(URL.createObjectURL).toHaveBeenCalledTimes(1)
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:export-mock')
  })

  it.each([
    ['EXPORT_TOO_LARGE', 400, 'JSONL', '导出数据量超过上限，请缩小筛选范围'],
    ['EXPORT_BUSY', 429, 'DuckDB', '快照导出繁忙，请稍后重试。'],
  ] as const)('maps %s to a localized export hint', async (code, status, format, hint) => {
    const user = userEvent.setup()
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://localhost')
      if (url.pathname === '/api/v1/items/export') {
        return new Response(JSON.stringify({ code, message: 'export failed', requestId: 'req_export_cap', retryable: status === 429 }), { status, headers: { 'Content-Type': 'application/json' } })
      }
      return json({ items: seedRuns[0].items, page: { nextCursor: null } })
    }))
    renderPage()

    await screen.findByLabelText('Item 列表')
    await user.click(screen.getByRole('button', { name: '导出当前筛选的数据' }))
    await user.click(await screen.findByText(`导出 ${format}`))

    expect(await screen.findByText(hint)).toBeInTheDocument()
  })

  it('replaces numbered pages and resets server searches to page one', async () => {
    const user = userEvent.setup()
    const original = seedRuns[0].items[0]
    const older = { ...original, id: 'older', entityKey: 'older-key', title: 'Older result' }
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://localhost')
      const page = Number(url.searchParams.get('page'))
      const next = page === 2 || url.searchParams.has('q')
      return json({ items: [next ? older : original], nextCursor: next ? null : 'next-page',
        page: { nextCursor: next ? null : 'next-page' }, total: url.searchParams.has('q') ? 1 : 51,
        pagination: { page, pageSize: 50, total: url.searchParams.has('q') ? 1 : 51, totalPages: url.searchParams.has('q') ? 1 : 2 },
        facets: { sourceHosts: ['old.example.com'], collectors: [{ id: 'old-source', name: 'Old source' }] } })
    }))
    renderPage()
    await screen.findByText(original.title)
    const scroll = screen.getByRole('region', { name: 'Item 列表' })
    scroll.scrollTop = 300
    expect(screen.getByRole('status')).toHaveTextContent('51 条记录')
    expect(scroll).not.toContainElement(screen.getByRole('navigation', { name: '列表分页' }))
    await user.click(screen.getByRole('button', { name: '下一页' }))
    expect(await screen.findByText('Older result')).toBeInTheDocument()
    expect(screen.queryByText(original.title)).not.toBeInTheDocument()
    expect(scroll.scrollTop).toBe(0)
    expect(screen.getByText('第 51–51 行，共 51 行')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '下一页' })).toBeDisabled()
    expect(screen.queryByRole('button', { name: '加载更多' })).not.toBeInTheDocument()
    await user.type(screen.getByRole('textbox', { name: '搜索 Item' }), 'Older')
    await waitFor(() => expect(screen.queryByText(original.title)).not.toBeInTheDocument())
    expect(scroll.scrollTop).toBe(0)
    const calls = vi.mocked(fetch).mock.calls.map(([input]) => new URL(String(input), 'http://localhost'))
    expect(calls.every(url => url.searchParams.get('view') === 'entities')).toBe(true)
    expect(calls.every(url => !url.searchParams.has('cursor'))).toBe(true)
    expect(calls.some(url => url.searchParams.get('page') === '2')).toBe(true)
    expect(calls.some(url => url.searchParams.get('q') === 'Older' && url.searchParams.get('page') === '1')).toBe(true)
  })

  it('restores URL pagination, refreshes in place, and resets the page when the size changes', async () => {
    const user = userEvent.setup()
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const params = new URL(String(input), 'http://localhost').searchParams
      const page = Number(params.get('page'))
      const pageSize = Number(params.get('limit'))
      return json({ items: seedRuns[0].items, page: { nextCursor: null }, total: 206,
        pagination: { page, pageSize, total: 206, totalPages: Math.ceil(206 / pageSize) } })
    }))
    renderPage('/items?page=3&pageSize=20')
    await screen.findByText('第 41–60 行，共 206 行')
    await user.click(screen.getByRole('button', { name: '刷新' }))
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
    expect(String(vi.mocked(fetch).mock.lastCall?.[0])).toContain('page=3')
    await user.selectOptions(screen.getByRole('combobox', { name: '每页行数' }), '100')
    await screen.findByText('第 1–100 行，共 206 行')
    const url = new URL(String(vi.mocked(fetch).mock.lastCall?.[0]), 'http://localhost')
    expect(url.searchParams.get('page')).toBe('1')
    expect(url.searchParams.get('limit')).toBe('100')
  })

  it('does not display the previous page as a failed destination page and retries that destination', async () => {
    const user = userEvent.setup()
    let failing = true
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const page = Number(new URL(String(input), 'http://localhost').searchParams.get('page'))
      if (page === 2 && failing) return new Response(JSON.stringify({ code: 'INTERNAL_ERROR', message: 'Page unavailable', retryable: true, requestId: 'page-error' }), { status: 503 })
      return json({ items: page === 1 ? seedRuns[0].items : [], page: { nextCursor: null }, total: 51,
        pagination: { page, pageSize: 50, total: 51, totalPages: 2 } })
    }))
    renderPage()
    await screen.findByText(seedRuns[0].items[0].title)
    await user.click(screen.getByRole('button', { name: '下一页' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Page unavailable')
    expect(screen.queryByText(seedRuns[0].items[0].title)).not.toBeInTheDocument()
    expect(screen.getByText('行数与页数待确认')).toBeInTheDocument()
    failing = false
    await user.click(screen.getByRole('button', { name: '重试' }))
    await screen.findByText('第 51–51 行，共 51 行')
    expect(String(vi.mocked(fetch).mock.lastCall?.[0])).toContain('page=2')
  })

  it('canonicalizes a page beyond the last page using the server response', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ items: seedRuns[0].items, page: { nextCursor: null }, total: 51,
      pagination: { page: 2, pageSize: 50, total: 51, totalPages: 2 } })))
    renderPage('/items?page=999')
    await screen.findByText('第 51–51 行，共 51 行')
    await waitFor(() => expect(String(vi.mocked(fetch).mock.lastCall?.[0])).toContain('page=2'))
    expect(screen.getByRole('spinbutton', { name: '当前页码' })).toHaveValue(2)
    expect(screen.getByRole('button', { name: '下一页' })).toBeDisabled()
    const item = await screen.findByRole('link', { name: new RegExp(seedRuns[0].items[0].title) })
    expect(item.getAttribute('href')).toContain('returnTo=%2Fitems%3Fpage%3D2')
  })

  it('shows a retryable error rather than an empty list on query failure', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ code: 'INTERNAL_ERROR', message: 'Query unavailable', requestId: 'req_test', retryable: true }), { status: 503 })))
    renderPage()
    expect(await screen.findByRole('alert')).toHaveTextContent('Query unavailable')
    expect(screen.getByRole('button', { name: '重试' })).toBeInTheDocument()
    expect(screen.queryByText('暂无匹配当前筛选与搜索的数据。')).not.toBeInTheDocument()
  })
})
