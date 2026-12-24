import { cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { RouterProvider, createMemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { api } from '@/api/client'
import { router } from '@/app/router'
import { ALL_MCP_TOOLS } from '@/components/mcp-guide'
import { setAppLanguage } from '@/i18n/language'
import { setSandboxActive } from '@/sandbox/sandbox-mode'

afterEach(() => {
  setSandboxActive(false)
  cleanup()
  vi.restoreAllMocks()
  setAppLanguage('zh')
})

it('opens the public landing route without auth, converges topnav to GitHub + Live Sandbox, and switches languages and stages', async () => {
  const auth = vi.spyOn(api, 'authState')
  const user = userEvent.setup()
  const memory = createMemoryRouter(router.routes, { initialEntries: ['/landing'] })
  render(<RouterProvider router={memory} />)
  expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('为 Agent 采集网页数据')
  expect(screen.getByText('v1.0.2 · 自托管数据基础设施')).toBeVisible()
  expect(screen.getAllByRole('link', { name: /复制给 Agent 一键启动/ })[0]).toHaveAttribute('href', '#mcp')

  const nav = screen.getByRole('navigation', { name: '主导航' })
  expect(within(nav).queryByRole('link', { name: /进入控制台|Console/i })).not.toBeInTheDocument()
  const githubLink = within(nav).getByRole('link', { name: '访问 Extrio GitHub 仓库' })
  expect(githubLink).toHaveAttribute('href', 'https://github.com/iiwish/extrio')
  expect(githubLink).toHaveAttribute('target', '_blank')
  expect(githubLink).toHaveAttribute('rel', 'noopener noreferrer')
  expect(githubLink).toHaveAttribute('title', 'GitHub')
  expect(within(nav).getByRole('link', { name: '在线沙盒体验' })).toHaveAttribute('href', '/sandbox')
  expect(document.querySelector('a[href="/login"]')).toBeNull()

  await user.click(screen.getByRole('button', { name: 'English' }))
  expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Web data for agents.')
  const enNav = screen.getByRole('navigation', { name: 'Main navigation' })
  expect(within(enNav).queryByRole('link', { name: /Console/i })).not.toBeInTheDocument()
  expect(within(enNav).getByRole('link', { name: 'Visit Extrio on GitHub' })).toHaveAttribute('href', 'https://github.com/iiwish/extrio')
  expect(within(enNav).getByRole('link', { name: 'Live Sandbox' })).toHaveAttribute('href', '/sandbox')

  await user.click(screen.getByRole('button', { name: /Parquet/ }))
  expect(screen.getByText(/SELECT title/)).toBeVisible()
  await user.click(screen.getByRole('button', { name: '中文' }))
  expect(within(screen.getByRole('navigation', { name: '主导航' })).getByRole('link', { name: '在线沙盒体验' })).toBeVisible()
  expect(auth).not.toHaveBeenCalled()
})

it('defaults landing MCP guide to local launch prompt, switches scenarios and lists all 31 tools', async () => {
  const user = userEvent.setup()
  render(<RouterProvider router={createMemoryRouter(router.routes, { initialEntries: ['/landing'] })} />)
  expect(await screen.findByRole('link', { name: 'MCP 接入' })).toHaveAttribute('href', '#mcp')
  expect(screen.getByRole('button', { name: '本机一键启动并接入' })).toHaveAttribute('aria-pressed', 'true')

  await user.click(screen.getByRole('button', { name: '复制提示词' }))
  const bootstrapPrompt = await navigator.clipboard.readText()
  expect(bootstrapPrompt).toContain('https://github.com/iiwish/extrio')
  expect(bootstrapPrompt).toContain('extrio quickstart --dry-run')
  expect(bootstrapPrompt).toContain('docker-compose.quickstart.yml')
  expect(bootstrapPrompt).toContain('whoami')
  expect(bootstrapPrompt).toContain('list_collections')
  expect(screen.getByText('已复制')).toBeVisible()

  await user.click(screen.getByRole('button', { name: 'MCP JSON' }))
  await user.click(screen.getByRole('button', { name: '复制配置' }))
  expect(JSON.parse(await navigator.clipboard.readText()).mcpServers.extrio).toEqual({
    command: 'extrio-mcp', args: ['--transport', 'stdio'], env: { EXTRIO_API_BASE_URL: 'http://127.0.0.1:8000' },
  })

  await user.click(screen.getByRole('button', { name: 'English' }))
  await user.click(screen.getByRole('button', { name: 'Connect existing instance' }))
  await user.click(screen.getByRole('button', { name: 'Copy prompt' }))
  const prompt = await navigator.clipboard.readText()
  expect(prompt).toContain('human approval')
  expect(prompt).toContain('query_analytics_sql')
  expect(prompt).toContain('create_collector(collection_id=...)')
  expect(prompt).toContain('EXTRIO_API_TOKEN')
  expect(screen.getByText('Copied')).toBeVisible()

  expect(ALL_MCP_TOOLS).toHaveLength(31)
  for (const tool of ALL_MCP_TOOLS) {
    expect(screen.getByText(tool)).toBeInTheDocument()
  }
})
