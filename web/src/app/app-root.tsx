import { useEffect, useMemo, useState } from 'react'
import { RouterProvider } from 'react-router-dom'
import { createAppQueryClient, Providers } from './providers'
import { createLiveBrowserRouter, createSandboxBrowserRouter } from './router'
import { isSandboxPath, setSandboxActive } from '@/sandbox/sandbox-mode'

type AppRouter = ReturnType<typeof createLiveBrowserRouter>

export interface AppRootProps {
  createLiveRouter?: () => AppRouter
  createSandboxRouter?: () => AppRouter
}

export function AppRoot({
  createLiveRouter = createLiveBrowserRouter,
  createSandboxRouter = createSandboxBrowserRouter,
}: AppRootProps = {}) {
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

  const activeRouter = useMemo(
    () => (sandbox ? createSandboxRouter() : createLiveRouter()),
    [sandbox, createLiveRouter, createSandboxRouter],
  )
  const sandboxClient = useMemo(() => (sandbox ? createAppQueryClient() : undefined), [sandbox])

  useEffect(() => () => {
    activeRouter.dispose()
  }, [activeRouter])

  useEffect(() => () => {
    sandboxClient?.clear()
  }, [sandboxClient])

  if (sandbox && sandboxClient) {
    return (
      <Providers key="sandbox" client={sandboxClient}>
        <RouterProvider router={activeRouter} />
      </Providers>
    )
  }

  return (
    <Providers key="live">
      <RouterProvider router={activeRouter} />
    </Providers>
  )
}
