import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from '@/api/client'
import type { AuthState } from '@/api/types'
import { AppRoot } from '@/app/app-root'
import { isPublicStaticSite } from '@/lib/public-static-site'
import { setSandboxActive } from '@/sandbox/sandbox-mode'
import { AuthGate } from './auth-gate'

const unauthenticated: AuthState = {
  authEnabled: true,
  setupRequired: true,
  authenticated: false,
  user: null,
}

const authenticated: AuthState = {
  authEnabled: true,
  setupRequired: false,
  authenticated: true,
  user: { id: 'user_admin', username: 'admin', displayName: 'Operator', role: 'administrator' },
}

describe('AuthGate', () => {
  afterEach(() => {
    setSandboxActive(false)
    vi.unstubAllEnvs()
    window.history.replaceState(null, '', '/')
    cleanup()
    vi.restoreAllMocks()
  })

  it('finishes first-run administrator setup before rendering the workspace', async () => {
    const user = userEvent.setup()
    vi.spyOn(api, 'authState').mockResolvedValue(unauthenticated)
    const setup = vi.spyOn(api, 'setupAuth').mockResolvedValue(authenticated)

    render(<AuthGate><div>采集工作台</div></AuthGate>)

    expect(await screen.findByRole('heading', { name: '创建管理员' })).toBeInTheDocument()
    await user.type(screen.getByLabelText('显示名称'), 'Operator')
    await user.type(screen.getByLabelText('用户名'), 'admin')
    await user.type(screen.getByLabelText('密码'), 'correct-horse-battery-staple')
    await user.click(screen.getByRole('button', { name: '完成设置' }))

    expect(setup).toHaveBeenCalledWith({
      username: 'admin',
      displayName: 'Operator',
      password: 'correct-horse-battery-staple',
    })
    expect(await screen.findByText('采集工作台')).toBeInTheDocument()
  })

  it('renders the workspace immediately for an authenticated session', async () => {
    vi.spyOn(api, 'authState').mockResolvedValue(authenticated)
    render(<AuthGate><div>采集工作台</div></AuthGate>)
    expect(await screen.findByText('采集工作台')).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: '登录' })).not.toBeInTheDocument()
  })

  it('toggles password visibility without submitting or losing the entered password', async () => {
    vi.spyOn(api, 'authState').mockResolvedValue({...unauthenticated, setupRequired:false})
    const login = vi.spyOn(api, 'login')
    render(<AuthGate><div>采集工作台</div></AuthGate>)
    const password = await screen.findByLabelText('密码', {exact:true})
    const user = userEvent.setup()
    await user.type(password, 'test-password')
    await user.click(screen.getByRole('button', {name:'显示密码'}))
    expect(password).toHaveAttribute('type','text')
    expect(password).toHaveValue('test-password')
    await user.click(screen.getByRole('button', {name:'隐藏密码'}))
    expect(password).toHaveAttribute('type','password')
    expect(login).not.toHaveBeenCalled()
  })

  it('shows the control-plane unavailable error when VITE_PUBLIC_STATIC_SITE is off and auth state fails', async () => {
    vi.stubEnv('VITE_PUBLIC_STATIC_SITE', '')
    expect(isPublicStaticSite()).toBe(false)
    vi.spyOn(api, 'authState').mockRejectedValue(new Error('Network down'))

    render(<AuthGate><div>采集工作台</div></AuthGate>)

    expect(await screen.findByRole('heading', { name: '控制面不可用' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: '在线沙盒体验' })).toHaveAttribute('href', '/sandbox')
  })

  it('redirects console routes smoothly to /sandbox without calling authState when VITE_PUBLIC_STATIC_SITE is enabled', async () => {
    vi.stubEnv('VITE_PUBLIC_STATIC_SITE', 'true')
    expect(isPublicStaticSite()).toBe(true)
    expect(isPublicStaticSite('1')).toBe(true)
    expect(isPublicStaticSite('false')).toBe(false)

    window.history.replaceState(null, '', '/login')
    const authSpy = vi.spyOn(api, 'authState')
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(() => {
      throw new Error('Unexpected fetch in public static site mode')
    })

    render(<AppRoot />)

    expect(await screen.findByRole('region', { name: '只读在线沙盒状态条' })).toBeVisible()
    await waitFor(() => expect(window.location.pathname).toBe('/sandbox'))
    expect(screen.queryByRole('heading', { name: '控制面不可用' })).not.toBeInTheDocument()
    expect(authSpy).not.toHaveBeenCalled()
    expect(fetchSpy).not.toHaveBeenCalled()
  })
})
