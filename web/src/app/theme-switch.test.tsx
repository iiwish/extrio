import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import { act } from 'react'
import { Switch } from '@/components/ui/switch'
import { Providers } from './providers'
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
  render(<Providers><ThemeSwitch /></Providers>)
  const root = document.documentElement
  expect(root).toHaveClass('dark')
  const trigger = screen.getByRole('button', { name: '主题 · 跟随系统' })
  expect(screen.getAllByRole('button')).toHaveLength(1)
  async function choose(name: string) {
    await user.click(trigger)
    await user.click(await screen.findByRole('menuitemradio', { name }))
    expect(trigger).toHaveAccessibleName('主题 · ' + name)
  }
  await choose('亮色')
  expect(root.dataset.theme).toBe('light')
  expect(localStorage.getItem('extrio.theme')).toBe('light')
  await choose('暗色')
  expect(root).toHaveClass('dark')
  await choose('跟随系统')
  media.matches = false
  media.dispatchEvent(new Event('change'))
  expect(root.dataset.theme).toBe('light')
})

it('tracks system and cross-tab preferences without a mounted theme switch', () => {
  const media = Object.assign(new EventTarget(), { matches: false })
  vi.stubGlobal('matchMedia', () => media)
  render(<Providers><Switch checked /></Providers>)
  const root = document.documentElement
  const sync = (newValue: string | null) => act(() => {
    window.dispatchEvent(new StorageEvent('storage', { key: 'extrio.theme', newValue }))
  })
  media.matches = true
  media.dispatchEvent(new Event('change'))
  expect(root).toHaveClass('dark')
  expect(document.querySelector('[data-slot="switch-thumb"]')).toHaveClass('dark:data-checked:bg-primary-foreground')
  sync('light')
  expect(root.dataset.theme).toBe('light')
  sync(null)
  expect(root.dataset.theme).toBe('dark')
})
