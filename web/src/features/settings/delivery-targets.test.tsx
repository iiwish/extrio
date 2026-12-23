import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api } from '@/api/client'
import type { AuthUser, DeliveryTarget } from '@/api/types'
import { AuthGate } from '../auth/auth-gate'
import { SettingsPage } from './settings-page'

const target: DeliveryTarget = {
  id: 'db', name: 'Warehouse', kind: 'postgres', port: 5432, schemaName: 'public', host: 'db.example.org',
  databaseName: 'orders', username: 'writer', sslMode: 'require', enabled: true, hasPassword: true,
  lastTestedAt: null, lastTestError: null, lastTestOk: null, createdAt: '', updatedAt: '',
}

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  vi.spyOn(api, 'runtime').mockImplementation(() => new Promise(() => {}))
  vi.spyOn(api, 'platformSettings').mockResolvedValue({ allowAnonymousHttp: true, updatedAt: null, updatedBy: null })
})
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

function mount(role: AuthUser['role'] = 'administrator', row = target) {
  vi.spyOn(api, 'authState').mockResolvedValue({ authEnabled: true, authenticated: true, setupRequired: false,
    user: { id: role, username: role, displayName: role, role } })
  const fetch = vi.fn(async (_url: string, init?: RequestInit) => {
    if (init?.method === 'DELETE') return new Response(null, { status: 204 })
    if (init?.method) return Response.json(row)
    return Response.json({ items: [row] })
  })
  vi.stubGlobal('fetch', fetch)
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter initialEntries={['/settings?tab=destinations']}>
    <AuthGate><SettingsPage /></AuthGate>
  </MemoryRouter></QueryClientProvider>)
  return fetch
}

it.each(['viewer', 'reviewer'] as const)('blocks the target deep link without requests for %s', async role => {
  const fetch = mount(role)
  expect(await screen.findByRole('tab', { name: '运行诊断' })).toHaveAttribute('aria-selected', 'true')
  expect(screen.queryByRole('tab', { name: '数据交付目标' })).toBeNull()
  expect(fetch.mock.calls.some(([url]) => url.includes('delivery-targets'))).toBe(false)
})

it('keeps engineers read-only', async () => {
  mount('engineer')
  expect(await screen.findByText(target.name)).toBeVisible()
  expect(within(screen.getByRole('tabpanel')).queryByRole('button')).toBeNull()
})

const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }))
const change = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } })
const closed = () => waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

it.each(['postgres', 'mysql'] as const)('creates, edits, probes and deletes %s without echoing passwords', async kind => {
  const row = kind === 'postgres' ? target : { ...target, kind, port: 3306, schemaName: '' }
  const fetch = mount('administrator', row)
  await screen.findByText(row.name)
  click('新建目标')
  fireEvent.change(screen.getByRole('combobox', { name: '数据库类型' }), { target: { value: kind } })
  expect(screen.getByLabelText('端口')).toHaveValue(row.port)
  change('目标名称', row.name)
  change('主机', row.host)
  change('数据库名', row.databaseName)
  change('用户名', row.username)
  change('密码', 'fixture')
  const password = screen.getByLabelText('密码')
  expect(password).toHaveAttribute('type', 'password')
  click('保存')
  expect(password).toHaveValue('')
  await closed()
  const create = fetch.mock.calls.find(([, init]) => init?.method === 'POST')!
  expect(create[0]).toMatch(/\/delivery-targets$/)
  expect(JSON.parse(String(create[1]?.body))).toEqual({ name: row.name, host: row.host, port: row.port, kind,
    databaseName: row.databaseName, username: row.username, schemaName: row.schemaName, password: 'fixture', sslMode: 'require', enabled: true })
  click('编辑目标 Warehouse')
  expect(screen.getByLabelText('密码')).toHaveValue('')
  expect(document.body.innerHTML).not.toContain('fixture')
  change('主机', 'other.example.org')
  expect(screen.getByText(/请重新输入密码/)).toBeVisible()
  change('主机', row.host)
  expect(screen.queryByText(/请重新输入密码/)).toBeNull()
  fireEvent.change(screen.getByRole('combobox', { name: 'SSL 模式' }), { target: { value: 'prefer' } })
  expect(screen.getByLabelText('密码')).toBeRequired()
  click('保存')
  expect(screen.getByRole('dialog')).toBeVisible()
  fireEvent.click(screen.getByLabelText('清空密码并停止连接'))
  click('保存')
  await closed()
  const patch = fetch.mock.calls.find(([, init]) => init?.method === 'PATCH')!
  expect(patch[0]).toMatch(/\/delivery-targets\/db$/)
  expect(JSON.parse(String(patch[1]?.body))).toMatchObject({ password: null, sslMode: 'prefer' })
  fetch.mockResolvedValueOnce(Response.json({ ok: false, latencyMs: 42, error: 'TLS failure', testedAt: '2026-01-01T00:00:00Z' }))
  click('测试连接')
  expect(await screen.findByText(/连接失败 · 42 ms/)).toBeVisible()
  expect(screen.getByText('TLS failure')).toBeVisible()
  expect(fetch.mock.calls.at(-1)?.[0]).toMatch(/\/delivery-targets\/db\/test$/)
  click('删除目标 Warehouse')
  fetch.mockResolvedValueOnce(Response.json({ code: 'DELIVERY_TARGET_IN_USE', details: { referenceCount: 3 } }, { status: 409 }))
  click('删除目标')
  expect(await screen.findByRole('alert')).toHaveTextContent('3 个存储绑定')
  click('删除目标')
  await closed()
  expect(fetch.mock.calls.filter(([, init]) => init?.method === 'DELETE')).toHaveLength(2)
})

it('retains credentials on disable and retries only after successful step-up', async () => {
  const fetch = mount()
  const confirm = vi.spyOn(api, 'reauthenticate').mockResolvedValue()
  await screen.findByText(target.name)
  click('编辑目标 Warehouse')
  fireEvent.click(screen.getByLabelText('启用'))
  fetch.mockResolvedValueOnce(Response.json({ code: 'STEP_UP_REQUIRED' }, { status: 403 }))
  click('保存')
  const verification = await screen.findByRole('dialog', { name: '确认当前密码' })
  fireEvent.change(verification.querySelector('input')!, { target: { value: 'fixture' } })
  click('验证并继续')
  await closed()
  expect(confirm).toHaveBeenCalledOnce()
  const patches = fetch.mock.calls.filter(([, init]) => init?.method === 'PATCH')
  expect(patches.map(([, init]) => JSON.parse(String(init?.body)))).toEqual([{ enabled: false }, { enabled: false }])
})
