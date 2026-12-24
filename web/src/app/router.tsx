import { Navigate, createBrowserRouter, createMemoryRouter, type RouteObject } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Skeleton } from '@/components/ui/skeleton'
import { AppShell } from './app-shell'
import { AuthGate, SandboxGate } from '@/features/auth/auth-gate'
import { LegacyExperienceRedirect } from './legacy-experience'
import { SANDBOX_BASE_PATH } from '@/sandbox/sandbox-mode'

function RouteFallback() {
  const { t } = useTranslation('common')
  return <div role="status" className="page-frame" aria-label={t('aria.pageLoading')}><Skeleton className="h-8 w-56" /><Skeleton className="mt-5 h-36 w-full" /></div>
}

export const workspaceRoutes: RouteObject[] = [
  {
    path: '/proposals/:proposalId?',
    lazy: async () => ({ Component: (await import('@/features/proposals/proposals-page')).ProposalsPage }),
  },
  {
    path: '/collections',
    lazy: async () => ({ Component: (await import('@/features/collections/collections-page')).CollectionsPage }),
  },
  {
    path: '/collections/new',
    lazy: async () => ({ Component: (await import('@/features/collections/new-collection-page')).NewCollectionPage }),
  },
  {
    path: '/collections/:collectionId',
    lazy: async () => ({ Component: (await import('@/features/collections/collection-page')).CollectionPage }),
  },
  {
    index: true,
    lazy: async () => ({ Component: (await import('@/features/home/home-page')).HomePage }),
  },
  {
    path: '/collectors',
    lazy: async () => ({ Component: (await import('@/features/collectors/collectors-page')).CollectorsPage }),
  },
  {
    path: '/collectors/new',
    lazy: async () => ({ Component: (await import('@/features/collectors/new-collector-page')).NewCollectorPage }),
  },
  {
    path: '/collectors/:collectorId',
    lazy: async () => ({ Component: (await import('@/features/collectors/collector-page')).CollectorPage }),
  },
  {
    path: '/runs',
    lazy: async () => ({ Component: (await import('@/features/runs/runs-page')).RunsPage }),
  },
  {
    path: '/runs/:runId',
    lazy: async () => ({ Component: (await import('@/features/runs/run-page')).RunPage }),
  },
  {
    path: '/ai-runs/:aiRunId',
    lazy: async () => ({ Component: (await import('@/features/runs/ai-run-page')).AiRunPage }),
  },
  {
    path: '/items',
    lazy: async () => ({ Component: (await import('@/features/items/items-page')).ItemsPage }),
  },
  {
    path: '/items/:itemId',
    lazy: async () => ({ Component: (await import('@/features/items/item-page')).ItemPage }),
  },
  {
    path: '/settings',
    lazy: async () => ({ Component: (await import('@/features/settings/settings-page')).SettingsPage }),
  },
  { path: '*', element: <Navigate to="/" replace /> },
]

export const sandboxRouteTree: RouteObject[] = [
  {
    element: <SandboxGate><AppShell /></SandboxGate>,
    HydrateFallback: RouteFallback,
    children: workspaceRoutes,
  },
]

export function createSandboxBrowserRouter() {
  return createBrowserRouter(sandboxRouteTree, { basename: SANDBOX_BASE_PATH })
}

export function createSandboxMemoryRouter(initialEntries: string[] = ['/']) {
  return createMemoryRouter(sandboxRouteTree, { initialEntries })
}

export const liveRouteTree: RouteObject[] = [
  {
    path: '/landing',
    HydrateFallback: RouteFallback,
    lazy: async () => ({ Component: (await import('@/features/landing/landing')).Landing }),
  },
  { path: '/experience.html', element: <LegacyExperienceRedirect /> },
  {
    element: <AuthGate><AppShell /></AuthGate>,
    HydrateFallback: RouteFallback,
    children: workspaceRoutes,
  },
]

export function createLiveBrowserRouter() {
  return createBrowserRouter(liveRouteTree)
}

// Route table reference for tests without eagerly attaching a browser popstate listener.
export const router = { routes: liveRouteTree }
