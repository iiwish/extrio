import { StrictMode, useEffect, useMemo, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { RouterProvider } from 'react-router-dom'
import './index.css'
import '@/i18n'
import { createAppQueryClient, Providers } from '@/app/providers'
import { createLiveBrowserRouter, createSandboxBrowserRouter } from '@/app/router'
import { isSandboxPath, setSandboxActive } from '@/sandbox/sandbox-mode'

function AppRoot() {
  const [sandbox, setSandbox] = useState(() => {
    const initial = isSandboxPath(window.location.pathname)
    setSandboxActive(initial)
    return initial
  })

  useEffect(() => {
    const sync = () => {
      const next = isSandboxPath(window.location.pathname)
      setSandboxActive(next)
      setSandbox(next)
    }
    window.addEventListener('popstate', sync)
    window.addEventListener('extrio:mode-change', sync)
    return () => {
      window.removeEventListener('popstate', sync)
      window.removeEventListener('extrio:mode-change', sync)
    }
  }, [])

  const sandboxClient = useMemo(() => (sandbox ? createAppQueryClient() : undefined), [sandbox])
  const sandboxRouter = useMemo(() => (sandbox ? createSandboxBrowserRouter() : undefined), [sandbox])
  const liveRouter = useMemo(() => (!sandbox ? createLiveBrowserRouter() : undefined), [sandbox])

  if (sandbox && sandboxClient && sandboxRouter) {
    return (
      <Providers key="sandbox" client={sandboxClient}>
        <RouterProvider router={sandboxRouter} />
      </Providers>
    )
  }

  return (
    <Providers key="live">
      <RouterProvider router={liveRouter!} />
    </Providers>
  )
}

async function enableMocking() {
  if (import.meta.env.VITE_ENABLE_MOCKS !== 'true') return
  const { worker } = await import('@/api/browser')
  return worker.start({ onUnhandledRequest: 'bypass' })
}

enableMocking().then(() => {
  createRoot(document.getElementById('root')!).render(
    <StrictMode>
      <AppRoot />
    </StrictMode>,
  )
})
