import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { RuntimeDiagnosticsSection } from './runtime-diagnostics'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

it('shows deployment mismatch and real queue counts without exposing paths', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ ready: false, reason: 'worker_deployment_mismatch', liveWorkers: 1, mismatchedWorkers: 1, workers: [{ id: 'worker_test', deploymentMatches: false, lastSeen: '2026-09-10T00:00:00Z' }], queue: { queuedJobs: 3, runningJobs: 1, oldestDueSeconds: 42 }, heartbeatMaxAgeSeconds: 20, checkedAt: '2026-09-10T00:00:00Z' }), { headers: { 'Content-Type': 'application/json' } })))
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><RuntimeDiagnosticsSection /></QueryClientProvider>)
  expect(await screen.findByText('Worker 部署不一致')).toBeInTheDocument()
  expect(screen.getByText('worker_test')).not.toBeVisible()
  screen.getByText('查看详细诊断').click()
  expect(screen.getByText('worker_test')).toBeVisible()
  expect(screen.getByText('42 秒')).toBeInTheDocument()
})

it('reports live slot use and proxy cooldowns', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => Response.json(url.endsWith('/proxy-pools') ? { items: [{}] } : {
    ready: true, slots: { http: { used: 2, limit: 8 }, browser: { used: 1, limit: 2 }, ai: { used: 0, limit: 2 } },
    proxyHealth: { degraded: 1, tripped: 3 },
  })))
  render(<QueryClientProvider client={new QueryClient()}><RuntimeDiagnosticsSection /></QueryClientProvider>)
  expect(await screen.findByText(/HTTP 2\/8 · 浏览器 1\/2 · AI 0\/2/)).toBeVisible()
  expect(screen.getByText(/降级 1 · 熔断冷却 3/)).toBeVisible()
})

it.each([
  [false, false, 'OCR 未配置'],
  [true, false, 'OCR 已配置但未启用'],
  [true, true, 'OCR 已启用'],
] as const)('shows only OCR status for configured=%s enabled=%s', async (configured, enabled, label) => {
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ ready: true, ocr: { configured, enabled, url: 'private-url', token: 'secret-key' } })))
  render(<QueryClientProvider client={new QueryClient()}><RuntimeDiagnosticsSection /></QueryClientProvider>)
  expect(await screen.findByText(label)).toBeVisible()
  expect(document.body).not.toHaveTextContent(/private-url|secret-key/)
})
