import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, useLocation, useNavigate } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api, ApiRequestError } from '@/api/client'
import { AuthGate } from '@/features/auth/auth-gate'
import { AccountBar } from '@/app/app-shell'
import en from '@/i18n/locales/en/settings.json'
import zh from '@/i18n/locales/zh/settings.json'
import { SettingsPage } from './settings-page'

function LocationState() {
  const location = useLocation()
  const navigate = useNavigate()
  return <><output aria-label="route">{location.search}</output><button onClick={() => navigate(-1)}>History back</button></>
}
function mount(path = '/settings', authenticated = false) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const page = <><SettingsPage /><LocationState /></>
  return render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[path]}>{authenticated ? <AuthGate>{page}</AuthGate> : page}</MemoryRouter></QueryClientProvider>)
}
beforeEach(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  vi.spyOn(api, 'platformSettings').mockResolvedValue({ allowAnonymousHttp: true, updatedAt: null, updatedBy: null })
  vi.spyOn(api, 'users').mockResolvedValue([])
  vi.spyOn(api, 'runtime').mockResolvedValue({ ocr: { enabled: false, configured: false }, ready: false, reason: 'worker_unavailable', liveWorkers: 0, mismatchedWorkers: 0, workers: [], queue: { queuedJobs: 0, runningJobs: 0, oldestDueSeconds: 0 }, heartbeatMaxAgeSeconds: 20, checkedAt: '2026-09-10T00:00:00Z' })
})
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })
const empty = { providers: [], models: [], defaultModelId: null, updatedAt: null }

describe('settings tabs', () => {
  it('preserves configured limits in full updates and explicitly restores defaults', async () => {
    const limits = { contextTokens: 16384, maxInputTokens: 12000, maxOutputTokens: 2048, reasoningTokens: 0 }
    const configured = {
      providers: [{ id: 'provider_test', name: 'Test', provider: 'openai' as const, baseUrl: 'https://example.com/v1', enabled: true, credentialConfigured: true, updatedAt: null }],
      models: [{ id: 'model_test', providerId: 'provider_test', modelId: 'test-model', enabled: true, isDefault: true, updatedAt: null, limits }],
      defaultModelId: 'model_test', updatedAt: null,
    }
    vi.spyOn(api, 'modelConfiguration').mockResolvedValue(configured)
    const update = vi.spyOn(api, 'updateModelConfiguration').mockResolvedValue(configured)
    mount('/settings?tab=models')
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'test-model 模型操作' }))
    await user.click(screen.getByRole('menuitem', { name: '编辑模型' }))
    expect(screen.getByRole('spinbutton', { name: '上下文窗口' })).toHaveValue(16384)
    await user.click(screen.getByRole('button', { name: '保存模型' }))
    await waitFor(() => expect(update).toHaveBeenCalled())
    expect(update.mock.calls[0][0].models[0].limits).toEqual(limits)
    await user.click(screen.getByRole('button', { name: 'test-model 模型操作' }))
    await user.click(screen.getByRole('menuitem', { name: '编辑模型' }))
    await user.click(screen.getByRole('checkbox', { name: '自定义模型预算' }))
    expect(screen.getByRole('spinbutton', { name: '上下文窗口' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: '保存模型' }))
    await waitFor(() => expect(update).toHaveBeenCalledTimes(2))
    expect(update.mock.calls[1][0].models[0]).not.toHaveProperty('limits')
    update.mockRejectedValueOnce(new ApiRequestError({ code: 'VALIDATION_FAILED', message: 'Invalid limits', requestId: 'test', retryable: false, pointer: '/models/0/limits' }))
    await user.click(screen.getByRole('button', { name: 'test-model 模型操作' }))
    await user.click(screen.getByRole('menuitem', { name: '编辑模型' }))
    await user.click(screen.getByRole('button', { name: '保存模型' }))
    expect(await within(screen.getByRole('dialog')).findByRole('alert')).toHaveTextContent('模型预算无效')
  })
  it('restores keyboard focus after closing the provider dialog', async () => {
    vi.spyOn(api,'modelConfiguration').mockResolvedValue(empty)
    mount('/settings?tab=models')
    const button=await screen.findByRole('button',{name:'添加供应商'})
    await waitFor(()=>expect(button).toBeEnabled())
    const user=userEvent.setup()
    await user.click(button)
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    await user.keyboard('{Escape}')
    await waitFor(()=>expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    await waitFor(()=>expect(button).toHaveFocus())
  })
  it('keeps the session visible when logout fails and permits retry', async () => {
    vi.spyOn(api, 'authState').mockResolvedValueOnce({ authEnabled: true, authenticated: true, setupRequired: false, user: { id: 'admin', username: 'admin', displayName: 'Admin', role: 'administrator' } }).mockResolvedValue({authEnabled:true,authenticated:false,setupRequired:false,user:null})
    const logout = vi.spyOn(api, 'logout').mockRejectedValueOnce(new Error('offline')).mockResolvedValue({authenticated:false})
    render(<QueryClientProvider client={new QueryClient()}><AuthGate><AccountBar /></AuthGate></QueryClientProvider>)
    await userEvent.setup().click(await screen.findByRole('button', { name: '退出登录' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('offline')
    expect(screen.getByText('Admin')).toBeInTheDocument()
    await userEvent.setup().click(screen.getByRole('button', { name: '退出登录' }))
    await waitFor(() => expect(logout).toHaveBeenCalledTimes(2))
    expect(await screen.findByRole('heading', {name:'登录'})).toBeInTheDocument()
  })
  it('separates system and model requests and supports URL history', async () => {
    const models = vi.spyOn(api, 'modelConfiguration').mockResolvedValue(empty)
    mount('/settings?tab=system')
    expect(screen.getByRole('tab', { name: '运行诊断' })).toHaveAttribute('aria-selected', 'true')
    expect(await screen.findByRole('region', { name: '用户列表' })).toBeInTheDocument()
    expect(models).not.toHaveBeenCalled()
    await userEvent.setup().click(screen.getByRole('tab', { name: '模型' }))
    await waitFor(() => expect(models).toHaveBeenCalledTimes(1))
    expect(screen.getByLabelText('route')).toHaveTextContent('?tab=models')
    expect(screen.queryByRole('region', { name: '用户列表' })).not.toBeInTheDocument()
    await userEvent.setup().click(screen.getByRole('button', { name: 'History back' }))
    expect(screen.getByRole('tab', { name: '运行诊断' })).toHaveAttribute('aria-selected', 'true')
  })

  it('opens models directly, disables editing while failed and retries without a false empty state', async () => {
    vi.spyOn(api, 'modelConfiguration').mockRejectedValueOnce(new Error('offline')).mockResolvedValue(empty)
    mount('/settings?tab=models')
    expect(await screen.findByRole('alert')).toHaveTextContent('offline')
    expect(api.platformSettings).not.toHaveBeenCalled()
    expect(api.users).not.toHaveBeenCalled()
    expect(document.querySelector('.settings-empty')).toBeNull()
    expect(screen.getByRole('button', { name: '添加供应商' })).toBeDisabled()
    await userEvent.setup().click(screen.getByRole('button', { name: '重试' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '添加供应商' })).toBeEnabled())
  })

  it('keeps model settings read-only for non-administrators', async () => {
    vi.spyOn(api, 'authState').mockResolvedValue({ authEnabled: true, authenticated: true, setupRequired: false, user: { id: 'viewer', username: 'viewer', displayName: 'Viewer', role: 'viewer' } })
    vi.spyOn(api, 'modelConfiguration').mockResolvedValue(empty)
    const update = vi.spyOn(api, 'updateModelConfiguration')
    mount('/settings?tab=models', true)
    expect(await screen.findByText('仅管理员可修改模型配置')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '添加供应商' })).toBeDisabled()
    expect(update).not.toHaveBeenCalled()
  })
})

describe('agent tokens', () => {
  it('keeps the token panel inaccessible to non-admin deep links', async () => {
    vi.spyOn(api, 'authState').mockResolvedValue({ authEnabled: true, authenticated: true, setupRequired: false,
      user: { id: 'reader', username: 'reader', displayName: 'Reader', role: 'viewer' } })
    const list = vi.spyOn(api, 'agentTokens').mockResolvedValue([])
    mount('/settings?tab=tokens', true)
    expect(await screen.findByRole('tab', { name: '运行诊断' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getAllByRole('tab').map(tab => tab.textContent)).toEqual([zh.tabs.diagnostics, zh.tabs.models])
    expect(screen.queryByRole('button', { name: zh.mcp.quickCopy })).toBeNull()
    expect(list).not.toHaveBeenCalled()
  })

  it('explains inactive issuers and still allows revocation', async () => {
    vi.spyOn(api, 'authState').mockResolvedValue({ authEnabled: true, authenticated: true, setupRequired: false,
      user: { id: 'admin', username: 'admin', displayName: 'Admin', role: 'administrator' } })
    vi.spyOn(api, 'agentTokens').mockResolvedValue([{
      ownerType: 'user', allowedCollectionIds: [], replacedByTokenId: null, graceUntil: null,
      id: 'agent_test', name: 'Feed', tokenPrefix: 'ext_prefix', role: 'viewer', scopes: ['data:read'],
      status: 'issuer_inactive', expiresAt: null, revokedAt: null, lastUsedAt: null,
      createdByUserId: 'disabled-admin', createdAt: '2026-12-21T00:00:00Z',
    }])
    mount('/settings?tab=tokens', true)
    expect(await screen.findByText('签发人不可用')).toBeInTheDocument()
    expect(screen.getByText('get_data_freshness').closest('tr')).toHaveTextContent('read:all')
    expect(screen.getByText('get_operational_diagnostics').closest('tr')).toHaveTextContent('read:all')
    expect(screen.getByRole('button', { name: '撤销' })).toBeEnabled()
  })

  it('shows a secret only on issue, copies it and confirms revocation', async () => {
    const user = userEvent.setup()
    vi.spyOn(api, 'authState').mockResolvedValue({ authEnabled: true, authenticated: true, setupRequired: false,
      user: { id: 'admin', username: 'admin', displayName: 'Admin', role: 'administrator' } })
    const row: import('@/api/types').AgentToken = {
      ownerType: 'user', allowedCollectionIds: [], replacedByTokenId: null, graceUntil: null,
      id: 'agent_test', name: 'Feed', tokenPrefix: 'ext_prefix', role: 'engineer', scopes: ['data:read', 'runs:trigger'],
      status: 'active', expiresAt: null, revokedAt: null, lastUsedAt: null, createdByUserId: 'admin', createdAt: '2026-12-21T00:00:00Z',
    }
    const revoked = { ...row, revokedAt: row.createdAt, status: 'revoked' as const }
    vi.spyOn(api, 'agentTokens').mockResolvedValueOnce([]).mockResolvedValueOnce([row]).mockResolvedValue([revoked])
    vi.spyOn(api, 'collections').mockResolvedValue([])
    const create = vi.spyOn(api, 'createAgentToken').mockResolvedValue({ ...row, token: 'ext_prefix_fixture' })
    const revoke = vi.spyOn(api, 'revokeAgentToken').mockResolvedValue(revoked)
    mount('/settings?tab=tokens', true)
    await user.click(await screen.findByRole('button', { name: '新建令牌' }))
    const dialog = within(screen.getByRole('dialog'))
    await user.type(dialog.getByLabelText('名称'), 'Feed')
    expect(dialog.getByRole('checkbox', { name: /runs:trigger/ })).toBeDisabled()
    await user.selectOptions(dialog.getByRole('combobox', { name: '角色' }), 'engineer')
    await user.click(dialog.getByRole('checkbox', { name: /runs:trigger/ }))
    expect(dialog.getByRole('spinbutton')).toHaveValue(30)
    await user.selectOptions(dialog.getByRole('combobox', { name: '归属类型' }), 'service')
    await user.click(dialog.getByRole('button', { name: '新建令牌' }))
    expect(create).toHaveBeenCalledWith({ name: 'Feed', role: 'engineer', scopes: row.scopes, expiresInDays: 30, allowedCollectionIds: [], ownerType: 'service' })
    expect(await dialog.findByLabelText('一次性明文')).toHaveValue('ext_prefix_fixture')
    await user.click(dialog.getByRole('button', { name: '复制 Token' }))
    expect(await navigator.clipboard.readText()).toEqual('ext_prefix_fixture')
    await user.click(dialog.getByRole('button', { name: '完成' }))
    expect(screen.queryByDisplayValue('ext_prefix_fixture')).toBeNull()
    expect(await screen.findByText('ext_prefix…')).toBeInTheDocument()
    expect(screen.getByText(zh.mcp.title).closest('details')).not.toHaveAttribute('open')
    await user.click(screen.getByRole('button', { name: '复制 Agent 自接入提示词' }))
    expect(await navigator.clipboard.readText()).toEqual(zh.mcp.body)
    await user.click(screen.getByText(zh.mcp.title))
    await user.click(screen.getByRole('button', { name: '复制提示词' }))
    const prompt = await navigator.clipboard.readText()
    expect(prompt).toEqual(zh.mcp.body)
    expect(prompt).not.toContain('ext_prefix_fixture')
    await user.click(screen.getByRole('button', { name: 'MCP JSON' }))
    await user.click(screen.getByRole('button', { name: '复制配置' }))
    const config = await navigator.clipboard.readText()
    expect(JSON.parse(config).mcpServers.extrio.command).toBe('extrio-mcp')
    expect(config).not.toContain('ext_prefix_fixture')
    await user.click(screen.getByRole('button', { name: 'Codex TOML' }))
    await user.click(screen.getByRole('button', { name: '复制配置' }))
    expect(await navigator.clipboard.readText()).toContain('env_vars = ["EXTRIO_API_TOKEN"]')
    await user.click(screen.getByRole('button', { name: '撤销' }))
    expect(revoke).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: '撤销 Token' }))
    expect(revoke).toHaveBeenCalledWith(row.id)
    expect(await screen.findByText('已撤销')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '撤销' })).toBeNull()
  })

  it('confirms a stale session, retries rotation once and clears the replacement secret', async () => {
    const user = userEvent.setup()
    vi.spyOn(api, 'authState').mockResolvedValue({ authEnabled: true, authenticated: true, setupRequired: false,
      user: { id: 'admin', username: 'admin', displayName: 'Admin', role: 'administrator' } })
    const row: import('@/api/types').AgentToken = {
      id: 'agent_test', name: 'Feed', tokenPrefix: 'ext_prefix', role: 'viewer', scopes: ['data:read'],
      ownerType: 'service', allowedCollectionIds: ['c'], replacedByTokenId: null, graceUntil: null,
      status: 'active', expiresAt: null, revokedAt: null, lastUsedAt: null, createdByUserId: 'admin', createdAt: '2026-12-21T00:00:00Z',
    }
    vi.spyOn(api, 'agentTokens').mockResolvedValue([row])
    const fetch = vi.fn()
      .mockResolvedValueOnce(Response.json({ code: 'STEP_UP_REQUIRED' }, { status: 403 }))
      .mockResolvedValueOnce(Response.json({ code: 'INVALID_CREDENTIALS' }, { status: 401 }))
      .mockResolvedValueOnce(new Response(null, { status: 204 }))
      .mockResolvedValueOnce(Response.json({ ...row, token: 'ext_rotated_fixture' }, { status: 201 }))
    vi.stubGlobal('fetch', fetch)
    mount('/settings?tab=tokens', true)
    await user.click(await screen.findByRole('button', { name: '轮换' }))
    const password = await screen.findByLabelText('密码')
    await user.type(password, 'incorrect')
    await user.click(screen.getByRole('button', { name: '验证并继续' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('密码不正确')
    expect(password).toHaveValue('')
    await user.type(password, 'fixture-password')
    await user.click(screen.getByRole('button', { name: '验证并继续' }))
    expect(await screen.findByLabelText('一次性明文')).toHaveValue('ext_rotated_fixture')
    expect(fetch.mock.calls.map(([url]) => url)).toEqual([
      '/api/v1/agent-tokens/agent_test/rotate', '/api/v1/auth/reauthenticate',
      '/api/v1/auth/reauthenticate', '/api/v1/agent-tokens/agent_test/rotate',
    ])
    await user.click(screen.getByRole('button', { name: '完成' }))
    expect(screen.queryByDisplayValue('ext_rotated_fixture')).toBeNull()
  })
})

describe('access profiles', () => {
  const profile: import('@/api/types').AccessProfile = {
    id: 'access_demo', authProbe: {}, name: 'Feed', version: 3, shapeDigest: 'digest', generation: 2,
    credentialConfigured: false, secretState: 'expired', disabledAt: null, updatedAt: '',
    authType: 'bearer', allowedOrigins: ['https://example.org'], allowedPathPrefixes: ['/data'],
    injectionSpec: { location: 'header', name: 'Authorization' }, modelExposure: 'deny',
  }

  function open(role: import('@/api/types').UserRole, item = profile) {
    vi.spyOn(api, 'authState').mockResolvedValue({ authEnabled: true, authenticated: true, setupRequired: false,
      user: { id: 'u', username: 'u', displayName: 'User', role } })
    vi.spyOn(api, 'accessProfiles').mockResolvedValue([item])
    mount('/settings?tab=access', true)
    return userEvent.setup()
  }

  it.each(['engineer', 'reviewer'] as const)('shows only metadata to %s', async role => {
    open(role)
    expect(await screen.findByText('认证过期')).toBeVisible()
    expect(screen.queryByRole('button', { name: '新建访问配置' })).toBeNull()
    expect(screen.queryByRole('button', { name: '轮换凭据' })).toBeNull()
    expect(screen.queryByRole('button', { name: zh.access.verify })).toBeNull()
  })

  it.each([true, false])('verifies a configured profile and shows sanitized results (ok=%s)', async ok => {
    const user = open('administrator', { ...profile, secretState: 'configured', credentialConfigured: true })
    const fetchProbe = vi.fn().mockResolvedValue(Response.json({
      ok, statusCode: ok ? 200 : 302, authSuspectedExpired: !ok, latencyMs: 86,
      redirectLocation: ok ? null : 'https://example.org/login', summary: 'Sanitized summary', body: 'private-body',
    }))
    vi.stubGlobal('fetch', fetchProbe)
    await user.click(await screen.findByRole('button', { name: zh.access.verify }))
    const dialog = within(screen.getByRole('dialog'))
    const targetUrl = 'https://example.org/data'
    await user.type(dialog.getByLabelText(zh.access.target), targetUrl)
    await user.click(dialog.getByRole('button', { name: zh.access.verify }))
    const result = await dialog.findByRole('status')
    expect(fetchProbe).toHaveBeenCalledWith('/api/v1/access-profiles/access_demo/verify',
      expect.objectContaining({ method: 'POST', body: JSON.stringify({ targetUrl }) }))
    expect(result).toHaveTextContent(ok ? 'HTTP 200' : 'HTTP 302')
    expect(result).toHaveTextContent('86 ms')
    expect(result).toHaveTextContent(ok ? zh.access.unsuspected : zh.access.suspect)
    if (!ok) expect(result).toHaveTextContent('https://example.org/login')
    expect(result).toHaveTextContent('Sanitized summary')
    expect(result).not.toHaveTextContent('private-body')
  })

  it('prevents viewer reads and falls back to diagnostics', async () => {
    open('viewer')
    expect(await screen.findByRole('tab', { name: '运行诊断' })).toHaveAttribute('aria-selected', 'true')
    expect(api.accessProfiles).not.toHaveBeenCalled()
  })

  it('clears cookie credentials on edit and failed rotation, and rejects changed key sets', async () => {
    const user = open('administrator', { ...profile, authType: 'cookie_session',
      injectionSpec: { location: 'cookie', cookieNames: ['sid', 'token'] } })
    const rotate = vi.spyOn(api, 'rotateProfile').mockRejectedValue(new Error('private-fixture'))
    await user.click(await screen.findByRole('button', { name: zh.access.edit }))
    expect(screen.getByLabelText(zh.access.cookie)).toHaveValue('')
    await user.keyboard('{Escape}')
    await user.click(screen.getByRole('button', { name: zh.access.rotate }))
    const dialog = within(screen.getByRole('dialog'))
    const field = dialog.getByLabelText(zh.access.cookie)
    expect(field).toHaveValue('')
    await user.click(field)
    await user.paste('sid=private-fixture; sid=x')
    const submit = dialog.getByRole('button', { name: zh.access.rotate })
    expect(submit).toBeDisabled()
    expect(dialog.getByRole('alert')).not.toHaveTextContent('private-fixture')
    await user.clear(field)
    await user.paste('sid=private-fixture; token=y')
    await user.click(submit)
    expect(rotate).toHaveBeenCalledWith(profile.id, 'sid=private-fixture; token=y')
    expect(field).toHaveValue('')
    expect(dialog.getByRole('alert')).not.toHaveTextContent('private-fixture')
  })

  it('clears rejected secrets, requires fresh credentials for edits and confirms disable', async () => {
    const user = open('administrator')
    const rotate = vi.spyOn(api, 'rotateProfile').mockRejectedValue(new Error('private-fixture'))
    const save = vi.spyOn(api, 'saveProfile').mockResolvedValue(profile)
    const disable = vi.spyOn(api, 'disableProfile').mockResolvedValue(profile)
    await user.click(await screen.findByRole('button', { name: '轮换凭据' }))
    const dialog = () => within(screen.getByRole('dialog'))
    await user.type(dialog().getByLabelText('新凭据'), 'private-fixture')
    await user.click(dialog().getByRole('button', { name: '轮换凭据' }))
    expect(rotate).toHaveBeenCalledWith(profile.id, 'private-fixture')
    expect(dialog().getByLabelText('新凭据')).toHaveValue('')
    expect(dialog().getByRole('alert')).not.toHaveTextContent('private-fixture')
    await user.keyboard('{Escape}')
    await user.click(screen.getByRole('button', { name: '编辑' }))
    expect(dialog().getByLabelText('新凭据')).toHaveValue('')
    await user.type(dialog().getByLabelText('新凭据'), 'replacement')
    await user.click(dialog().getByRole('button', { name: '编辑' }))
    expect(save).toHaveBeenCalledWith(expect.objectContaining({ secret: 'replacement', allowedOrigins: profile.allowedOrigins }), profile.id)
    await user.click(screen.getByRole('button', { name: '停用' }))
    expect(disable).not.toHaveBeenCalled()
    await user.click(dialog().getByRole('button', { name: '停用' }))
    expect(disable).toHaveBeenCalledWith(profile.id)
  })
})

it('keeps MCP setup translations and executable instructions aligned', () => {
  expect(Object.keys(en.mcp).sort()).toEqual(Object.keys(zh.mcp).sort())
  for (const { body } of [en.mcp, zh.mcp]) {
    for (const term of ['EXTRIO_API_BASE_URL', 'EXTRIO_API_TOKEN', 'extrio-mcp --transport stdio',
      'extrio data sql --collection ID', 'query_analytics_sql', 'create_proposal', 'get_proposal', 'webReviewPath']) {
      expect(body).toContain(term)
    }
  }
})

describe('operational alerts', () => {
  const channel: import('@/api/types').OpsAlertChannel = {
    id: 'ch', name: 'Ops', urlOrigin: 'https://example.org', hasSecret: true, enabled: false,
    events: ['auth_expired'], cooldownMinutes: 30, lastSentAt: null, lastError: 'HTTP_503', createdAt: '', updatedAt: '',
  }
  function open(role: import('@/api/types').UserRole) {
    vi.spyOn(api, 'authState').mockResolvedValue({ authEnabled: true, authenticated: true, setupRequired: false,
      user: { id: 'u', username: 'u', displayName: 'User', role } })
    mount('/settings?tab=alerts', true)
    return userEvent.setup()
  }
  it.each(['viewer', 'reviewer'] as const)('blocks deep links without reading channels for %s', async role => {
    const list = vi.spyOn(api, 'opsAlerts').mockResolvedValue([])
    open(role)
    expect(await screen.findByRole('tab', { name: '运行诊断' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.queryByRole('tab', { name: zh.alerts.title })).toBeNull()
    expect(list).not.toHaveBeenCalled()
  })
  it('allows engineers to inspect metadata only', async () => {
    vi.spyOn(api, 'opsAlerts').mockResolvedValue([channel])
    open('engineer')
    expect(await screen.findByText(channel.urlOrigin)).toBeVisible()
    expect(screen.getByText(zh.alerts.signed)).toBeVisible()
    expect(screen.getByText(/HTTP_503/)).toBeVisible()
    expect(within(screen.getByRole('tabpanel')).queryByRole('button')).toBeNull()
  })
  it('creates, patches only changed fields, tests disabled channels and confirms delete', async () => {
    const writes: [string, string, unknown][] = []
    let items: typeof channel[] = []
    vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => {
      if (!init.method) return Response.json({ items })
      writes.push([init.method, path, init.body && JSON.parse(String(init.body))])
      if (path.endsWith('/test')) return Response.json({ ok: false, statusCode: 503, error: 'delivery_failed' })
      if (init.method === 'DELETE') {
        items = []
        return new Response(null, { status: 204 })
      }
      items = [channel]
      return Response.json(channel)
    }))
    const user = open('administrator')
    const click = async (name: string) => user.click(await screen.findByRole('button', { name }))
    const dialog = () => within(screen.getByRole('dialog'))
    const url = 'https://example.org/hooks?token=hidden'
    await click(zh.alerts.create)
    await user.type(dialog().getByLabelText(zh.alerts.name), 'Ops')
    await user.type(dialog().getByLabelText(zh.alerts.url), url)
    await user.type(dialog().getByLabelText(zh.alerts.secret), 'write-only')
    await user.click(dialog().getByLabelText(zh.alerts.enabled))
    await click(zh.alerts.save)
    expect(await screen.findByText(channel.urlOrigin)).toBeVisible()
    expect(writes[0]).toEqual(['POST', '/api/v1/ops-alerts', expect.objectContaining({ name: 'Ops', url, secret: 'write-only', enabled: false })])
    await click(zh.alerts.edit)
    expect(dialog().getByLabelText(zh.alerts.secret)).toHaveValue('')
    expect(dialog().getByLabelText(zh.alerts.url)).toHaveValue('')
    await user.click(dialog().getByLabelText(zh.alerts.enabled))
    await click(zh.alerts.save)
    expect(writes[1]).toEqual(['PATCH', '/api/v1/ops-alerts/ch', { enabled: true }])
    await click(zh.alerts.edit)
    await user.click(dialog().getByLabelText(zh.alerts.clear))
    await click(zh.alerts.save)
    expect(writes[2]).toEqual(['PATCH', '/api/v1/ops-alerts/ch', { secret: null }])
    await click(zh.alerts.test)
    expect(await screen.findByText(/delivery_failed/)).toHaveTextContent('测试失败 503')
    expect(writes[3]).toEqual(['POST', '/api/v1/ops-alerts/ch/test', undefined])
    await click(zh.alerts.delete)
    await user.click(dialog().getByRole('button', { name: zh.alerts.delete }))
    expect(await screen.findByText(zh.alerts.empty)).toBeVisible()
    expect(writes[4]).toEqual(['DELETE', '/api/v1/ops-alerts/ch', undefined])
  })
  it('clears rejected write-only values without reflecting server messages', async () => {
    vi.spyOn(api, 'opsAlerts').mockResolvedValue([channel])
    vi.spyOn(api, 'updateOpsAlert').mockRejectedValue(new Error('private-value'))
    const user = open('administrator')
    await user.click(await screen.findByRole('button', { name: zh.alerts.edit }))
    const dialog = within(screen.getByRole('dialog'))
    const secret = dialog.getByLabelText(zh.alerts.secret)
    const url = dialog.getByLabelText(zh.alerts.url)
    await user.type(secret, 'private-value')
    await user.type(url, 'https://example.org/?key=private-value')
    await user.click(dialog.getByRole('button', { name: zh.alerts.save }))
    expect(await dialog.findByRole('alert')).not.toHaveTextContent('private-value')
    expect(secret).toHaveValue('')
    expect(url).toHaveValue('')
  })
})
