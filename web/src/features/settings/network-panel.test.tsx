import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api, ApiRequestError } from '@/api/client'
import type { AuthUser, CollectorDetail, ProxyEndpoint, ProxyPool, UpdateCollectorInput } from '@/api/types'
import { AuthGate } from '../auth/auth-gate'
import { SourceNetwork } from '../collectors/source-network'
import { SettingsPage } from './settings-page'

const node: ProxyEndpoint = {
  id: 'node', poolId: 'pool', scheme: 'https', host: 'proxy.example.org', port: 443, hasAuth: true, state: 'healthy',
  regionTag: null, cooldownUntil: null, consecutiveTransportErrors: 0, lastCheckedAt: null, lastErrorCode: null, createdAt: '', updatedAt: '',
}
const pool: ProxyPool = {
  id: 'pool', name: 'East', mode: 'static_pool', enabled: true, defaultRpsPerEgress: 2, maxConcurrencyPerEgress: 2,
  stickyTtlSeconds: 300, endpoints: [node], createdAt: '', updatedAt: '',
}
const settings = { httpSlots: 8, browserSlots: 2, aiSlots: 2, defaultHostMaxConcurrency: 4, defaultHostMaxRps: 4 }
beforeEach(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  vi.spyOn(api, 'networkSettings').mockResolvedValue(settings)
  vi.spyOn(api, 'proxyPools').mockResolvedValue([pool])
  vi.spyOn(api, 'runtime').mockImplementation(() => new Promise(() => {}))
  vi.spyOn(api, 'platformSettings').mockResolvedValue({ allowAnonymousHttp: true, updatedAt: null, updatedBy: null })
})
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

function mount(role: AuthUser['role'] = 'administrator') {
  vi.spyOn(api, 'authState').mockResolvedValue({ authEnabled: true, authenticated: true, setupRequired: false,
    user: { id: role, username: role, displayName: role, role } })
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter initialEntries={['/settings?tab=network']}>
    <AuthGate><SettingsPage /></AuthGate>
  </MemoryRouter></QueryClientProvider>)
}
it.each(['viewer', 'reviewer'] as const)('blocks deep links for %s', async role => {
  mount(role)
  expect(await screen.findByRole('tab', { name: '运行诊断' })).toHaveAttribute('aria-selected', 'true')
  expect(screen.queryByRole('tab', { name: '代理与并发' })).toBeNull()
  expect(api.proxyPools).not.toHaveBeenCalled()
  expect(api.networkSettings).not.toHaveBeenCalled()
})
it('keeps engineers read-only', async () => {
  mount('engineer')
  expect(await screen.findByText('East')).toBeVisible()
  expect(screen.getByLabelText('HTTP 槽位')).toBeDisabled()
  expect(screen.queryByText('测试连通性')).toBeNull()
  expect(screen.queryByText('新建代理池')).toBeNull()
})
it('shows capacity errors and sends the complete network configuration', async () => {
  const save = vi.spyOn(api, 'saveNetwork').mockRejectedValue(new ApiRequestError({ code: 'NETWORK_DATABASE_CAPACITY', message: 'capacity', requestId: 'qa', retryable: false }))
  mount()
  fireEvent.change(await screen.findByLabelText('HTTP 槽位'), { target: { value: '10' } })
  fireEvent.click(screen.getByText('保存'))
  expect(await screen.findByRole('alert')).toHaveTextContent('NETWORK_DATABASE_CAPACITY')
  expect(save).toHaveBeenCalledWith({ ...settings, httpSlots: 10 })
})
it('creates, edits, tests and removes pools and endpoints without reading back secrets', async () => {
  const savePool = vi.spyOn(api, 'savePool').mockResolvedValue(pool)
  const saveNode = vi.spyOn(api, 'saveEndpoint').mockResolvedValue(node)
  const removePool = vi.spyOn(api, 'deletePool').mockResolvedValue()
  const removeNode = vi.spyOn(api, 'deleteEndpoint').mockResolvedValue()
  vi.spyOn(api, 'testEndpoint').mockResolvedValue({ ...node, state: 'degraded', lastErrorCode: 'PROXY_CONNECT_FAILED' })
  const user = userEvent.setup()
  mount()
  await screen.findByText('East')
  const click = (name: string) => user.click(screen.getByRole('button', { name }))
  async function submit(name = '保存') {
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  }
  await click('新建代理池')
  await user.type(screen.getByLabelText('池名称'), 'West')
  await submit()
  expect(savePool).toHaveBeenCalledWith(expect.objectContaining({ name: 'West' }), undefined)
  await click('编辑代理池')
  await submit()
  expect(savePool).toHaveBeenCalledWith(expect.objectContaining({ name: 'East' }), pool.id)
  await click('添加节点')
  await user.type(screen.getByLabelText('主机'), 'qa.example.org')
  await user.type(screen.getByLabelText('端口'), '8080')
  await submit()
  expect(saveNode).toHaveBeenCalledWith(pool.id, expect.objectContaining({ port: 8080 }), undefined)
  await click('编辑节点')
  expect(screen.queryByLabelText('密码')).toBeNull()
  await user.type(screen.getByLabelText('主机'), 'x')
  await user.click(within(screen.getByRole('dialog')).getByText('保存'))
  expect(saveNode).toHaveBeenCalledTimes(1)
  await user.type(screen.getByLabelText('用户名'), 'test')
  await user.type(screen.getByLabelText('密码'), 'sample')
  saveNode.mockRejectedValueOnce(new Error('failed'))
  await user.click(within(screen.getByRole('dialog')).getByText('保存'))
  expect(screen.getByLabelText('密码')).toHaveValue('')
  expect(screen.getByLabelText('用户名')).toHaveValue('')
  await user.selectOptions(screen.getByLabelText('代理凭据'), 'clear')
  await submit()
  expect(saveNode).toHaveBeenLastCalledWith(pool.id, expect.objectContaining({ auth: null }), node.id)
  await click('测试连通性')
  expect(await screen.findByText(/PROXY_CONNECT_FAILED/)).toBeVisible()
  for (const index of [1, 0]) {
    await user.click(screen.getAllByRole('button', { name: '删除' })[index])
    await submit('删除')
  }
  expect(removeNode).toHaveBeenCalledWith(node.id)
  expect(removePool).toHaveBeenCalledWith(pool.id)
})
it.each(['source', 'candidate', 'none'])('restricts rotating egress for %s bindings', async binding => {
  vi.mocked(api.proxyPools).mockResolvedValue([pool, { ...pool, name: 'Tunnel', id: 't', mode: 'tunnel' }])
  const collector = (binding === 'source' ? { accessProfileRef: {} } : binding === 'candidate' ?
    { candidate: { gatherSpec: { sourceContext: { accessProfileRef: {} } } } } : {}) as CollectorDetail
  const change = vi.fn()
  render(<QueryClientProvider client={new QueryClient()}><SourceNetwork collector={collector} change={change} disabled={false} draft={{} as UpdateCollectorInput} /></QueryClientProvider>)
  const tunnel = await screen.findByRole('option', { name: /Tunnel/ })
  expect((tunnel as HTMLOptionElement).disabled).toBe(binding !== 'none')
  expect((screen.getByRole('option', { name: '代理池 · East' }) as HTMLOptionElement).disabled).toBe(binding !== 'none')
  await userEvent.selectOptions(screen.getByRole('combobox'), screen.getByRole('option', { name: /proxy.example.org/ }))
  expect(change).toHaveBeenCalledWith({ egressPolicy: { mode: 'endpoint', endpointId: node.id } })
  fireEvent.change(screen.getByLabelText('来源每秒请求数'), { target: { value: '0.5' } })
  expect(change).toHaveBeenCalledWith({ rateLimitOverride: { requestsPerSecond: 0.5 } })
})
