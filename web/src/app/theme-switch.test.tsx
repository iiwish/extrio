import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import { ThemeSwitch } from './theme-switch'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  localStorage.removeItem('extrio.theme')
  document.documentElement.classList.remove('dark')
  delete document.documentElement.dataset.preference
  delete document.documentElement.dataset.theme
})

it('persists manual choices and resumes live system changes', async () => {
  const media = Object.assign(new EventTarget(), { matches: true })
  vi.stubGlobal('matchMedia', () => media)
  const user = userEvent.setup()
  render(<ThemeSwitch />)
  const root = document.documentElement
  expect(root).toHaveClass('dark')
  await user.click(screen.getByRole('button', { name: '亮色' }))
  expect(root.dataset.theme).toBe('light')
  expect(localStorage.getItem('extrio.theme')).toBe('light')
  await user.click(screen.getByRole('button', { name: '暗色' }))
  expect(root).toHaveClass('dark')
  await user.click(screen.getByRole('button', { name: '跟随系统' }))
  media.matches = false
  media.dispatchEvent(new Event('change'))
  expect(root.dataset.theme).toBe('light')
})
