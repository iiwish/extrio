import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Outlet, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { seedCollectors } from '@/api/fixtures'
import type { DeliveryAttempt, DeliverySummary, Sink, SinkInput, SinkUpdateInput } from '@/api/types'
import { CollectorPage } from './collector-page'

const collectorId = 'collector_beijing_tender'

const auth = vi.hoisted(() => ({ role: 'administrator' }))
vi.mock('@/features/auth/auth-gate', () => ({ useAuth: () => ({ user: auth }) }))

const seedSinks: Sink[] = [{
  id: 'sink_beijing_webhook',
  collectorId,
  type: 'webhook',
  url: 'https://hooks.example.com/extrio/beijing',
  enabled: true,
  version: 1,
  credentialConfigured: true,
  createdAt: '2026-08-30T02:00:00.000Z',
  updatedAt: '2026-08-30T02:00:00.000Z',
}]

const seedDeliveries: DeliverySummary[] = [
  {
    id: 'delivery_beijing_0902_a',
    collectorId,
    sinkId: 'sink_beijing_webhook',
    sinkVersionId: 'sink_beijing_webhook#v1',
    itemEventId: 'evt_20260902_0007',
    status: 'delivered',
    attemptCount: 2,
    nextAttemptAt: null,
    leaseUntil: null,
    lastStatusCode: 200,
    lastError: null,
    redeliveryCount: 0,
    createdAt: '2026-09-02T09:12:00.000Z',
    updatedAt: '2026-09-02T09:12:41.000Z',
    latestAttempt: {
      id: 'attempt_beijing_0902_a_2',
      deliveryId: 'delivery_beijing_0902_a',
      attemptNo: 2,
      startedAt: '2026-09-02T09:12:39.000Z',
      finishedAt: '2026-09-02T09:12:41.000Z',
      statusCode: 200,
      error: null,
    },
  },
  {
    id: 'delivery_beijing_0902_b',
    collectorId,
    sinkId: 'sink_beijing_webhook',
    sinkVersionId: 'sink_beijing_webhook#v1',
    itemEventId: 'evt_20260902_0011',
    status: 'failed',
    attemptCount: 1,
    nextAttemptAt: '2026-09-03T02:30:00.000Z',
    leaseUntil: null,
    lastStatusCode: 502,
    lastError: 'upstream connect error',
    redeliveryCount: 0,
    createdAt: '2026-09-02T11:40:00.000Z',
    updatedAt: '2026-09-02T11:40:18.000Z',
    latestAttempt: {
      id: 'attempt_beijing_0902_b_1',
      deliveryId: 'delivery_beijing_0902_b',
      attemptNo: 1,
      startedAt: '2026-09-02T11:40:16.000Z',
      finishedAt: '2026-09-02T11:40:18.000Z',
      statusCode: 502,
      error: 'upstream connect error',
    },
  },
  {
    id: 'delivery_beijing_0901_c',
    collectorId,
    sinkId: 'sink_beijing_webhook',
    sinkVersionId: 'sink_beijing_webhook#v1',
    itemEventId: 'evt_20260901_0003',
    status: 'dead_lettered',
    attemptCount: 3,
    nextAttemptAt: null,
    leaseUntil: null,
    lastStatusCode: null,
    lastError: 'ECONNREFUSED 203.0.113.9:443',
    redeliveryCount: 1,
    createdAt: '2026-09-01T15:02:00.000Z',
    updatedAt: '2026-09-01T15:33:52.000Z',
    latestAttempt: {
      id: 'attempt_beijing_0901_c_3',
      deliveryId: 'delivery_beijing_0901_c',
      attemptNo: 3,
      startedAt: '2026-09-01T15:33:50.000Z',
      finishedAt: '2026-09-01T15:33:52.000Z',
      statusCode: null,
      error: 'ECONNREFUSED 203.0.113.9:443',
    },
  },
]

const attemptsByDelivery: Record<string, DeliveryAttempt[]> = {
  delivery_beijing_0901_c: [
    { id: 'attempt_beijing_0901_c_1', deliveryId: 'delivery_beijing_0901_c', attemptNo: 1, startedAt: '2026-09-01T15:02:01.000Z', finishedAt: '2026-09-01T15:02:44.000Z', statusCode: null, error: 'ECONNREFUSED 203.0.113.9:443' },
    { id: 'attempt_beijing_0901_c_2', deliveryId: 'delivery_beijing_0901_c', attemptNo: 2, startedAt: '2026-09-01T15:14:01.000Z', finishedAt: '2026-09-01T15:14:43.000Z', statusCode: null, error: 'ECONNREFUSED 203.0.113.9:443' },
    { id: 'attempt_beijing_0901_c_3', deliveryId: 'delivery_beijing_0901_c', attemptNo: 3, startedAt: '2026-09-01T15:33:50.000Z', finishedAt: '2026-09-01T15:33:52.000Z', statusCode: null, error: 'ECONNREFUSED 203.0.113.9:443' },
  ],
}

function json(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } })
}

let commandCalls: Array<{ path: string; method: string; body?: unknown; headers?: Record<string, string> }>

function stubApi(options: { invalidSink?: boolean; bound?: boolean; conflict?: boolean; emptyTargets?: boolean; initiallyEmpty?: boolean; kind?: Sink['type']; event?: string } = {}) {
  const sinks = structuredClone(seedSinks)
  const deliveries = structuredClone(seedDeliveries)
  if (options.kind) sinks[0].type = options.kind
  if (options.bound) Object.assign(sinks[0], { deliveryTargetId: 'postgres', tableName: 'orders', url: 'orders' })
  if (options.event) deliveries[2].itemEventId = options.event
  commandCalls = []
  let deliveryReads = 0
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://localhost')
    const path = url.pathname
    const method = init?.method ?? 'GET'
    const headers = (init?.headers ?? {}) as Record<string, string>
    if (path === `/api/v1/collectors/${collectorId}`) return json(seedCollectors[0])
    if (path === '/api/v1/delivery-targets') return json({ items: options.emptyTargets ? [] : [
      { id: 'postgres', kind: 'postgres', name: 'Warehouse', enabled: true },
      { id: 'off', kind: 'postgres', name: 'Off', enabled: false },
      { id: 'mysql', kind: 'mysql', name: 'Archive', enabled: true },
    ] })
    if (path === '/api/v1/ai-runs') return json({ items: [], page: { nextCursor: null } })
    if (path.endsWith('/sinks') && method === 'GET') return json({ items: sinks, page: { nextCursor: null } })
    if (path.endsWith('/sinks') && method === 'POST') {
      const body = JSON.parse(String(init?.body)) as SinkInput
      commandCalls.push({ path, method, body, headers })
      if (options.conflict) return json({ code: 'IDEMPOTENCY_KEY_REUSED', message: '请求冲突', retryable: false }, 409)
      if (options.invalidSink) return json({ code: 'INVALID_URL', message: 'invalid webhook url', requestId: 'req_sink_url', retryable: false }, 400)
      const sink: Sink = {
        id: `sink_created_${sinks.length}`,
        collectorId,
        type: body.type ?? 'webhook',
        url: body.url ?? body.tableName!,
        enabled: body.enabled ?? true,
        version: 1,
        credentialConfigured: Boolean(body.secret?.trim()),
        createdAt: '2026-09-03T01:00:00.000Z',
        updatedAt: '2026-09-03T01:00:00.000Z',
      }
      sinks.push(sink)
      return json(sink, 201)
    }
    if (path.includes('/sinks/') && method === 'PUT') {
      const body = JSON.parse(String(init?.body)) as SinkUpdateInput
      commandCalls.push({ path, method, body, headers })
      const sink = sinks[0]
      if (body.url) sink.url = body.url
      if (body.enabled !== undefined) sink.enabled = body.enabled
      if (body.secret !== undefined) sink.credentialConfigured = body.secret.trim().length > 0
      sink.version += 1
      return json(sink)
    }
    if (path.endsWith('/deliveries')) return json({ items: options.initiallyEmpty && deliveryReads++ === 0 ? [] : deliveries, page: { nextCursor: null } })
    if (path.endsWith('/redeliver')) {
      commandCalls.push({ path, method, headers })
      const delivery = deliveries.find((row) => path.includes(row.id))
      if (!delivery) return json({ code: 'DELIVERY_NOT_FOUND', message: 'missing', requestId: 'req_delivery', retryable: false }, 404)
      delivery.status = 'pending'
      delivery.redeliveryCount += 1
      return json(delivery)
    }
    if (path.startsWith('/api/v1/deliveries/')) {
      const id = path.split('/').at(-1) ?? ''
      const delivery = deliveries.find((row) => row.id === id)
      if (!delivery) return json({ code: 'DELIVERY_NOT_FOUND', message: 'missing', requestId: 'req_delivery', retryable: false }, 404)
      const { latestAttempt: _latestAttempt, ...rest } = delivery
      return json({ ...rest, attempts: attemptsByDelivery[id] ?? [] })
    }
    return json({ message: 'not found' }, 404)
  }))
}

function renderCollectorPage() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[`/collectors/${collectorId}`]}>
        <Routes>
          <Route element={<Outlet context={{ setTopbarBackTarget: vi.fn() }} />}>
            <Route path="/collectors/:collectorId" element={<CollectorPage />} />
          </Route>
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

async function openDeliveryTab(user: ReturnType<typeof userEvent.setup>) {
  await screen.findByText('北京市公共资源交易标讯')
  await user.click(screen.getByRole('tab', { name: '交付' }))
  await screen.findByLabelText('投递目标配置')
}

describe('Collector output loop surfaces', () => {
  beforeEach(() => {
    class ResizeObserverStub {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
    vi.stubGlobal('ResizeObserver', ResizeObserverStub)
    auth.role = 'administrator'
    stubApi()
  })

  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('refreshes an initially empty delivery log when background delivery completes', async () => {
    stubApi({initiallyEmpty: true})
    renderCollectorPage()
    await openDeliveryTab(userEvent.setup())
    const panel = screen.getByLabelText('投递记录列表')
    expect(within(panel).getByText('暂无投递记录。发送测试推送或等待新数据触发。')).toBeInTheDocument()
    expect(await within(panel).findByText('已送达', {}, {timeout: 7000})).toBeInTheDocument()
  }, 10000)

  it('renders webhook sinks and the delivery log inside the delivery tab', async () => {
    const user = userEvent.setup()
    renderCollectorPage()
    await openDeliveryTab(user)

    const webhookPanel = screen.getByLabelText('投递目标配置')
    expect(within(webhookPanel).getByText('https://hooks.example.com/extrio/beijing')).toBeInTheDocument()
    expect(within(webhookPanel).getByText('已启用')).toBeInTheDocument()
    expect(within(webhookPanel).getByText('v1')).toBeInTheDocument()
    expect(within(webhookPanel).getByText('密钥已配置')).toBeInTheDocument()
    expect(within(webhookPanel).getByRole('button', { name: '向 https://hooks.example.com/extrio/beijing 发送测试推送' })).toBeInTheDocument()

    const deliveryPanel = screen.getByLabelText('投递记录列表')
    expect(within(deliveryPanel).getByText('已送达')).toBeInTheDocument()
    expect(within(deliveryPanel).getByText('失败待重试')).toBeInTheDocument()
    expect(within(deliveryPanel).getByText('死信')).toBeInTheDocument()
    expect(within(deliveryPanel).getByText(/502 · upstream connect error/)).toBeInTheDocument()
    expect(within(deliveryPanel).getByRole('button', { name: `重新投递 delivery_beijing_0901_c` })).toBeInTheDocument()
  })

  it('creates a webhook sink with the typed URL and skips empty secrets', async () => {
    const user = userEvent.setup()
    renderCollectorPage()
    await openDeliveryTab(user)

    await user.click(screen.getByRole('button', { name: '添加投递目标' }))
    await user.type(screen.getByLabelText('Webhook 地址'), 'https://hooks.example.com/extrio/new')
    await user.click(screen.getByRole('button', { name: '保存' }))

    await waitFor(() => expect(commandCalls).toHaveLength(1))
    const call = commandCalls[0]
    expect(call.method).toBe('POST')
    expect(call.headers?.['Idempotency-Key']).toBeTruthy()
    expect(call.body).toEqual({ type: 'webhook', url: 'https://hooks.example.com/extrio/new', enabled: true })
    expect(Object.keys(call.body as SinkInput)).not.toContain('secret')
    expect(await screen.findByText('https://hooks.example.com/extrio/new')).toBeInTheDocument()
  })

  it.each(['postgres', 'mysql'])('binds an enabled %s target as engineer without inline credentials', async kind => {
    auth.role = 'engineer'
    const user = userEvent.setup()
    renderCollectorPage()
    await openDeliveryTab(user)
    await user.click(screen.getByText('添加投递目标'))
    await user.selectOptions(screen.getByLabelText('目标类型'), kind + '_sink')
    const select = screen.getByRole('combobox', { name: '业务库目标' })
    await waitFor(() => expect(within(select).getAllByRole('option')).toHaveLength(2))
    expect(screen.queryByText('使用内联连接串')).toBeNull()
    await user.selectOptions(select, kind)
    await user.type(screen.getByLabelText('目标表名'), 'Orders')
    await user.click(screen.getByText('保存'))
    await waitFor(() => expect(commandCalls[0]?.body).toEqual({
      type: kind + '_sink', deliveryTargetId: kind, tableName: 'Orders', enabled: true,
      ...(kind === 'postgres' ? { schemaName: '' } : {}),
    }))
    expect(commandCalls[0].headers?.['Idempotency-Key']).toBeTruthy()
  })

  it('permits engineer edits to bindings but blocks storage tests and deletion', async () => {
    auth.role = 'engineer'
    stubApi({ kind: 'postgres_sink', bound: true })
    const user = userEvent.setup()
    renderCollectorPage()
    await openDeliveryTab(user)
    expect(screen.getByRole('button', { name: /测试.*orders|orders.*测试/ })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: 'orders 的操作' }))
    expect(screen.queryByRole('menuitem', { name: '删除' })).toBeNull()
    await user.click(await screen.findByRole('menuitem', { name: '编辑' }))
    await user.type(screen.getByLabelText('目标表名'), '_2')
    await user.click(screen.getByText('保存'))
    await waitFor(() => expect(commandCalls[0]).toMatchObject({ method: 'PUT', body: {
      tableName: 'orders_2', deliveryTargetId: 'postgres', enabled: true, schemaName: '',
    } }))
  })

  it('links empty targets to settings and surfaces binding conflicts', async () => {
    stubApi({ emptyTargets: true })
    const user = userEvent.setup()
    renderCollectorPage()
    await openDeliveryTab(user)
    await user.click(screen.getByText('添加投递目标'))
    await user.selectOptions(screen.getByLabelText('目标类型'), 'mysql_sink')
    expect(await screen.findByText('设置 → 数据交付目标')).toHaveAttribute('href', '/settings?tab=destinations')
    expect(screen.getByText('保存')).toBeDisabled()
    stubApi({ conflict: true })
    await user.selectOptions(screen.getByLabelText('目标类型'), 'webhook')
    await user.selectOptions(screen.getByLabelText('目标类型'), 'mysql_sink')
    await screen.findByRole('option', { name: /Archive/ })
    await user.selectOptions(screen.getByRole('combobox', { name: '业务库目标' }), 'mysql')
    await user.type(screen.getByLabelText('目标表名'), 'Orders')
    await user.click(screen.getByText('保存'))
    expect(await screen.findByText(/保存失败：请求冲突/)).toBeVisible()
  })

  it('masks remote credentials and clears them when switching target types', async () => {
    const user = userEvent.setup()
    renderCollectorPage()
    await openDeliveryTab(user)
    await user.click(screen.getByRole('button', { name: '添加投递目标' }))
    const kind = screen.getByRole('combobox', { name: '目标类型' })
    await user.selectOptions(kind, 'postgres_sink')
    await user.click(screen.getByRole('checkbox', { name: '使用内联连接串' }))
    const secret = screen.getByLabelText('PostgreSQL 连接串')
    expect(secret).toHaveAttribute('type', 'password')
    await user.type(secret, 'postgresql://fixture')
    await user.selectOptions(kind, 'parquet_directory_sink')
    expect(screen.queryByLabelText('PostgreSQL 连接串')).toBeNull()
    await user.type(screen.getByLabelText('存储目标'), 'warehouse/items')
    await user.click(screen.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(commandCalls[0]?.body).toEqual({ type: 'parquet_directory_sink', url: 'warehouse/items', enabled: true }))
    expect(await screen.findByText('warehouse/items')).toBeInTheDocument()
  })

  it('maps INVALID_URL failures to the scoped webhook hint', async () => {
    stubApi({ invalidSink: true })
    const user = userEvent.setup()
    renderCollectorPage()
    await openDeliveryTab(user)

    await user.click(screen.getByRole('button', { name: '添加投递目标' }))
    await user.type(screen.getByLabelText('Webhook 地址'), 'https://user:pass@example.com/hook')
    await user.click(screen.getByRole('button', { name: '保存' }))

    expect(await screen.findByText('保存失败：Webhook 地址必须是有效的 HTTP(S) 地址且不能内嵌凭据')).toBeInTheDocument()
  })

  it('keeps the stored secret when editing and only sends the secret when retyped', async () => {
    const user = userEvent.setup()
    renderCollectorPage()
    await openDeliveryTab(user)

    await user.click(screen.getByRole('button', { name: 'https://hooks.example.com/extrio/beijing 的操作' }))
    await user.click(await screen.findByRole('menuitem', { name: '编辑' }))
    expect(screen.getByLabelText('签名密钥')).toHaveAttribute('placeholder', '留空表示保留现有密钥')

    await user.type(screen.getByLabelText('签名密钥'), 'rotated-secret')
    await user.click(screen.getByRole('button', { name: '保存' }))

    await waitFor(() => expect(commandCalls).toHaveLength(1))
    expect(commandCalls[0].method).toBe('PUT')
    expect(commandCalls[0].body).toEqual({ url: 'https://hooks.example.com/extrio/beijing', enabled: true, secret: 'rotated-secret' })
  })

  it.each([
    ['engineer', 'parquet_directory_sink', 'test_1', true],
    ['engineer', 'webhook', 'run:run_1', true],
    ['engineer', 'webhook', 'evt_1', false],
    ['administrator', 'postgres_sink', 'run:run_1', false],
  ] as const)('checks %s redelivery permissions for %s and %s', async (role, kind, event, disabled) => {
    auth.role = role
    stubApi({ kind, event })
    renderCollectorPage()
    await openDeliveryTab(userEvent.setup())
    await within(screen.getByLabelText('投递目标配置')).findByText(seedSinks[0].url)
    const button = await screen.findByRole('button', { name: '重新投递 delivery_beijing_0901_c' })
    if (disabled) expect(button).toBeDisabled()
    else expect(button).toBeEnabled()
  })

  it('sends only enabled when disabling an unchanged storage target', async () => {
    stubApi({ kind: 'parquet_directory_sink' })
    const user = userEvent.setup()
    renderCollectorPage()
    await openDeliveryTab(user)
    await user.click(await screen.findByRole('button', { name: `${seedSinks[0].url} 的操作` }))
    await user.click(await screen.findByRole('menuitem', { name: '编辑' }))
    await user.click(screen.getByRole('checkbox', { name: '启用推送' }))
    await user.click(screen.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(commandCalls[0]?.body).toEqual({ enabled: false }))
  })

  it('redelivers a dead-lettered delivery and refreshes its status', async () => {
    const user = userEvent.setup()
    renderCollectorPage()
    await openDeliveryTab(user)

    await user.click(screen.getByRole('button', { name: `重新投递 delivery_beijing_0901_c` }))

    await waitFor(() => expect(commandCalls.some((call) => call.path.endsWith('/redeliver'))).toBe(true))
    await waitFor(() => {
      const refetches = vi.mocked(fetch).mock.calls.filter(([input]) => String(input).endsWith('/deliveries'))
      expect(refetches.length).toBeGreaterThanOrEqual(2)
    })
    expect(await within(screen.getByLabelText('投递记录列表')).findByText('待投递')).toBeInTheDocument()
  })

  it('expands a delivery row to show the full attempt history', async () => {
    const user = userEvent.setup()
    renderCollectorPage()
    await openDeliveryTab(user)

    await user.click(screen.getByRole('button', { name: '查看投递 delivery_beijing_0901_c 的尝试历史' }))

    expect(await screen.findByText('投递尝试历史')).toBeInTheDocument()
    expect(screen.getByText('第 1 次')).toBeInTheDocument()
    expect(screen.getByText('第 3 次')).toBeInTheDocument()
    expect(screen.getAllByText('ECONNREFUSED 203.0.113.9:443').length).toBeGreaterThan(0)
  })
})
