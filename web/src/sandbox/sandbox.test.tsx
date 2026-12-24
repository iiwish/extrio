import { StrictMode } from 'react'
import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { RouterProvider } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiRequestError, api, downloadEvidenceBundle, exportItemsDownload } from '@/api/client'
import { AppRoot } from '@/app/app-root'
import { createAppQueryClient, Providers } from '@/app/providers'
import { createLiveBrowserRouter, createSandboxBrowserRouter, createSandboxMemoryRouter } from '@/app/router'
import { setAppLanguage } from '@/i18n/language'
import { getSandboxDataset } from './sandbox-data'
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

  it('uses strictly neutral Release Notes & Security Advisories data in both zh and en with identical resource IDs and zero restricted keywords', () => {
    const zhDataset = getSandboxDataset('zh')
    const enDataset = getSandboxDataset('en')

    for (const dataset of [zhDataset, enDataset]) {
      const serialized = JSON.stringify(dataset)
      expect(serialized).not.toMatch(/标讯|招标|采购|tender|procurement/i)
    }

    expect(zhDataset.collections.map((c) => c.id)).toEqual(enDataset.collections.map((c) => c.id))
    expect(zhDataset.collectors.map((c) => c.id)).toEqual(enDataset.collectors.map((c) => c.id))
    expect(zhDataset.items.map((i) => i.id)).toEqual(enDataset.items.map((i) => i.id))
    expect(zhDataset.proposals.map((p) => p.id)).toEqual(enDataset.proposals.map((p) => p.id))
    expect(zhDataset.runs.map((r) => r.id)).toEqual(enDataset.runs.map((r) => r.id))
    expect(zhDataset.accessProfiles.map((p) => p.id)).toEqual(enDataset.accessProfiles.map((p) => p.id))
  })

  it('renders Chinese sandbox data across Overview, Collections, Sources, Items, Proposals, Runs, and Settings with zero real fetch calls', async () => {
    const user = userEvent.setup()
    renderSandbox('/')

    // Sandbox banner & Overview
    const banner = await screen.findByRole('region', { name: '只读在线沙盒状态条' })
    expect(within(banner).getByText('只读在线沙盒')).toBeVisible()
    expect((await screen.findAllByText('Kubernetes 上游版本发布源')).length).toBeGreaterThan(0)
    expect(screen.getByText('1,284')).toBeVisible()

    // Switch to Collections
    await user.click(screen.getByRole('link', { name: '采集需求' }))
    expect(await screen.findByText('云原生基础设施版本发布日志')).toBeVisible()

    // Switch to Sources (Collectors) and open a source detail
    await user.click(screen.getByRole('link', { name: '采集来源' }))
    expect(await screen.findByText('OpenSSL 官方安全公告源')).toBeVisible()
    await user.click(screen.getByRole('link', { name: /OpenSSL 官方安全公告源/ }))
    expect(await screen.findByText('https://openssl-library.org/news/secadv/')).toBeVisible()

    // Switch to Items and inspect accepted + rejected PDF diagnostic item
    await user.click(screen.getByRole('link', { name: '数据' }))
    expect((await screen.findAllByText('Kubernetes v1.32.2 补丁版本发布说明')).length).toBeGreaterThan(0)
    const rejectedButton = await screen.findByRole('button', { name: /OpenSSL 3\.4 签名版 PDF 安全通告/ })
    await user.click(rejectedButton)
    expect(await screen.findByText(/DOCUMENT_RESOLUTION_OCR_DISABLED：PDF 附件为扫描签名图像/)).toBeVisible()
    expect(screen.getByRole('button', { name: /导出/ })).toBeDisabled()

    // Switch to Proposals and inspect structured diff + runtimeLlmCalls: 0
    await user.click(screen.getByRole('link', { name: /提案/ }))
    expect((await screen.findAllByText(/extrio-release-watcher/)).length).toBeGreaterThan(0)
    expect(await screen.findByText(/针对 OpenSSL 3\.4 安全公告页面更新详情页选择器/)).toBeVisible()
    expect(await screen.findByText(/runtimeLlmCalls · 0/)).toBeVisible()
    expect(screen.getByText(/当前为只读在线沙盒/)).toBeVisible()

    // Switch to Runs
    await user.click(screen.getByRole('link', { name: '运行' }))
    expect(await screen.findByText('OpenSSL 官方安全公告源')).toBeVisible()

    // Switch to Settings (Access Profiles + MCP guide & read-only tokens)
    await user.click(screen.getByRole('link', { name: '设置' }))
    const accessTab = await screen.findByRole('tab', { name: '访问配置' })
    await user.click(accessTab)
    expect(await screen.findByText(/上游发布源只读令牌/)).toBeVisible()
    const tokensTab = await screen.findByRole('tab', { name: '令牌' })
    await user.click(tokensTab)
    expect(await screen.findByText('extrio-release-watcher')).toBeVisible()
    expect(screen.getByRole('button', { name: '新建令牌' })).toBeDisabled()

    // Verify Quickstart modal opens cleanly
    await user.click(within(banner).getByRole('button', { name: /本地 1 分钟启动/ }))
    expect(await screen.findByText('1 分钟本地启动 Extrio')).toBeVisible()

    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('switches sandbox dataset live between English and Chinese without any network fetch', async () => {
    const user = userEvent.setup()
    setAppLanguage('en')
    renderSandbox('/')

    // Starts in English with English fixture data
    expect((await screen.findAllByText('Kubernetes Upstream Releases')).length).toBeGreaterThan(0)
    expect((await screen.findAllByText('OpenSSL Security Advisories')).length).toBeGreaterThan(0)

    // Switch to Chinese live on Overview
    act(() => {
      setAppLanguage('zh')
    })
    expect((await screen.findAllByText('Kubernetes 上游版本发布源')).length).toBeGreaterThan(0)
    expect((await screen.findAllByText('OpenSSL 官方安全公告源')).length).toBeGreaterThan(0)

    // Navigate to Items in Chinese, open rejected PDF detail, then switch back to English live
    await user.click(screen.getByRole('link', { name: '数据' }))
    expect((await screen.findAllByText('Kubernetes v1.32.2 补丁版本发布说明')).length).toBeGreaterThan(0)
    await user.click(await screen.findByRole('button', { name: /OpenSSL 3\.4 签名版 PDF 安全通告/ }))
    expect(await screen.findByText(/PDF 附件为扫描签名图像且不含内嵌文本层/)).toBeVisible()

    act(() => {
      setAppLanguage('en')
    })
    expect((await screen.findAllByText('Kubernetes v1.32.2 Patch Release')).length).toBeGreaterThan(0)
    expect(await screen.findByText(/PDF attachment contains scanned signature image without embedded text layer/)).toBeVisible()

    // Navigate to Proposals in English, then switch to Chinese live
    await user.click(screen.getByRole('link', { name: /Proposals/ }))
    expect(await screen.findByText(/Updated detail selector for OpenSSL 3\.4 advisory pages/)).toBeVisible()

    act(() => {
      setAppLanguage('zh')
    })
    expect(await screen.findByText(/针对 OpenSSL 3\.4 安全公告页面更新详情页选择器/)).toBeVisible()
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

  it('disposes browser routers under StrictMode across 4 sandbox round-trips without leaking popstate listeners', async () => {
    const user = userEvent.setup()
    window.history.replaceState(null, '', '/landing')

    let liveCreated = 0
    let liveDisposed = 0
    let sandboxCreated = 0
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
      liveCreated += 1
      const r = createLiveBrowserRouter()
      const origDispose = r.dispose.bind(r)
      r.dispose = () => {
        liveDisposed += 1
        origDispose()
      }
      return r
    }
    const createSandbox = () => {
      sandboxCreated += 1
      const r = createSandboxBrowserRouter()
      const origDispose = r.dispose.bind(r)
      r.dispose = () => {
        sandboxDisposed += 1
        origDispose()
      }
      return r
    }

    const view = render(
      <StrictMode>
        <AppRoot createLiveRouter={createLive} createSandboxRouter={createSandbox} />
      </StrictMode>,
    )

    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('为 Agent 采集网页数据')
    const baselineListeners = activePopstateListeners
    expect(baselineListeners).toBeGreaterThan(0)

    for (let round = 0; round < 4; round += 1) {
      await user.click(screen.getByRole('link', { name: 'Live Sandbox 在线只读体验' }))
      expect(await screen.findByRole('region', { name: '只读在线沙盒状态条' })).toBeVisible()
      expect(window.location.pathname).toBe('/sandbox')
      expect(activePopstateListeners).toBe(baselineListeners)

      await user.click(screen.getByRole('button', { name: '返回落地页' }))
      expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('为 Agent 采集网页数据')
      expect(window.location.pathname).toBe('/landing')
      expect(activePopstateListeners).toBe(baselineListeners)
    }

    view.unmount()
    expect(liveDisposed).toBe(liveCreated)
    expect(sandboxDisposed).toBe(sandboxCreated)
    expect(activePopstateListeners).toBe(0)
    expect(fetchSpy).not.toHaveBeenCalled()

    addSpy.mockRestore()
    removeSpy.mockRestore()
    window.history.replaceState(null, '', '/')
  })
})
