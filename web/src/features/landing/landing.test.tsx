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
