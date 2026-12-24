import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { RouterProvider } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiRequestError, api, downloadEvidenceBundle, exportItemsDownload } from '@/api/client'
import { AppRoot } from '@/app/app-root'
import { createAppQueryClient, Providers } from '@/app/providers'
import { createLiveBrowserRouter, createSandboxBrowserRouter, createSandboxMemoryRouter } from '@/app/router'
import { setAppLanguage } from '@/i18n/language'
import {
  sandboxAccessProfiles,
  sandboxCollections,
  sandboxCollectors,
  sandboxItems,
  sandboxOverviewSummary,
  sandboxProposals,
  sandboxRuns,
} from './sandbox-data'
import { exitSandbox, isSandboxActive, setSandboxActive } from './sandbox-mode'

function renderSandbox(initialPath = '/') {
  setSandboxActive(true)
  const client = createAppQueryClient()
  const router = createSandboxMemoryRouter([initialPath])
  return render(
    <Providers client={client}>
      <RouterProvider router={router} />
    </Providers>,
  )
}

describe('Live Sandbox mode', () => {
  let fetchSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    setAppLanguage('zh')
    fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(() => {
      throw new Error('Unexpected real network fetch during sandbox mode')
    })
  })

  afterEach(() => {
    setSandboxActive(false)
    cleanup()
    vi.restoreAllMocks()
    setAppLanguage('zh')
  })

  it('uses strictly neutral Release Notes & Security Advisories data with zero restricted keywords', () => {
    const serialized = JSON.stringify({
      sandboxCollections,
      sandboxCollectors,
      sandboxItems,
      sandboxProposals,
      sandboxRuns,
      sandboxOverviewSummary,
      sandboxAccessProfiles,
    })
    expect(serialized).not.toMatch(/标讯|招标|采购|tender|procurement/i)
  })

  it('renders Overview, Sources, Items, Proposals, Runs, and Settings with zero real fetch calls', async () => {
    const user = userEvent.setup()
    renderSandbox('/')

    // Sandbox banner & Overview
    const banner = await screen.findByRole('region', { name: '只读在线沙盒状态条' })
    expect(within(banner).getByText('只读在线沙盒')).toBeVisible()
    expect((await screen.findAllByText('Kubernetes Upstream Releases')).length).toBeGreaterThan(0)
    expect(screen.getByText('1,284')).toBeVisible()

    // Switch to Collections
    await user.click(screen.getByRole('link', { name: '采集需求' }))
    expect(await screen.findByText('Cloud Infrastructure Release Notes')).toBeVisible()

    // Switch to Sources (Collectors) and open a source detail
    await user.click(screen.getByRole('link', { name: '采集来源' }))
    expect(await screen.findByText('OpenSSL Security Advisories')).toBeVisible()
    await user.click(screen.getByRole('link', { name: /OpenSSL Security Advisories/ }))
    expect(await screen.findByText('https://openssl-library.org/news/secadv/')).toBeVisible()

    // Switch to Items and inspect accepted + rejected PDF diagnostic item
    await user.click(screen.getByRole('link', { name: '数据' }))
    expect((await screen.findAllByText('Kubernetes v1.32.2 Patch Release')).length).toBeGreaterThan(0)
    const rejectedButton = await screen.findByRole('button', { name: /OpenSSL 3\.4 Signed PDF Security Bulletin/ })
    await user.click(rejectedButton)
    expect(await screen.findByText(/DOCUMENT_RESOLUTION_OCR_DISABLED/)).toBeVisible()
    expect(screen.getByRole('button', { name: /导出/ })).toBeDisabled()

    // Switch to Proposals and inspect structured diff + runtimeLlmCalls: 0
    await user.click(screen.getByRole('link', { name: /提案/ }))
    expect((await screen.findAllByText(/extrio-release-watcher/)).length).toBeGreaterThan(0)
    expect(await screen.findByText(/runtimeLlmCalls · 0/)).toBeVisible()
    expect(screen.getByText(/当前为只读在线沙盒/)).toBeVisible()

    // Switch to Runs
    await user.click(screen.getByRole('link', { name: '运行' }))
    expect(await screen.findByText('OpenSSL Security Advisories')).toBeVisible()

    // Switch to Settings (Access Profiles + MCP guide & read-only tokens)
    await user.click(screen.getByRole('link', { name: '设置' }))
    const accessTab = await screen.findByRole('tab', { name: '访问配置' })
    await user.click(accessTab)
    expect(await screen.findByText(/Upstream Release Feed \(Read-Only\)/)).toBeVisible()
    const tokensTab = await screen.findByRole('tab', { name: '令牌' })
    await user.click(tokensTab)
    expect(await screen.findByText('extrio-release-watcher')).toBeVisible()
    expect(screen.getByRole('button', { name: '新建令牌' })).toBeDisabled()

    // Verify Quickstart modal opens cleanly
    await user.click(within(banner).getByRole('button', { name: /本地 1 分钟启动/ }))
    expect(await screen.findByText('1 分钟本地启动 Extrio')).toBeVisible()

    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('blocks all mutating API calls and export downloads with SANDBOX_READ_ONLY without touching fetch', async () => {
    setSandboxActive(true)

    await expect(api.decideProposal('prop_publish_rule_01', 'approve', 'ok')).rejects.toMatchObject({
      code: 'FORBIDDEN',
      status: 403,
      details: { reason: 'sandbox_read_only' },
    })
    await expect(api.startRun('src_k8s_releases')).rejects.toBeInstanceOf(ApiRequestError)
    await expect(exportItemsDownload({ format: 'csv' })).rejects.toMatchObject({ code: 'FORBIDDEN', status: 403 })
    await expect(downloadEvidenceBundle('src_k8s_releases')).rejects.toMatchObject({ code: 'FORBIDDEN', status: 403 })
    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('restores live API mode cleanly after exiting sandbox', async () => {
    setSandboxActive(true)
    expect(isSandboxActive()).toBe(true)

    exitSandbox('/landing')
    expect(isSandboxActive()).toBe(false)

    fetchSpy.mockResolvedValueOnce(new Response(JSON.stringify({
      authEnabled: true,
      setupRequired: false,
      authenticated: false,
      user: null,
    }), { status: 200, headers: { 'Content-Type': 'application/json' } }))

    const state = await api.authState()
    await waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(1))
    expect(state.authEnabled).toBe(true)
    expect(state.authenticated).toBe(false)
  })

  it('disposes browser routers on repeated sandbox enter/exit transitions without leaking popstate listeners', async () => {
    const user = userEvent.setup()
    window.history.replaceState(null, '', '/landing')

    let liveDisposed = 0
    let sandboxDisposed = 0
    let activePopstateListeners = 0
    const origAdd = window.addEventListener.bind(window)
    const origRemove = window.removeEventListener.bind(window)
    const addSpy = vi.spyOn(window, 'addEventListener').mockImplementation((type, listener, options) => {
      if (type === 'popstate') activePopstateListeners += 1
      return origAdd(type, listener, options)
    })
    const removeSpy = vi.spyOn(window, 'removeEventListener').mockImplementation((type, listener, options) => {
      if (type === 'popstate') activePopstateListeners -= 1
      return origRemove(type, listener, options)
    })

    const createLive = () => {
      const r = createLiveBrowserRouter()
      const origDispose = r.dispose.bind(r)
      r.dispose = () => {
        liveDisposed += 1
        origDispose()
      }
      return r
    }
    const createSandbox = () => {
      const r = createSandboxBrowserRouter()
      const origDispose = r.dispose.bind(r)
      r.dispose = () => {
        sandboxDisposed += 1
        origDispose()
      }
      return r
    }

    const view = render(<AppRoot createLiveRouter={createLive} createSandboxRouter={createSandbox} />)

    // Start on /landing -> enter sandbox (1st round)
    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('为 Agent 采集网页数据')
    await user.click(screen.getByRole('link', { name: '在线沙盒体验' }))
    expect(await screen.findByRole('region', { name: '只读在线沙盒状态条' })).toBeVisible()
    expect(window.location.pathname).toBe('/sandbox')
    expect(liveDisposed).toBe(1)

    // Exit sandbox back to /landing (1st round)
    await user.click(screen.getByRole('button', { name: '返回落地页' }))
    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('为 Agent 采集网页数据')
    expect(window.location.pathname).toBe('/landing')
    expect(sandboxDisposed).toBe(1)

    // Enter and exit sandbox again (2nd round)
    await user.click(screen.getByRole('link', { name: '在线沙盒体验' }))
    expect(await screen.findByRole('region', { name: '只读在线沙盒状态条' })).toBeVisible()
    expect(liveDisposed).toBe(2)

    await user.click(screen.getByRole('button', { name: '返回落地页' }))
    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('为 Agent 采集网页数据')
    expect(sandboxDisposed).toBe(2)

    // Unmount releases the final active router and AppRoot popstate listener
    view.unmount()
    expect(liveDisposed).toBe(3)
    expect(activePopstateListeners).toBe(0)
    expect(fetchSpy).not.toHaveBeenCalled()

    addSpy.mockRestore()
    removeSpy.mockRestore()
    window.history.replaceState(null, '', '/')
  })
})
