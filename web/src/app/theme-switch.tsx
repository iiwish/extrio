import { Monitor, Moon, Sun } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'

const modes = [['light', Sun], ['dark', Moon], ['system', Monitor]] as const
type Mode = typeof modes[number][0]

export function ThemeSwitch() {
  const { t } = useTranslation('common')
  const [mode, setMode] = useState<Mode>(() =>
    modes.find(([value]) => value === document.documentElement.dataset.preference)?.[0] ?? 'system')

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

  return <div role="group" className="theme-switch" aria-label={t('theme.label')}>
    {modes.map(([value, Icon]) => <button key={value} type="button"
      title={t('theme.' + value)} aria-label={t('theme.' + value)}
      aria-pressed={mode === value} onClick={() => choose(value)}>
      <Icon size={16} aria-hidden="true" />
    </button>)}
  </div>
}
