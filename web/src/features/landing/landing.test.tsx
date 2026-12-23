import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { RouterProvider, createMemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { api } from '@/api/client'
import { router } from '@/app/router'
import { setAppLanguage } from '@/i18n/language'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  setAppLanguage('zh')
})

it('opens the public landing route without auth and switches languages and stages', async () => {
  const auth = vi.spyOn(api, 'authState')
  const user = userEvent.setup()
  const memory = createMemoryRouter(router.routes, { initialEntries: ['/landing'] })
  render(<RouterProvider router={memory} />)
  expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('为 Agent 采集网页数据')
  await user.click(screen.getByRole('button', { name: 'English' }))
  expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Web data for agents.')
  expect(screen.getByRole('link', { name: 'Console' })).toHaveAttribute('href', '/login')
  await user.click(screen.getByRole('button', { name: /Parquet/ }))
  expect(screen.getByText(/SELECT title/)).toBeVisible()
  await user.click(screen.getByRole('button', { name: '中文' }))
  expect(screen.getByRole('link', { name: '进入控制台' })).toBeVisible()
  expect(auth).not.toHaveBeenCalled()
})

it('links to MCP setup and copies the displayed config and localized prompt', async () => {
  const user = userEvent.setup()
  render(<RouterProvider router={createMemoryRouter(router.routes, { initialEntries: ['/landing'] })} />)
  expect(await screen.findByText('reprocess_rejected')).toBeInTheDocument()
  expect(await screen.findByRole('link', { name: 'MCP 接入' })).toHaveAttribute('href', '#mcp')
  expect(screen.getByText(/get_data_freshness · get_operational_diagnostics/).parentElement).toHaveTextContent('read:all')
  await user.click(screen.getByRole('button', { name: '复制配置' }))
  expect(JSON.parse(await navigator.clipboard.readText()).mcpServers.extrio).toEqual({
    command: 'extrio-mcp', args: ['--transport', 'stdio'], env: { EXTRIO_API_BASE_URL: 'http://127.0.0.1:8000' },
  })
  expect(screen.getByText('已复制')).toBeVisible()
  await user.click(screen.getByRole('button', { name: 'English' }))
  await user.click(screen.getByRole('button', { name: 'Agent setup prompt' }))
  await user.click(screen.getByRole('button', { name: 'Copy prompt' }))
  const prompt = await navigator.clipboard.readText()
  expect(prompt).toContain('human approval')
  expect(prompt).toContain('query_analytics_sql')
  expect(prompt).toContain('EXTRIO_API_TOKEN')
  expect(screen.getByText('Copied')).toBeVisible()
})
