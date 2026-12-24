import i18next from 'i18next'
import type { PlatformError } from '@/api/types'
import {
  getSandboxDataset,
  resolveSandboxLocale,
  sandboxCollectionDetail,
  sandboxDatasetSummary,
  sandboxRunEvidence,
} from './sandbox-data'

export function sandboxReadOnlyError(): PlatformError {
  return {
    code: 'FORBIDDEN' as PlatformError['code'],
    message: i18next.t('common:sandbox.readOnlyNotice', {
      defaultValue: 'Read-only Live Sandbox — run `extrio quickstart` locally for full read/write execution.',
    }),
    requestId: 'sandbox_read_only',
    retryable: false,
    details: { reason: 'sandbox_read_only' },
  }
}

function paginate<T>(items: T[], params: URLSearchParams) {
  const page = Math.max(1, Number(params.get('page') ?? 1) || 1)
  const pageSize = Math.max(1, Number(params.get('limit') ?? 50) || 50)
  const total = items.length
  const totalPages = Math.max(1, Math.ceil(total / pageSize))
  const safePage = Math.min(page, totalPages)
  const start = (safePage - 1) * pageSize
  return {
    items: items.slice(start, start + pageSize),
    total,
    pagination: { page: safePage, pageSize, total, totalPages },
  }
}

function matchesSearch(haystack: string, q: string | null): boolean {
  if (!q || !q.trim()) return true
  return haystack.toLowerCase().includes(q.trim().toLowerCase())
}

export function resolveSandboxRequest<T>(path: string, init?: RequestInit): { ok: true; data: T } | { ok: false; error: PlatformError; status: number } {
  const method = (init?.method ?? 'GET').toUpperCase()
  if (method !== 'GET') {
    return { ok: false, error: sandboxReadOnlyError(), status: 403 }
  }

  const locale = resolveSandboxLocale()
  const dataset = getSandboxDataset(locale)

  const url = new URL(path.startsWith('/') ? path : `/${path}`, 'http://sandbox.local')
  const pathname = url.pathname
  const params = url.searchParams

  if (pathname === '/auth/state') {
    return {
      ok: true,
      data: {
        authEnabled: false,
        setupRequired: false,
        authenticated: true,
        user: dataset.user,
      } as T,
    }
  }

  if (pathname === '/overview/summary') {
    return { ok: true, data: dataset.overviewSummary as T }
  }

  if (pathname === '/runtime') {
    return { ok: true, data: dataset.runtimeDiagnostics as T }
  }

  if (pathname === '/collections') {
    const status = params.get('status') ?? 'active'
    const q = params.get('q')
    const sort = params.get('sort')
    let list = dataset.collections.filter((c) => {
      if (status !== 'all' && c.status !== status) return false
      return matchesSearch(`${c.name} ${c.intent}`, q)
    })
    if (sort === 'updated_asc') {
      list = [...list].sort((a, b) => a.updatedAt.localeCompare(b.updatedAt))
    } else {
      list = [...list].sort((a, b) => b.updatedAt.localeCompare(a.updatedAt))
    }
    const paged = paginate(list, params)
    return {
      ok: true,
      data: {
        ...paged,
        counts: {
          active: dataset.collections.filter((c) => c.status === 'active').length,
          archived: dataset.collections.filter((c) => c.status === 'archived').length,
          all: dataset.collections.length,
        },
      } as T,
    }
  }

  const collectionSummaryMatch = pathname.match(/^\/collections\/([^/]+)\/summary$/)
  if (collectionSummaryMatch) {
    return { ok: true, data: sandboxDatasetSummary(decodeURIComponent(collectionSummaryMatch[1])) as T }
  }

  const collectionVersionsMatch = pathname.match(/^\/collections\/([^/]+)\/versions$/)
  if (collectionVersionsMatch) {
    const id = decodeURIComponent(collectionVersionsMatch[1])
    return { ok: true, data: { items: dataset.collectionVersions[id] ?? [] } as T }
  }

  const collectionSuggestionsMatch = pathname.match(/^\/collections\/([^/]+)\/field-suggestions$/)
  if (collectionSuggestionsMatch) {
    return { ok: true, data: { items: [] } as T }
  }

  const collectionDetailMatch = pathname.match(/^\/collections\/([^/]+)$/)
  if (collectionDetailMatch) {
    const detail = sandboxCollectionDetail(decodeURIComponent(collectionDetailMatch[1]), locale)
    if (!detail) {
      return {
        ok: false,
        status: 404,
        error: { code: 'COLLECTION_NOT_FOUND', message: 'Collection not found in sandbox.', requestId: 'sandbox_404', retryable: false },
      }
    }
    return { ok: true, data: detail as T }
  }

  if (pathname === '/collection-templates') {
    return { ok: true, data: { items: [] } as T }
  }

  if (pathname === '/collectors') {
    const lifecycle = params.get('lifecycle') ?? 'active'
    const view = params.get('view') ?? 'all'
    const q = params.get('q')
    const collectionId = params.get('collectionId')
    const list = dataset.collectors.filter((c) => {
      if (lifecycle !== 'all' && c.lifecycle !== lifecycle) return false
      if (collectionId && c.collectionId !== collectionId) return false
      if (view === 'attention' && (c.qualityBacklogCount ?? 0) === 0) return false
      if (view === 'published' && c.status !== 'published') return false
      return matchesSearch(`${c.name} ${c.sourceHost} ${c.sourceUrl} ${c.intent}`, q)
    })
    const paged = paginate(list, params)
    return {
      ok: true,
      data: {
        ...paged,
        latestRuns: dataset.runs,
        collections: dataset.collections.map((c) => ({ id: c.id, name: c.name, version: String(c.activeVersion?.versionNumber ?? c.latestVersionNumber ?? 1) })),
        counts: {
          all: dataset.collectors.length,
          attention: dataset.collectors.filter((c) => (c.qualityBacklogCount ?? 0) > 0).length,
          published: dataset.collectors.filter((c) => c.status === 'published').length,
        },
      } as T,
    }
  }

  const collectorSinksMatch = pathname.match(/^\/collectors\/([^/]+)\/sinks$/)
  if (collectorSinksMatch) {
    return { ok: true, data: { items: [], total: 0 } as T }
  }

  const collectorDeliveriesMatch = pathname.match(/^\/collectors\/([^/]+)\/deliveries$/)
  if (collectorDeliveriesMatch) {
    return { ok: true, data: { items: [], total: 0 } as T }
  }

  const collectorDetailMatch = pathname.match(/^\/collectors\/([^/]+)$/)
  if (collectorDetailMatch) {
    const id = decodeURIComponent(collectorDetailMatch[1])
    const found = dataset.collectors.find((c) => c.id === id)
    if (!found) {
      return {
        ok: false,
        status: 404,
        error: { code: 'COLLECTOR_NOT_FOUND', message: 'Source not found in sandbox.', requestId: 'sandbox_404', retryable: false },
      }
    }
    return { ok: true, data: found as T }
  }

  if (pathname === '/items') {
    const q = params.get('q')
    const decision = params.get('decision')
    const sourceHost = params.get('sourceHost')
    const collectorId = params.get('collectorId')
    const runId = params.get('runId')
    const list = dataset.items.filter((item) => {
      if (decision && item.decision !== decision) return false
      if (sourceHost && item.sourceHost !== sourceHost) return false
      if (collectorId && item.collectorId !== collectorId) return false
      if (runId && item.lineage.runId !== runId) return false
      return matchesSearch(`${item.title} ${item.sourceHost} ${item.collectorName} ${item.content ?? ''} ${item.rejectionReason ?? ''}`, q)
    })
    const paged = paginate(list, params)
    return {
      ok: true,
      data: {
        ...paged,
        facets: {
          sourceHosts: [...new Set(dataset.items.map((i) => i.sourceHost))],
          collectors: dataset.collectors.map((c) => ({ id: c.id, name: c.name })),
        },
      } as T,
    }
  }

  const itemDetailMatch = pathname.match(/^\/items\/([^/]+)$/)
  if (itemDetailMatch) {
    const id = decodeURIComponent(itemDetailMatch[1])
    const found = dataset.items.find((item) => item.id === id)
    if (!found) {
      return {
        ok: false,
        status: 404,
        error: { code: 'ITEM_NOT_FOUND', message: 'Item not found in sandbox.', requestId: 'sandbox_404', retryable: false },
      }
    }
    return { ok: true, data: found as T }
  }

  if (pathname === '/proposals') {
    const status = params.get('status')
    const list = dataset.proposals.filter((p) => !status || p.status === status)
    const paged = paginate(list, params)
    return { ok: true, data: paged as T }
  }

  const proposalDetailMatch = pathname.match(/^\/proposals\/([^/]+)$/)
  if (proposalDetailMatch) {
    const id = decodeURIComponent(proposalDetailMatch[1])
    const found = dataset.proposals.find((p) => p.id === id)
    if (!found) {
      return {
        ok: false,
        status: 404,
        error: { code: 'PROPOSAL_NOT_FOUND', message: 'Proposal not found in sandbox.', requestId: 'sandbox_404', retryable: false },
      }
    }
    return { ok: true, data: found as T }
  }

  if (pathname === '/runs') {
    const status = params.get('status') ?? 'all'
    const q = params.get('q')
    const list = dataset.runs.filter((run) => {
      if (status === 'attention' && run.status === 'succeeded') return false
      if (status === 'succeeded' && run.status !== 'succeeded') return false
      return matchesSearch(`${run.id} ${run.collectorName}`, q)
    })
    const paged = paginate(list, params)
    return {
      ok: true,
      data: {
        ...paged,
        counts: {
          all: dataset.runs.length,
          attention: dataset.runs.filter((r) => r.status !== 'succeeded').length,
          succeeded: dataset.runs.filter((r) => r.status === 'succeeded').length,
        },
      } as T,
    }
  }

  const runEvidenceMatch = pathname.match(/^\/runs\/([^/]+)\/evidence$/)
  if (runEvidenceMatch) {
    return { ok: true, data: sandboxRunEvidence(decodeURIComponent(runEvidenceMatch[1])) as T }
  }

  const runRecoveryMatch = pathname.match(/^\/runs\/([^/]+)\/recovery$/)
  if (runRecoveryMatch) {
    return { ok: true, data: null as T }
  }

  const runDetailMatch = pathname.match(/^\/runs\/([^/]+)$/)
  if (runDetailMatch) {
    const id = decodeURIComponent(runDetailMatch[1])
    const found = dataset.runs.find((r) => r.id === id)
    if (!found) {
      return {
        ok: false,
        status: 404,
        error: { code: 'RUN_NOT_FOUND', message: 'Run not found in sandbox.', requestId: 'sandbox_404', retryable: false },
      }
    }
    return { ok: true, data: found as T }
  }

  if (pathname === '/ai-runs') {
    const collectorId = params.get('collectorId')
    const q = params.get('q')
    const list = dataset.aiRuns.filter((r) => {
      if (collectorId && r.collectorId !== collectorId) return false
      return matchesSearch(`${r.id} ${r.collectorName}`, q)
    })
    const paged = paginate(list, params)
    return {
      ok: true,
      data: {
        ...paged,
        counts: { all: dataset.aiRuns.length, running: 0, review: 0, attention: 0 },
      } as T,
    }
  }

  const aiRunDetailMatch = pathname.match(/^\/ai-runs\/([^/]+)$/)
  if (aiRunDetailMatch) {
    const id = decodeURIComponent(aiRunDetailMatch[1])
    const found = dataset.aiRuns.find((r) => r.id === id)
    return { ok: true, data: (found ?? dataset.aiRuns[0]) as T }
  }

  const operationMatch = pathname.match(/^\/operations\/([^/]+)$/)
  if (operationMatch) {
    const id = decodeURIComponent(operationMatch[1])
    const op = dataset.operations[id] ?? Object.values(dataset.operations)[0]
    return { ok: true, data: op as T }
  }

  if (pathname === '/access-profiles') {
    return { ok: true, data: { items: dataset.accessProfiles } as T }
  }
  if (pathname === '/agent-tokens') {
    return { ok: true, data: { items: dataset.agentTokens } as T }
  }
  if (pathname === '/settings/models') {
    return { ok: true, data: dataset.modelConfiguration as T }
  }
  if (pathname === '/settings/platform') {
    return { ok: true, data: dataset.platformSettings as T }
  }
  if (pathname === '/settings/network') {
    return { ok: true, data: dataset.networkSettings as T }
  }
  if (pathname === '/proxy-pools') {
    return { ok: true, data: { items: dataset.proxyPools } as T }
  }
  if (pathname === '/ops-alerts') {
    return { ok: true, data: { items: dataset.opsAlerts } as T }
  }
  if (pathname === '/delivery-targets') {
    return { ok: true, data: { items: dataset.deliveryTargets } as T }
  }
  if (pathname === '/users') {
    return { ok: true, data: { items: dataset.users, total: dataset.users.length } as T }
  }
  if (pathname === '/sites') {
    return { ok: true, data: { items: dataset.sites, total: dataset.sites.length } as T }
  }
  if (pathname === '/failure-clusters') {
    return { ok: true, data: { items: [], total: 0 } as T }
  }
  if (pathname === '/intake-batches') {
    return { ok: true, data: { items: [], total: 0 } as T }
  }

  return {
    ok: false,
    status: 404,
    error: {
      code: 'UNEXPECTED_RESPONSE',
      message: `Sandbox fixture not defined for ${pathname}`,
      requestId: 'sandbox_404',
      retryable: false,
    },
  }
}
