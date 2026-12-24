import type { QueryClient } from '@tanstack/react-query'
import { useEffect, useState, useSyncExternalStore } from 'react'
import { RouterProvider } from 'react-router-dom'
import { createAppQueryClient, Providers } from './providers'
import { createLiveBrowserRouter, createSandboxBrowserRouter } from './router'
import { isSandboxPath, setSandboxActive } from '@/sandbox/sandbox-mode'

type AppRouter = ReturnType<typeof createLiveBrowserRouter>

export interface AppRootProps {
  createLiveRouter?: () => AppRouter
  createSandboxRouter?: () => AppRouter
}

interface ActiveSession {
  sandbox: boolean
  router: AppRouter
  client?: QueryClient
}

function createSessionStore() {
  let current: ActiveSession | null = null
  const listeners = new Set<() => void>()
  const emit = () => {
    for (const listener of listeners) listener()
  }
  return {
    subscribe(listener: () => void) {
      listeners.add(listener)
      return () => {
        listeners.delete(listener)
      }
    },
    getSnapshot: () => current,
    set(next: ActiveSession | null) {
      current = next
      emit()
    },
  }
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
  const [store] = useState(createSessionStore)
  const active = useSyncExternalStore(store.subscribe, store.getSnapshot, store.getSnapshot)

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

  useEffect(() => {
    const router = sandbox ? createSandboxRouter() : createLiveRouter()
    const client = sandbox ? createAppQueryClient() : undefined
    store.set({ sandbox, router, client })
    return () => {
      router.dispose()
      client?.clear()
      store.set(null)
    }
  }, [sandbox, createLiveRouter, createSandboxRouter, store])

  if (!active || active.sandbox !== sandbox) {
    return null
  }

  if (active.sandbox && active.client) {
    return (
      <Providers key="sandbox" client={active.client}>
        <RouterProvider router={active.router} />
      </Providers>
    )
  }

  return (
    <Providers key="live">
      <RouterProvider router={active.router} />
    </Providers>
  )
}
