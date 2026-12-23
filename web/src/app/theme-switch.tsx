import { DropdownMenu, DropdownMenuContent, DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'
import { Monitor, Moon, Sun } from 'lucide-react'
import { createContext, useContext, useEffect, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'

const modes = [['light', Sun], ['dark', Moon], ['system', Monitor]] as const
type Mode = typeof modes[number][0]

const ThemeContext = createContext<{ mode: Mode, choose: (mode: Mode) => void }>({
  mode: 'system', choose: () => {},
})

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [mode, setMode] = useState<Mode>(() =>
    modes.find(([value]) => value === document.documentElement.dataset.preference)?.[0] ?? 'system')

  useEffect(() => {
    function sync(event: StorageEvent) {
      if (event.storageArea && event.storageArea !== localStorage) return
      if (event.key !== null && event.key !== 'extrio.theme') return
      setMode(event.newValue === 'dark' || event.newValue === 'light' ? event.newValue : 'system')
    }
    window.addEventListener('storage', sync)
    return () => window.removeEventListener('storage', sync)
  }, [])

  useEffect(() => {
    const media = window.matchMedia?.('(prefers-color-scheme: dark)')
    function apply() {
      const root = document.documentElement
      const dark = mode === 'system' ? media?.matches === true : mode === 'dark'
      root.dataset.preference = mode
      root.dataset.theme = dark ? 'dark' : 'light'
      root.classList.toggle('dark', dark)
    }
    apply()
    if (mode === 'system') {
      media?.addEventListener('change', apply)
      return () => media?.removeEventListener('change', apply)
    }
  }, [mode])

  function choose(value: Mode) {
    setMode(value)
    try { localStorage.setItem('extrio.theme', value) } catch { /* Storage may be disabled. */ }
  }

  return <ThemeContext.Provider value={{ mode, choose }}>{children}</ThemeContext.Provider>
}

export function ThemeSwitch() {
  const { t } = useTranslation('common')
  const { mode, choose } = useContext(ThemeContext)
  const Icon = modes.find(([value]) => value === mode)?.[1] ?? Monitor
  const label = `${t('theme.label')} · ${t('theme.' + mode)}`
  return <DropdownMenu>
    <DropdownMenuTrigger asChild>
      <button type="button" className="theme-switch" title={label} aria-label={label}>
        <Icon size={16} aria-hidden="true" />
      </button>
    </DropdownMenuTrigger>
    <DropdownMenuContent side="top" align="end" aria-label={t('theme.label')}>
      <DropdownMenuRadioGroup value={mode} onValueChange={value => choose(value as Mode)}>
        {modes.map(([value, ModeIcon]) => <DropdownMenuRadioItem key={value} value={value}>
          <ModeIcon aria-hidden="true" />{t('theme.' + value)}
        </DropdownMenuRadioItem>)}
      </DropdownMenuRadioGroup>
    </DropdownMenuContent>
  </DropdownMenu>
}
