import i18next from 'i18next'
import type {
  AccessProfile,
  AgentToken,
  AiRunDetail,
  CandidateRule,
  Collection,
  CollectionDetail,
  CollectionField,
  CollectionPolicy,
  CollectionVersion,
  CollectorDetail,
  CollectorSchedule,
  DatasetSummary,
  DeliveryTarget,
  HarvestItem,
  ModelConfiguration,
  NetworkSettings,
  Operation,
  OpsAlertChannel,
  OverviewSummary,
  PlatformSettings,
  Proposal,
  ProxyPool,
  Run,
  RunEvidenceStatus,
  RuntimeDiagnostics,
  Site,
  ThroughputPoint,
  User,
} from '@/api/types'

export type SandboxLocale = 'zh' | 'en'

export function resolveSandboxLocale(language?: string): SandboxLocale {
  const candidate = (language ?? i18next.resolvedLanguage ?? i18next.language ?? 'zh').toLowerCase()
  return candidate.startsWith('zh') ? 'zh' : 'en'
}

function sha256(seed: string): string {
  const hex = [...seed].reduce((sum, ch) => (sum * 31 + ch.charCodeAt(0)) & 0xffff, 7).toString(16).padStart(4, '0')
  return `sha256:${hex.repeat(16)}`
}

const NOW = '2026-03-24T09:30:00Z'

interface SandboxUser {
  id: string
  username: string
  displayName: string
  role: 'viewer'
}

export interface SandboxDataset {
  locale: SandboxLocale
  user: SandboxUser
  collectionVersions: Record<string, CollectionVersion[]>
  collections: Collection[]
  accessProfiles: AccessProfile[]
  collectors: CollectorDetail[]
  items: HarvestItem[]
  proposals: Proposal[]
  runs: Run[]
  operations: Record<string, Operation>
  aiRuns: AiRunDetail[]
  overviewSummary: OverviewSummary
  runtimeDiagnostics: RuntimeDiagnostics
  agentTokens: AgentToken[]
  modelConfiguration: ModelConfiguration
  platformSettings: PlatformSettings
  networkSettings: NetworkSettings
  proxyPools: ProxyPool[]
  opsAlerts: OpsAlertChannel[]
  deliveryTargets: DeliveryTarget[]
  users: User[]
  sites: Site[]
}

function makePolicy(collectorId: string): CollectionPolicy {
  return {
    id: `policy_${collectorId}_v1`,
    collectorId,
    version: 1,
    mode: 'rolling_incremental',
    initialWindowDays: 30,
    lookbackDays: 3,
    consecutiveOlderPages: 2,
    maxPages: 12,
    maxItems: 250,
    timezone: 'Asia/Shanghai',
    createdAt: '2026-03-10T08:00:00Z',
    digest: sha256(`policy_${collectorId}`),
  }
}

function makeSchedule(collectorId: string, cronExpression: string, lastTriggeredAt: string, nextRunAt: string): CollectorSchedule {
  return {
    id: `schedule_${collectorId}`,
    collectorId,
    revision: 3,
    enabled: true,
    cronExpression,
    timezone: 'Asia/Shanghai',
    overlapPolicy: 'forbid',
    lastTriggeredAt,
    nextRunAt,
    updatedAt: '2026-03-20T08:00:00Z',
  }
}

function makeRule(
  collectorId: string,
  collectionId: string,
  sourceUrl: string,
  sourceHost: string,
  versionLabel: string,
  listSelector: string,
  fieldDefs: Array<{ key: string; label: string; selector: string; valueType: 'string' | 'datetime' | 'url'; sample: string }>,
): CandidateRule {
  const gatherFields = Object.fromEntries(
    fieldDefs.map((f) => [
      f.key,
      {
        selector: f.selector,
        valueType: f.valueType,
        required: f.key === 'title' || f.key === 'publishedAt',
        onError: f.key === 'title' ? ('reject_item' as const) : ('null' as const),
        multipleMatchPolicy: 'first' as const,
        transforms: ['trim' as const],
        ...(f.valueType === 'datetime' ? { datetimeFormat: 'RFC3339' as const, defaultTimezone: 'UTC' } : {}),
      },
    ]),
  )
  return {
    id: `rule_${collectorId}_${versionLabel}`,
    collectorId,
    version: versionLabel,
    status: 'published',
    digest: sha256(`${collectorId}_${versionLabel}`),
    mode: 'list_detail',
    pagination: { type: 'page', param: 'page', start: 1, step: 1, maxPages: 8 },
    sourceUrl,
    sourceHost,
    createdAt: '2026-03-12T10:00:00Z',
    signatureAlgorithm: 'Ed25519',
    signatureVerified: true,
    fields: fieldDefs.map((f) => ({
      key: f.key,
      label: f.label,
      selector: f.selector,
      valueType: f.valueType,
      required: f.key === 'title' || f.key === 'publishedAt',
      sampleValue: f.sample,
      coverage: 1,
      warning: null,
    })),
    previewItems: [],
    gatherSpec: {
      schemaVersion: '1.0',
      collectorId,
      collectionId,
      entrypoints: [sourceUrl],
      collect: {
        list: {
          request: { entrypointIndex: 0, method: 'GET', headers: { Accept: 'text/html' }, query: {} },
          responseType: 'html',
          itemsSelector: listSelector,
          fields: {
            listTitle: { selector: 'css:a.release-link::text', valueType: 'string', required: true, onError: 'reject_item', multipleMatchPolicy: 'first', transforms: ['trim'] },
            detailUrl: { selector: 'css:a.release-link::attr(href)', valueType: 'url', required: true, onError: 'reject_item', multipleMatchPolicy: 'first', transforms: ['trim', 'absolute_url'] },
          },
          pagination: { type: 'page', param: 'page', start: 1, step: 1, maxPages: 8, location: 'query' },
        },
        detail: {
          request: { urlTemplate: '{{detailUrl}}', method: 'GET', headers: { Accept: 'text/html' } },
          responseType: 'html',
          fields: gatherFields,
        },
        requestRetry: { maxAttempts: 3, initialDelayMs: 500, maxDelayMs: 4000 },
        budget: { maxPages: 8, maxItems: 500, maxDurationSeconds: 900, maxTotalBytes: 67108864, onExceeded: 'partial' },
      },
      outputSchema: {
        type: 'object',
        required: ['title', 'publishedAt'],
        properties: {
          title: { type: 'string', minLength: 1 },
          publishedAt: { type: 'string', format: 'date-time' },
        },
      },
    } as unknown as CandidateRule['gatherSpec'],
  } as unknown as CandidateRule
}

function buildSeries24h(): ThroughputPoint[] {
  const base = Date.parse('2026-03-23T10:00:00Z')
  const records = [42, 38, 64, 51, 29, 73, 88, 61, 45, 58, 92, 74]
  return records.map((count, idx) => ({
    start: new Date(base + idx * 2 * 3600_000).toISOString(),
    end: new Date(base + (idx + 1) * 2 * 3600_000).toISOString(),
    records: count,
    activeSources: 4,
    succeededRuns: idx === 11 ? 3 : 4,
    partialRuns: idx === 11 ? 1 : 0,
    failedRuns: 0,
  }))
}

function buildSeries7d(): ThroughputPoint[] {
  const base = Date.parse('2026-03-18T00:00:00Z')
  const records = [168, 194, 182, 210, 176, 189, 165]
  return records.map((count, idx) => ({
    start: new Date(base + idx * 24 * 3600_000).toISOString(),
    end: new Date(base + (idx + 1) * 24 * 3600_000).toISOString(),
    records: count,
    activeSources: 4,
    succeededRuns: 18,
    partialRuns: idx === 6 ? 1 : 0,
    failedRuns: 0,
  }))
}

function buildSandboxDataset(locale: SandboxLocale): SandboxDataset {
  const zh = locale === 'zh'
  const pick = <T,>(zhVal: T, enVal: T): T => (zh ? zhVal : enVal)

  const user: SandboxUser = {
    id: 'user_sandbox_visitor',
    username: 'sandbox-visitor',
    displayName: pick('沙盒访客', 'Sandbox Visitor'),
    role: 'viewer',
  }

  const colReleaseName = pick('云原生基础设施版本发布日志', 'Cloud Infrastructure Release Notes')
  const colSecurityName = pick('开源组件安全公告与漏洞通告', 'Open-Source Security Advisories')

  const apReleaseName = pick('上游发布源只读令牌', 'Upstream Release Feed (Read-Only)')
  const apAdvisoryName = pick('安全公告镜像只读密钥', 'Security Advisory Mirror Key')

  const srcK8sName = pick('Kubernetes 上游版本发布源', 'Kubernetes Upstream Releases')
  const srcOpenSslName = pick('OpenSSL 官方安全公告源', 'OpenSSL Security Advisories')
  const srcPostgresName = pick('PostgreSQL 版本发布源', 'PostgreSQL Release Feed')
  const srcRustSecName = pick('RustSec 安全公告索引源', 'RustSec Advisory Index')

  const releaseNotesFields: CollectionField[] = [
    {
      key: 'title',
      label: pick('发布标题', 'Release Title'),
      type: 'string',
      required: true,
      identity: true,
      fingerprint: true,
      description: pick('官方版本发布标题', 'Official version headline'),
    },
    {
      key: 'version',
      label: pick('版本标签', 'Version Tag'),
      type: 'string',
      required: true,
      identity: true,
      fingerprint: true,
      description: pick('语义化版本号（如 v1.32.2）', 'Semantic version tag (e.g. v1.32.2)'),
    },
    {
      key: 'component',
      label: pick('项目 / 组件', 'Project / Component'),
      type: 'string',
      required: true,
      identity: false,
      fingerprint: true,
      description: pick('上游开源项目或核心组件名称', 'Upstream project name'),
    },
    {
      key: 'severity',
      label: pick('发布通道', 'Release Channel'),
      type: 'string',
      required: false,
      identity: false,
      fingerprint: true,
      description: pick('稳定版、LTS 或安全补丁通道', 'Stable, LTS, or Security patch'),
    },
    {
      key: 'publishedAt',
      label: pick('发布时间', 'Published At'),
      type: 'datetime',
      required: true,
      identity: false,
      fingerprint: false,
      description: pick('版本正式发布时间戳', 'Release publication timestamp'),
    },
    {
      key: 'breakingChange',
      label: pick('破坏性变更', 'Breaking Changes'),
      type: 'string',
      required: false,
      identity: false,
      fingerprint: true,
      description: pick('迁移注意事项或废弃说明摘要', 'Migration or deprecation summary'),
    },
  ]

  const securityAdvisoryFields: CollectionField[] = [
    {
      key: 'title',
      label: pick('公告标题', 'Advisory Title'),
      type: 'string',
      required: true,
      identity: true,
      fingerprint: true,
      description: pick('官方安全公告标题', 'Official advisory headline'),
    },
    {
      key: 'cveId',
      label: pick('CVE / 公告编号', 'CVE / Advisory ID'),
      type: 'string',
      required: true,
      identity: true,
      fingerprint: true,
      description: pick(
        '标准漏洞或公告编号（如 CVE-2026-2148、RUSTSEC-2026-0019）',
        'Canonical identifier such as CVE-2026-2148 or RUSTSEC-2026-0019',
      ),
    },
    {
      key: 'package',
      label: pick('受影响组件包', 'Affected Package'),
      type: 'string',
      required: true,
      identity: false,
      fingerprint: true,
      description: pick('受影响的依赖库或运行时组件', 'Affected library or runtime package'),
    },
    {
      key: 'severity',
      label: pick('严重等级', 'Severity'),
      type: 'string',
      required: true,
      identity: false,
      fingerprint: true,
      description: pick('严重（Critical）、高危（High）、中危（Medium）或低危（Low）', 'Critical, High, Medium, or Low'),
    },
    {
      key: 'patchedVersion',
      label: pick('修复版本', 'Patched Version'),
      type: 'string',
      required: false,
      identity: false,
      fingerprint: true,
      description: pick('包含漏洞修复的最低版本', 'Minimum fixed release version'),
    },
    {
      key: 'publishedAt',
      label: pick('披露时间', 'Published At'),
      type: 'datetime',
      required: true,
      identity: false,
      fingerprint: false,
      description: pick('安全公告公开披露时间戳', 'Advisory disclosure timestamp'),
    },
  ]

  const collectionVersions: Record<string, CollectionVersion[]> = {
    col_release_notes: [
      {
        id: 'colv_release_notes_v2',
        collectionId: 'col_release_notes',
        versionNumber: 2,
        fields: releaseNotesFields,
        fieldCount: releaseNotesFields.length,
        identityFieldKeys: ['title', 'version'],
        changeDetectionFieldKeys: ['title', 'version', 'component', 'severity', 'breakingChange'],
        outputContractDigest: sha256('col_release_notes_v2'),
        publishedAt: '2026-03-10T08:00:00Z',
      } as unknown as CollectionVersion,
    ],
    col_security_advisories: [
      {
        id: 'colv_security_advisories_v1',
        collectionId: 'col_security_advisories',
        versionNumber: 1,
        fields: securityAdvisoryFields,
        fieldCount: securityAdvisoryFields.length,
        identityFieldKeys: ['title', 'cveId'],
        changeDetectionFieldKeys: ['title', 'cveId', 'package', 'severity', 'patchedVersion'],
        outputContractDigest: sha256('col_security_advisories_v1'),
        publishedAt: '2026-03-08T08:00:00Z',
      } as unknown as CollectionVersion,
    ],
  }

  const collections: Collection[] = [
    {
      id: 'col_release_notes',
      name: colReleaseName,
      intent: pick(
        '持续追踪 Kubernetes 与 PostgreSQL 官方上游发布说明、版本标签及破坏性变更通告。',
        'Track official upstream release notes, version tags, and breaking-change notices for Kubernetes and PostgreSQL.',
      ),
      status: 'active',
      revision: 2,
      latestVersionNumber: 2,
      activeVersion: {
        id: 'colv_release_notes_v2',
        versionNumber: 2,
        fieldCount: releaseNotesFields.length,
        outputContractDigest: sha256('col_release_notes_v2'),
        publishedAt: '2026-03-10T08:00:00Z',
      },
      fieldDraft: {
        fields: releaseNotesFields,
      },
      sourceCount: 2,
      activeSourceCount: 2,
      publishedSourceCount: 2,
      attentionSourceCount: 0,
      createdAt: '2026-03-01T08:00:00Z',
      updatedAt: '2026-03-24T08:04:12Z',
    } as unknown as Collection,
    {
      id: 'col_security_advisories',
      name: colSecurityName,
      intent: pick(
        '采集 OpenSSL 与 RustSec 的 CVE 漏洞披露、严重等级评定及修复版本指引。',
        'Collect CVE disclosures, patched version guidance, and severity ratings from OpenSSL and RustSec.',
      ),
      status: 'active',
      revision: 1,
      latestVersionNumber: 1,
      activeVersion: {
        id: 'colv_security_advisories_v1',
        versionNumber: 1,
        fieldCount: securityAdvisoryFields.length,
        outputContractDigest: sha256('col_security_advisories_v1'),
        publishedAt: '2026-03-08T08:00:00Z',
      },
      fieldDraft: {
        fields: securityAdvisoryFields,
      },
      sourceCount: 2,
      activeSourceCount: 2,
      publishedSourceCount: 2,
      attentionSourceCount: 1,
      createdAt: '2026-03-02T08:00:00Z',
      updatedAt: '2026-03-24T09:02:30Z',
    } as unknown as Collection,
  ]

  const accessProfiles: AccessProfile[] = [
    {
      id: 'ap_release_feed_ro',
      name: apReleaseName,
      authType: 'bearer',
      version: 2,
      generation: 2,
      shapeDigest: sha256('ap_release_feed_ro'),
      credentialConfigured: true,
      secretState: 'configured',
      disabledAt: null,
      updatedAt: '2026-03-20T06:15:00Z',
      allowedOrigins: ['https://dl.k8s.io', 'https://relnotes.k8s.io'],
      allowedPathPrefixes: ['/release', '/api/v1/notes'],
      injectionSpec: { location: 'header', name: 'Authorization' },
      authProbe: { loginPaths: ['/login'], ssoOrigins: [] },
      modelExposure: 'deny',
    },
    {
      id: 'ap_advisory_mirror_ro',
      name: apAdvisoryName,
      authType: 'api_key_header',
      version: 1,
      generation: 1,
      shapeDigest: sha256('ap_advisory_mirror_ro'),
      credentialConfigured: true,
      secretState: 'configured',
      disabledAt: null,
      updatedAt: '2026-03-21T11:30:00Z',
      allowedOrigins: ['https://openssl-library.org'],
      allowedPathPrefixes: ['/news/secadv', '/news/vulnerabilities'],
      injectionSpec: { location: 'header', name: 'X-Advisory-Mirror-Key' },
      authProbe: { loginPaths: ['/login'], ssoOrigins: [] },
      modelExposure: 'deny',
    },
  ]

  const k8sTitle = pick('Kubernetes v1.32.2 补丁版本发布说明', 'Kubernetes v1.32.2 Patch Release')
  const openSslTitle = pick(
    'OpenSSL 安全公告：TLS 1.3 KeyUpdate 时序侧信道漏洞（CVE-2026-2148）',
    'OpenSSL Security Advisory: TLS 1.3 KeyUpdate Timing Side-Channel (CVE-2026-2148)',
  )
  const pgTitle = pick('PostgreSQL 17.4 次版本发布说明', 'PostgreSQL 17.4 Minor Release Notes')
  const rustSecTitle = pick(
    'RUSTSEC-2026-0019：HTTP/2 帧解码器越界读取漏洞',
    'RUSTSEC-2026-0019: Out-of-bounds read in HTTP/2 frame decoder',
  )

  const collectors: CollectorDetail[] = [
    {
      id: 'src_k8s_releases',
      name: srcK8sName,
      sourceUrl: 'https://relnotes.k8s.io/release',
      sourceHost: 'relnotes.k8s.io',
      intent: pick(
        '采集 Kubernetes 稳定版发布日志、版本标签及 API 废弃通告。',
        'Harvest Kubernetes stable release notes, version tags, and API deprecation notices.',
      ),
      collectionId: 'col_release_notes',
      collectionName: colReleaseName,
      collectionVersion: '2',
      collectionVersionId: 'colv_release_notes_v2',
      collectionVersionNumber: 2,
      status: 'published',
      lifecycle: 'active',
      revision: 5,
      activeRuleVersion: 'v3',
      publishedRuleVersion: 'v3',
      checkpoint: { watermark: '2026-03-24T07:45:00Z' },
      latestRunId: 'run_k8s_20260324_0800',
      latestRunStatus: 'succeeded',
      latestRunAt: '2026-03-24T08:04:12Z',
      activeOperationId: null,
      qualityBacklogCount: 0,
      accessProfileBinding: {
        profileId: 'ap_release_feed_ro',
        profileName: apReleaseName,
        authType: 'bearer',
        secretState: 'configured',
        profileVersion: 2,
      },
      collectionPolicy: makePolicy('src_k8s_releases'),
      schedule: makeSchedule('src_k8s_releases', '0 */4 * * *', '2026-03-24T08:00:00Z', '2026-03-24T12:00:00Z'),
      collectionFields: releaseNotesFields,
      candidate: makeRule(
        'src_k8s_releases',
        'col_release_notes',
        'https://relnotes.k8s.io/release',
        'relnotes.k8s.io',
        'v3',
        'css:article.release-entry',
        [
          { key: 'title', label: pick('发布标题', 'Release Title'), selector: 'css:h1.release-title::text', valueType: 'string', sample: k8sTitle },
          { key: 'version', label: pick('版本标签', 'Version Tag'), selector: 'css:.release-meta [data-version]::text', valueType: 'string', sample: 'v1.32.2' },
          { key: 'component', label: pick('项目 / 组件', 'Project / Component'), selector: 'css:.release-meta .component::text', valueType: 'string', sample: 'kube-apiserver / scheduler' },
          { key: 'publishedAt', label: pick('发布时间', 'Published At'), selector: 'css:time[datetime]::attr(datetime)', valueType: 'datetime', sample: '2026-03-24T07:45:00Z' },
        ],
      ),
      createdAt: '2026-03-01T08:30:00Z',
      updatedAt: '2026-03-24T08:04:12Z',
    } as unknown as CollectorDetail,
    {
      id: 'src_openssl_advisories',
      name: srcOpenSslName,
      sourceUrl: 'https://openssl-library.org/news/secadv/',
      sourceHost: 'openssl-library.org',
      intent: pick(
        '采集 OpenSSL 的 CVE 安全公告、风险等级分类及各分支修复版本线。',
        'Harvest OpenSSL CVE advisories, severity classifications, and patched version lines.',
      ),
      collectionId: 'col_security_advisories',
      collectionName: colSecurityName,
      collectionVersion: '1',
      collectionVersionId: 'colv_security_advisories_v1',
      collectionVersionNumber: 1,
      status: 'published',
      lifecycle: 'active',
      revision: 4,
      activeRuleVersion: 'v2',
      publishedRuleVersion: 'v2',
      checkpoint: { watermark: '2026-03-24T08:30:00Z' },
      latestRunId: 'run_openssl_20260324_0900',
      latestRunStatus: 'partially_succeeded',
      latestRunAt: '2026-03-24T09:02:30Z',
      activeOperationId: null,
      qualityBacklogCount: 1,
      accessProfileBinding: {
        profileId: 'ap_advisory_mirror_ro',
        profileName: apAdvisoryName,
        authType: 'api_key_header',
        secretState: 'configured',
        profileVersion: 1,
      },
      collectionPolicy: makePolicy('src_openssl_advisories'),
      schedule: makeSchedule('src_openssl_advisories', '0 */2 * * *', '2026-03-24T09:00:00Z', '2026-03-24T11:00:00Z'),
      collectionFields: securityAdvisoryFields,
      candidate: makeRule(
        'src_openssl_advisories',
        'col_security_advisories',
        'https://openssl-library.org/news/secadv/',
        'openssl-library.org',
        'v2',
        'css:table.advisory-table tbody tr',
        [
          { key: 'title', label: pick('公告标题', 'Advisory Title'), selector: 'css:h1.secadv-title::text', valueType: 'string', sample: openSslTitle },
          { key: 'cveId', label: pick('CVE / 公告编号', 'CVE / Advisory ID'), selector: 'css:.advisory-header .cve-id::text', valueType: 'string', sample: 'CVE-2026-2148' },
          { key: 'severity', label: pick('严重等级', 'Severity'), selector: 'css:.advisory-header .severity-badge::text', valueType: 'string', sample: pick('高危（High）', 'High') },
          { key: 'publishedAt', label: pick('披露时间', 'Published At'), selector: 'css:time.advisory-date::attr(datetime)', valueType: 'datetime', sample: '2026-03-24T08:30:00Z' },
        ],
      ),
      createdAt: '2026-03-02T09:00:00Z',
      updatedAt: '2026-03-24T09:02:30Z',
    } as unknown as CollectorDetail,
    {
      id: 'src_postgres_releases',
      name: srcPostgresName,
      sourceUrl: 'https://www.postgresql.org/docs/release/',
      sourceHost: 'www.postgresql.org',
      intent: pick(
        '采集 PostgreSQL 主版本与次版本发布说明、查询优化器修复及升级注意事项。',
        'Harvest PostgreSQL minor and major release notes, planner fixes, and upgrade caveats.',
      ),
      collectionId: 'col_release_notes',
      collectionName: colReleaseName,
      collectionVersion: '2',
      collectionVersionId: 'colv_release_notes_v2',
      collectionVersionNumber: 2,
      status: 'published',
      lifecycle: 'active',
      revision: 3,
      activeRuleVersion: 'v2',
      publishedRuleVersion: 'v2',
      checkpoint: { watermark: '2026-03-23T18:00:00Z' },
      latestRunId: 'run_pg_20260324_0630',
      latestRunStatus: 'succeeded',
      latestRunAt: '2026-03-24T06:33:05Z',
      activeOperationId: null,
      qualityBacklogCount: 0,
      accessProfileBinding: null,
      collectionPolicy: makePolicy('src_postgres_releases'),
      schedule: makeSchedule('src_postgres_releases', '30 6 * * *', '2026-03-24T06:30:00Z', '2026-03-25T06:30:00Z'),
      collectionFields: releaseNotesFields,
      candidate: makeRule(
        'src_postgres_releases',
        'col_release_notes',
        'https://www.postgresql.org/docs/release/',
        'www.postgresql.org',
        'v2',
        'css:.release-list li',
        [
          { key: 'title', label: pick('发布标题', 'Release Title'), selector: 'css:#docContent h1::text', valueType: 'string', sample: pgTitle },
          { key: 'version', label: pick('版本标签', 'Version Tag'), selector: 'css:.release-version-tag::text', valueType: 'string', sample: '17.4' },
          { key: 'component', label: pick('项目 / 组件', 'Project / Component'), selector: 'css:.release-component::text', valueType: 'string', sample: 'PostgreSQL Core / libpq' },
          { key: 'publishedAt', label: pick('发布时间', 'Published At'), selector: 'css:time[datetime]::attr(datetime)', valueType: 'datetime', sample: '2026-03-23T18:00:00Z' },
        ],
      ),
      createdAt: '2026-03-03T08:00:00Z',
      updatedAt: '2026-03-24T06:33:05Z',
    } as unknown as CollectorDetail,
    {
      id: 'src_rustsec_advisories',
      name: srcRustSecName,
      sourceUrl: 'https://rustsec.org/advisories/',
      sourceHost: 'rustsec.org',
      intent: pick(
        '采集 RustSec 生态 crate 漏洞公告、受影响语义化版本区间及修复版本。',
        'Harvest RustSec crate vulnerability advisories, affected semver ranges, and patched versions.',
      ),
      collectionId: 'col_security_advisories',
      collectionName: colSecurityName,
      collectionVersion: '1',
      collectionVersionId: 'colv_security_advisories_v1',
      collectionVersionNumber: 1,
      status: 'published',
      lifecycle: 'active',
      revision: 6,
      activeRuleVersion: 'v4',
      publishedRuleVersion: 'v4',
      checkpoint: { watermark: '2026-03-23T14:20:00Z' },
      latestRunId: 'run_rustsec_20260324_0600',
      latestRunStatus: 'succeeded',
      latestRunAt: '2026-03-24T06:02:18Z',
      activeOperationId: null,
      qualityBacklogCount: 1,
      accessProfileBinding: null,
      collectionPolicy: makePolicy('src_rustsec_advisories'),
      schedule: makeSchedule('src_rustsec_advisories', '0 */6 * * *', '2026-03-24T06:00:00Z', '2026-03-24T12:00:00Z'),
      collectionFields: securityAdvisoryFields,
      candidate: makeRule(
        'src_rustsec_advisories',
        'col_security_advisories',
        'https://rustsec.org/advisories/',
        'rustsec.org',
        'v4',
        'css:section.advisories article',
        [
          { key: 'title', label: pick('公告标题', 'Advisory Title'), selector: 'css:article header h1::text', valueType: 'string', sample: rustSecTitle },
          { key: 'cveId', label: pick('CVE / 公告编号', 'CVE / Advisory ID'), selector: 'css:.advisory-id::text', valueType: 'string', sample: 'RUSTSEC-2026-0019' },
          { key: 'package', label: pick('受影响组件包', 'Affected Package'), selector: 'css:.crate-name::text', valueType: 'string', sample: 'h2-frame-parser' },
          { key: 'publishedAt', label: pick('披露时间', 'Published At'), selector: 'css:time[datetime]::attr(datetime)', valueType: 'datetime', sample: '2026-03-23T14:20:00Z' },
        ],
      ),
      createdAt: '2026-03-04T08:00:00Z',
      updatedAt: '2026-03-24T06:02:18Z',
    } as unknown as CollectorDetail,
  ]

  const openSslPdfTitle = pick('OpenSSL 3.4 签名版 PDF 安全通告（2026-03）', 'OpenSSL 3.4 Signed PDF Security Bulletin (2026-03)')
  const rustSecDigestTitle = pick('RustSec 月度归档汇总（2026-02 PDF）', 'RustSec Monthly Archive Digest (2026-02 PDF)')

  const items: HarvestItem[] = [
    {
      id: 'item_k8s_v1_32_2',
      entityKey: 'relnotes.k8s.io::v1.32.2',
      collectorId: 'src_k8s_releases',
      collectorName: srcK8sName,
      collectorDeleted: false,
      sourceHost: 'relnotes.k8s.io',
      sourceUrl: 'https://relnotes.k8s.io/release/v1.32.2',
      title: k8sTitle,
      listTitle: k8sTitle,
      publishedAt: '2026-03-24T07:45:00Z',
      observedAt: '2026-03-24T08:02:14Z',
      decision: 'accepted',
      rejectionReason: null,
      revision: 1,
      content: pick(
        [
          'Kubernetes v1.32.2 修复了 kube-apiserver 中 watch-cache 书签同步回退问题，并提升了节点高频波动场景下 PodTopologySpread 调度的确定性。',
          '',
          '核心变更：',
          '- kube-apiserver：修复 etcd 压缩（compaction）与 bookmark 事件重叠时 watch 断流无法自动恢复的问题。',
          '- kubelet：降低并发启动大量 Pod 时容器状态探测的内存占用。',
          '- 依赖更新：Go 工具链升级至 1.24.1，并同步更新 containerd 客户端库。',
          '- 破坏性变更：无，1.32.x 集群可直接平滑原地升级。',
        ].join('\n'),
        [
          'Kubernetes v1.32.2 resolves a watch-cache bookmark regression in kube-apiserver and improves PodTopologySpread scheduling determinism under high node churn.',
          '',
          'Highlights:',
          '- kube-apiserver: Fixed stalled watch resumption when etcd compaction overlaps with bookmark events.',
          '- kubelet: Reduced memory overhead in container status probing during concurrent pod startup.',
          '- Dependencies: Updated Go runtime toolchain to 1.24.1 and containerd client libraries.',
          '- Breaking Changes: None. Drop-in patch upgrade for 1.32.x clusters.',
        ].join('\n'),
      ),
      extractedData: {
        title: k8sTitle,
        version: 'v1.32.2',
        component: 'kube-apiserver / kubelet',
        severity: pick('稳定补丁版', 'Stable Patch'),
        publishedAt: '2026-03-24T07:45:00Z',
        breakingChange: pick('无（可平滑升级）', 'None (drop-in upgrade)'),
      },
      collectionAttribution: {
        collectionId: 'col_release_notes',
        collectionName: colReleaseName,
        collectionVersion: '2',
      },
      lineage: {
        sourceRevision: 'src_rev_k8s_05',
        collectionVersion: '2',
        ruleVersion: 'v3',
        runId: 'run_k8s_20260324_0800',
        observationId: 'obs_k8s_0800_01',
        artifactId: 'art_k8s_v1_32_2',
      },
      observationHistory: [
        {
          observationId: 'obs_k8s_0800_01',
          runId: 'run_k8s_20260324_0800',
          observedAt: '2026-03-24T08:02:14Z',
          decision: 'accepted',
          ruleVersion: 'v3',
          contentHash: sha256('item_k8s_v1_32_2'),
        },
      ],
    } as unknown as HarvestItem,
    {
      id: 'item_openssl_cve_2026_2148',
      entityKey: 'openssl-library.org::CVE-2026-2148',
      collectorId: 'src_openssl_advisories',
      collectorName: srcOpenSslName,
      collectorDeleted: false,
      sourceHost: 'openssl-library.org',
      sourceUrl: 'https://openssl-library.org/news/secadv/20260324.txt',
      title: openSslTitle,
      listTitle: pick(
        'CVE-2026-2148 — TLS 1.3 KeyUpdate 时序侧信道漏洞',
        'CVE-2026-2148 — TLS 1.3 KeyUpdate Timing Side-Channel',
      ),
      publishedAt: '2026-03-24T08:30:00Z',
      observedAt: '2026-03-24T09:01:08Z',
      decision: 'accepted',
      rejectionReason: null,
      revision: 1,
      content: pick(
        [
          '严重等级：高危（High）',
          '漏洞编号：CVE-2026-2148',
          '受影响版本：OpenSSL 3.4.0、3.3.0 - 3.3.2、3.2.0 - 3.2.3',
          '',
          '漏洞摘要：TLS 1.3 KeyUpdate 记录校验路径存在微小耗时差异，本地同宿主机观察者在高吞吐网关场景下可能借此推断密钥调度状态转换。',
          '',
          '修复建议：请尽快升级至 OpenSSL 3.4.1、3.3.3 或 3.2.4，升级后无需调整现有配置。',
        ].join('\n'),
        [
          'Severity: High',
          'CVE Identifier: CVE-2026-2148',
          'Affected Versions: OpenSSL 3.4.0, 3.3.0 - 3.3.2, 3.2.0 - 3.2.3',
          '',
          'Summary: A timing discrepancy in TLS 1.3 KeyUpdate record validation could allow a local co-located observer to infer key-schedule state transitions on high-throughput gateways.',
          '',
          'Mitigation: Upgrade to OpenSSL 3.4.1, 3.3.3, or 3.2.4. No configuration changes are required after upgrading.',
        ].join('\n'),
      ),
      extractedData: {
        title: openSslTitle,
        cveId: 'CVE-2026-2148',
        package: 'openssl',
        severity: pick('高危（High）', 'High'),
        patchedVersion: '3.4.1 / 3.3.3 / 3.2.4',
        publishedAt: '2026-03-24T08:30:00Z',
      },
      collectionAttribution: {
        collectionId: 'col_security_advisories',
        collectionName: colSecurityName,
        collectionVersion: '1',
      },
      lineage: {
        sourceRevision: 'src_rev_openssl_04',
        collectionVersion: '1',
        ruleVersion: 'v2',
        runId: 'run_openssl_20260324_0900',
        observationId: 'obs_openssl_0900_01',
        artifactId: 'art_openssl_cve_2026_2148',
      },
      observationHistory: [
        {
          observationId: 'obs_openssl_0900_01',
          runId: 'run_openssl_20260324_0900',
          observedAt: '2026-03-24T09:01:08Z',
          decision: 'accepted',
          ruleVersion: 'v2',
          contentHash: sha256('item_openssl_cve_2026_2148'),
        },
      ],
    } as unknown as HarvestItem,
    {
      id: 'item_openssl_pdf_rejected',
      entityKey: 'openssl-library.org::pdf-bulletin-2026-03',
      collectorId: 'src_openssl_advisories',
      collectorName: srcOpenSslName,
      collectorDeleted: false,
      sourceHost: 'openssl-library.org',
      sourceUrl: 'https://openssl-library.org/news/secadv/2026-03-signed-bulletin.pdf',
      title: openSslPdfTitle,
      listTitle: openSslPdfTitle,
      publishedAt: '2026-03-24T08:40:00Z',
      observedAt: '2026-03-24T09:01:42Z',
      decision: 'rejected',
      rejectionReason: pick(
        'DOCUMENT_RESOLUTION_OCR_DISABLED：PDF 附件为扫描签名图像且不含内嵌文本层，必填字段 `cveId` 无法以确定性规则提取。',
        'DOCUMENT_RESOLUTION_OCR_DISABLED: PDF attachment contains scanned signature image without embedded text layer; required field `cveId` could not be deterministically extracted.',
      ),
      revision: null,
      content: '',
      extractedData: {
        title: openSslPdfTitle,
        cveId: null,
        package: 'openssl',
        severity: null,
        publishedAt: '2026-03-24T08:40:00Z',
      },
      collectionAttribution: {
        collectionId: 'col_security_advisories',
        collectionName: colSecurityName,
        collectionVersion: '1',
      },
      lineage: {
        sourceRevision: 'src_rev_openssl_04',
        collectionVersion: '1',
        ruleVersion: 'v2',
        runId: 'run_openssl_20260324_0900',
        observationId: null,
        artifactId: 'art_openssl_pdf_202603',
        documentResolution: {
          kind: 'pdf_attachment',
          contentType: 'application/pdf',
          pages: 3,
          textLayerChars: 0,
          ocrUsed: false,
          error: pick(
            'PDF 缺少可选中文本层，且当前确定性运行时已禁用 OCR 识别端点。',
            'PDF has no selectable text layer and OCR endpoint is disabled in deterministic runtime.',
          ),
          documents: [
            {
              url: 'https://openssl-library.org/news/secadv/2026-03-signed-bulletin.pdf',
              mimeType: 'application/pdf',
              bytes: 428910,
              status: 'rejected_no_text_layer',
            },
          ],
        },
      },
      observationHistory: [
        {
          observationId: 'obs_openssl_0900_pdf_rej',
          runId: 'run_openssl_20260324_0900',
          observedAt: '2026-03-24T09:01:42Z',
          decision: 'rejected',
          ruleVersion: 'v2',
          contentHash: sha256('item_openssl_pdf_rejected'),
        },
      ],
    } as unknown as HarvestItem,
    {
      id: 'item_pg_17_4',
      entityKey: 'www.postgresql.org::17.4',
      collectorId: 'src_postgres_releases',
      collectorName: srcPostgresName,
      collectorDeleted: false,
      sourceHost: 'www.postgresql.org',
      sourceUrl: 'https://www.postgresql.org/docs/release/17.4/',
      title: pgTitle,
      listTitle: pgTitle,
      publishedAt: '2026-03-23T18:00:00Z',
      observedAt: '2026-03-24T06:31:20Z',
      decision: 'accepted',
      rejectionReason: null,
      revision: 2,
      content: pick(
        [
          'PostgreSQL 17.4 包含 42 项缺陷修复，重点覆盖逻辑复制槽故障切换、JSONB GIN 索引扫描以及并行哈希连接（parallel hash join）的内存统计准确性。',
          '',
          '升级提示：',
          '- 正在运行 PostgreSQL 17.x 的实例无需执行 dump/restore 迁移。',
          '- 若对 timestamp 列使用了带自定义操作符类的 BRIN 索引，建议升级完成后执行 REINDEX CONCURRENTLY。',
        ].join('\n'),
        [
          'PostgreSQL 17.4 ships 42 bug fixes targeting logical replication slot failover, JSONB GIN index scans, and parallel hash join memory accounting.',
          '',
          'Upgrade Notes:',
          '- No dump/restore is required for users running PostgreSQL 17.x.',
          '- If you use BRIN indexes on timestamp columns with custom opclasses, REINDEX CONCURRENTLY is recommended after upgrading.',
        ].join('\n'),
      ),
      extractedData: {
        title: pgTitle,
        version: '17.4',
        component: pick('PostgreSQL Core / 逻辑复制', 'PostgreSQL Core / Logical Replication'),
        severity: pick('次版本发布', 'Minor Release'),
        publishedAt: '2026-03-23T18:00:00Z',
        breakingChange: pick('无（建议按需重建 BRIN 索引）', 'None (optional BRIN reindex)'),
      },
      collectionAttribution: {
        collectionId: 'col_release_notes',
        collectionName: colReleaseName,
        collectionVersion: '2',
      },
      lineage: {
        sourceRevision: 'src_rev_pg_03',
        collectionVersion: '2',
        ruleVersion: 'v2',
        runId: 'run_pg_20260324_0630',
        observationId: 'obs_pg_0630_01',
        artifactId: 'art_pg_17_4',
      },
      observationHistory: [
        {
          observationId: 'obs_pg_0630_01',
          runId: 'run_pg_20260324_0630',
          observedAt: '2026-03-24T06:31:20Z',
          decision: 'accepted',
          ruleVersion: 'v2',
          contentHash: sha256('item_pg_17_4'),
        },
      ],
    } as unknown as HarvestItem,
    {
      id: 'item_rustsec_2026_0019',
      entityKey: 'rustsec.org::RUSTSEC-2026-0019',
      collectorId: 'src_rustsec_advisories',
      collectorName: srcRustSecName,
      collectorDeleted: false,
      sourceHost: 'rustsec.org',
      sourceUrl: 'https://rustsec.org/advisories/RUSTSEC-2026-0019.html',
      title: rustSecTitle,
      listTitle: 'RUSTSEC-2026-0019 — h2-frame-parser',
      publishedAt: '2026-03-23T14:20:00Z',
      observedAt: '2026-03-24T06:01:10Z',
      decision: 'accepted',
      rejectionReason: null,
      revision: 1,
      content: pick(
        [
          '受影响 Crate：h2-frame-parser（< 0.4.9）',
          '修复版本：>= 0.4.9',
          '严重等级：高危（CVSS 7.5）',
          '',
          '漏洞详情：包含零长度头部块的畸形 CONTINUATION 帧可能在处理不可信 HTTP/2 流的工作线程中触发切片越界 panic。',
        ].join('\n'),
        [
          'Crate: h2-frame-parser (< 0.4.9)',
          'Patched: >= 0.4.9',
          'Severity: High (CVSS 7.5)',
          '',
          'Malformed CONTINUATION frames with zero-length header blocks can trigger a slice bounds panic in worker threads handling untrusted HTTP/2 streams.',
        ].join('\n'),
      ),
      extractedData: {
        title: rustSecTitle,
        cveId: 'RUSTSEC-2026-0019',
        package: 'h2-frame-parser',
        severity: pick('高危（High）', 'High'),
        patchedVersion: '>= 0.4.9',
        publishedAt: '2026-03-23T14:20:00Z',
      },
      collectionAttribution: {
        collectionId: 'col_security_advisories',
        collectionName: colSecurityName,
        collectionVersion: '1',
      },
      lineage: {
        sourceRevision: 'src_rev_rustsec_06',
        collectionVersion: '1',
        ruleVersion: 'v4',
        runId: 'run_rustsec_20260324_0600',
        observationId: 'obs_rustsec_0600_01',
        artifactId: 'art_rustsec_2026_0019',
      },
      observationHistory: [
        {
          observationId: 'obs_rustsec_0600_01',
          runId: 'run_rustsec_20260324_0600',
          observedAt: '2026-03-24T06:01:10Z',
          decision: 'accepted',
          ruleVersion: 'v4',
          contentHash: sha256('item_rustsec_2026_0019'),
        },
      ],
    } as unknown as HarvestItem,
    {
      id: 'item_rustsec_digest_rejected',
      entityKey: 'rustsec.org::monthly-pdf-digest-2026-02',
      collectorId: 'src_rustsec_advisories',
      collectorName: srcRustSecName,
      collectorDeleted: false,
      sourceHost: 'rustsec.org',
      sourceUrl: 'https://rustsec.org/advisories/archive/2026-02-digest.pdf',
      title: rustSecDigestTitle,
      listTitle: rustSecDigestTitle,
      publishedAt: '2026-03-01T00:00:00Z',
      observedAt: '2026-03-24T06:01:48Z',
      decision: 'rejected',
      rejectionReason: pick(
        'SCHEMA_VALIDATION_FAILED：归档汇总类 PDF 未包含单一标准的 `cveId` 或 `package` 字段，不符合单条公告契约。',
        'SCHEMA_VALIDATION_FAILED: Archive summary PDF does not expose a single canonical `cveId` or `package` field.',
      ),
      revision: null,
      content: '',
      extractedData: {
        title: rustSecDigestTitle,
        cveId: null,
        package: null,
        severity: pick('参考信息', 'Informational'),
        publishedAt: '2026-03-01T00:00:00Z',
      },
      collectionAttribution: {
        collectionId: 'col_security_advisories',
        collectionName: colSecurityName,
        collectionVersion: '1',
      },
      lineage: {
        sourceRevision: 'src_rev_rustsec_06',
        collectionVersion: '1',
        ruleVersion: 'v4',
        runId: 'run_rustsec_20260324_0600',
        observationId: null,
        artifactId: 'art_rustsec_digest_pdf',
        documentResolution: {
          kind: 'pdf_attachment',
          contentType: 'application/pdf',
          pages: 11,
          textLayerChars: 14200,
          ocrUsed: false,
          error: pick(
            '多公告合集 PDF 被单条安全公告 Schema 契约自动拒收。',
            'Multi-advisory archive PDF rejected by single-advisory schema contract.',
          ),
        },
      },
      observationHistory: [
        {
          observationId: 'obs_rustsec_0600_pdf_rej',
          runId: 'run_rustsec_20260324_0600',
          observedAt: '2026-03-24T06:01:48Z',
          decision: 'rejected',
          ruleVersion: 'v4',
          contentHash: sha256('item_rustsec_digest_rejected'),
        },
      ],
    } as unknown as HarvestItem,
  ]

  const proposals: Proposal[] = [
    {
      id: 'prop_publish_rule_01',
      targetType: 'collector',
      targetId: 'src_openssl_advisories',
      action: 'publish_rule',
      expectedRevision: 4,
      status: 'pending',
      rationale: pick(
        '针对 OpenSSL 3.4 安全公告页面更新详情页选择器，以稳定提取修复版本标签，同时明确拦截无文本层的扫描版 PDF 通告。已在 18 条样本上完成校验，确定性提取通过率 100%，运行时零 LLM 调用。',
        'Updated detail selector for OpenSSL 3.4 advisory pages to capture patched version badges while rejecting unscanned PDF bulletins cleanly. Verified on 18 sample records with 100% deterministic extraction and zero runtime LLM calls.',
      ),
      proposedBy: {
        type: 'agent',
        id: 'tok_release_watcher',
        name: 'extrio-release-watcher',
      },
      payload: {
        candidateVersion: 'v3-rc1',
        reviewDecisions: {
          title: 'approved',
          cveId: 'approved',
          severity: 'approved',
          patchedVersion: 'approved',
        },
      },
      impactSummary: {
        before: {
          name: srcOpenSslName,
          ruleVersion: 'v2',
          fields: [
            { key: 'title', label: pick('公告标题', 'Advisory Title'), selector: 'css:h1.secadv-title::text' },
            { key: 'cveId', label: pick('CVE / 公告编号', 'CVE / Advisory ID'), selector: 'css:.advisory-header .cve-id::text' },
            { key: 'severity', label: pick('严重等级', 'Severity'), selector: 'css:.advisory-header .severity-badge::text' },
            { key: 'patchedVersion', label: pick('修复版本', 'Patched Version'), selector: 'css:.patched-in::text' },
          ],
        },
        proposed: {
          ruleVersion: 'v3',
          signatureAlgorithm: 'Ed25519',
          runtimeLlmCalls: 0,
          samplePassRate: '18 / 18 (100%)',
          rejectedPdfGuard: true,
        },
      },
      payloadDigest: sha256('prop_publish_rule_01'),
      webReviewPath: '/proposals/prop_publish_rule_01',
      createdAt: '2026-03-24T09:05:00Z',
      expiresAt: '2026-03-27T09:05:00Z',
      decidedAt: null,
      decidedByUserId: null,
      decisionNote: null,
      receipt: {},
    } as unknown as Proposal,
    {
      id: 'prop_toggle_schedule_02',
      targetType: 'collector',
      targetId: 'src_rustsec_advisories',
      action: 'toggle_schedule',
      expectedRevision: 6,
      status: 'pending',
      rationale: pick(
        '本周 RustSec 有 4 条高危安全公告在原 6 小时轮询窗口之外披露。提议将调度频率收敛至每 2 小时一次并保持零运行时 LLM 调用，同时满足目标站点的速率限制。',
        'RustSec published 4 critical advisories outside the 6-hour polling window this week. Proposing schedule activation check after tightening cadence to every 2 hours with zero runtime LLM calls.',
      ),
      proposedBy: {
        type: 'agent',
        id: 'tok_ops_agent',
        name: 'extrio-ops-agent',
      },
      payload: {
        enabled: true,
        cronExpression: '0 */2 * * *',
      },
      impactSummary: {
        before: {
          name: srcRustSecName,
          schedule: { enabled: false, cronExpression: '0 */6 * * *' },
        },
        proposed: {
          cronExpression: '0 */2 * * *',
          runtimeLlmCalls: 0,
          estimatedDailyRequests: 12,
          rateLimitCompliant: true,
        },
      },
      payloadDigest: sha256('prop_toggle_schedule_02'),
      webReviewPath: '/proposals/prop_toggle_schedule_02',
      createdAt: '2026-03-24T08:15:00Z',
      expiresAt: '2026-03-27T08:15:00Z',
      decidedAt: null,
      decidedByUserId: null,
      decisionNote: null,
      receipt: {},
    } as unknown as Proposal,
    {
      id: 'prop_intent_03',
      targetType: 'collector',
      targetId: 'src_k8s_releases',
      action: 'update_collector_intent',
      expectedRevision: 4,
      status: 'executed',
      rationale: pick(
        '在 Kubernetes 补丁版本发布日志中补充采集 API 废弃与破坏性变更段落。',
        'Include API deprecation and breaking-change sections from Kubernetes patch release notes.',
      ),
      proposedBy: {
        type: 'agent',
        id: 'tok_release_watcher',
        name: 'extrio-release-watcher',
      },
      payload: {
        intent: pick(
          '采集 Kubernetes 稳定版发布日志、版本标签及 API 废弃通告。',
          'Harvest Kubernetes stable release notes, version tags, and API deprecation notices.',
        ),
      },
      impactSummary: {
        before: {
          name: srcK8sName,
          intent: pick(
            '采集 Kubernetes 稳定版发布日志与版本标签。',
            'Harvest Kubernetes stable release notes and version tags.',
          ),
        },
        proposed: {
          runtimeLlmCalls: 0,
          schemaCompatible: true,
        },
      },
      payloadDigest: sha256('prop_intent_03'),
      webReviewPath: '/proposals/prop_intent_03',
      createdAt: '2026-03-22T14:00:00Z',
      expiresAt: '2026-03-25T14:00:00Z',
      decidedAt: '2026-03-22T14:22:00Z',
      decidedByUserId: 'admin@extrio.local',
      decisionNote: pick(
        '已批准 — 破坏性变更追踪与采集需求 v2 契约保持一致。',
        'Approved — breaking-change tracking aligns with Collection v2.',
      ),
      receipt: {
        auditEventId: 'audit_20260322_k8s_intent',
        executedAt: '2026-03-22T14:22:01Z',
        newRevision: 5,
        runtimeLlmCalls: 0,
      },
    } as unknown as Proposal,
  ]

  const runs: Run[] = [
    {
      id: 'run_openssl_20260324_0900',
      operationId: 'op_run_openssl_0900',
      collectorId: 'src_openssl_advisories',
      collectorName: srcOpenSslName,
      collectorDeleted: false,
      collectionId: 'col_security_advisories',
      collectionName: colSecurityName,
      collectionVersion: '1',
      ruleVersion: 'v2',
      policyVersion: 'policy_src_openssl_advisories_v1',
      status: 'partially_succeeded',
      trigger: 'schedule',
      executionMode: 'incremental',
      runPurpose: 'harvest',
      collectionMode: 'list_detail',
      startedAt: '2026-03-24T09:00:00Z',
      startedAtIso: '2026-03-24T09:00:00Z',
      finishedAtIso: '2026-03-24T09:02:30Z',
      duration: '2m 30s',
      summary: pick(
        '接收 13 条有效安全公告，拒收 1 份扫描版 PDF 通告（确定性运行时已禁用 OCR）。',
        '13 accepted advisories, 1 scanned PDF bulletin rejected (OCR disabled in deterministic runtime).',
      ),
      elapsedMs: 150000,
      listPagesFetched: 2,
      detailUrlsDiscovered: 14,
      detailPagesFetched: 14,
      acceptedCount: 13,
      rejectedCount: 1,
      pendingQualityCount: 1,
      paginationStopReason: 'lookback_boundary',
      runtimeLlmCalls: 0,
      signatureVerified: true,
      items: items.filter((item) => item.collectorId === 'src_openssl_advisories'),
    } as unknown as Run,
    {
      id: 'run_k8s_20260324_0800',
      operationId: 'op_run_k8s_0800',
      collectorId: 'src_k8s_releases',
      collectorName: srcK8sName,
      collectorDeleted: false,
      collectionId: 'col_release_notes',
      collectionName: colReleaseName,
      collectionVersion: '2',
      ruleVersion: 'v3',
      policyVersion: 'policy_src_k8s_releases_v1',
      status: 'succeeded',
      trigger: 'schedule',
      executionMode: 'incremental',
      runPurpose: 'harvest',
      collectionMode: 'list_detail',
      startedAt: '2026-03-24T08:00:00Z',
      startedAtIso: '2026-03-24T08:00:00Z',
      finishedAtIso: '2026-03-24T08:04:12Z',
      duration: '4m 12s',
      summary: pick(
        '使用 Ed25519 签名规则 v3 校验并入库 24 条 Kubernetes 发布日志（0 次 LLM 调用）。',
        '24 Kubernetes release entries verified and committed with Ed25519 signed rule v3 (0 LLM calls).',
      ),
      elapsedMs: 252000,
      listPagesFetched: 3,
      detailUrlsDiscovered: 24,
      detailPagesFetched: 24,
      acceptedCount: 24,
      rejectedCount: 0,
      pendingQualityCount: 0,
      paginationStopReason: 'lookback_boundary',
      runtimeLlmCalls: 0,
      signatureVerified: true,
      items: items.filter((item) => item.collectorId === 'src_k8s_releases'),
    } as unknown as Run,
    {
      id: 'run_pg_20260324_0630',
      operationId: 'op_run_pg_0630',
      collectorId: 'src_postgres_releases',
      collectorName: srcPostgresName,
      collectorDeleted: false,
      collectionId: 'col_release_notes',
      collectionName: colReleaseName,
      collectionVersion: '2',
      ruleVersion: 'v2',
      policyVersion: 'policy_src_postgres_releases_v1',
      status: 'succeeded',
      trigger: 'schedule',
      executionMode: 'incremental',
      runPurpose: 'harvest',
      collectionMode: 'list_detail',
      startedAt: '2026-03-24T06:30:00Z',
      startedAtIso: '2026-03-24T06:30:00Z',
      finishedAtIso: '2026-03-24T06:33:05Z',
      duration: '3m 05s',
      summary: pick(
        '使用 Ed25519 签名规则 v2 校验并入库 16 条 PostgreSQL 发布说明（0 次 LLM 调用）。',
        '16 PostgreSQL release entries verified and committed with Ed25519 signed rule v2 (0 LLM calls).',
      ),
      elapsedMs: 185000,
      listPagesFetched: 2,
      detailUrlsDiscovered: 16,
      detailPagesFetched: 16,
      acceptedCount: 16,
      rejectedCount: 0,
      pendingQualityCount: 0,
      paginationStopReason: 'lookback_boundary',
      runtimeLlmCalls: 0,
      signatureVerified: true,
      items: items.filter((item) => item.collectorId === 'src_postgres_releases'),
    } as unknown as Run,
    {
      id: 'run_rustsec_20260324_0600',
      operationId: 'op_run_rustsec_0600',
      collectorId: 'src_rustsec_advisories',
      collectorName: srcRustSecName,
      collectorDeleted: false,
      collectionId: 'col_security_advisories',
      collectionName: colSecurityName,
      collectionVersion: '1',
      ruleVersion: 'v4',
      policyVersion: 'policy_src_rustsec_advisories_v1',
      status: 'succeeded',
      trigger: 'schedule',
      executionMode: 'incremental',
      runPurpose: 'harvest',
      collectionMode: 'list_detail',
      startedAt: '2026-03-24T06:00:00Z',
      startedAtIso: '2026-03-24T06:00:00Z',
      finishedAtIso: '2026-03-24T06:02:18Z',
      duration: '2m 18s',
      summary: pick(
        '接收 18 条 RustSec 安全公告；1 份多公告合集 PDF 因不符合契约被拒收。',
        '18 RustSec advisories accepted; 1 multi-advisory archive PDF rejected by schema contract.',
      ),
      elapsedMs: 138000,
      listPagesFetched: 2,
      detailUrlsDiscovered: 19,
      detailPagesFetched: 19,
      acceptedCount: 18,
      rejectedCount: 1,
      pendingQualityCount: 1,
      paginationStopReason: 'lookback_boundary',
      runtimeLlmCalls: 0,
      signatureVerified: true,
      items: items.filter((item) => item.collectorId === 'src_rustsec_advisories'),
    } as unknown as Run,
  ]

  const operations: Record<string, Operation> = Object.fromEntries(
    runs.map((run) => [
      run.operationId!,
      {
        id: run.operationId!,
        kind: 'run',
        resourceId: run.id,
        status: 'succeeded',
        phase: 'completed',
        pollAfterMs: 2000,
        queuedAt: run.startedAt,
        startedAt: run.startedAt,
        finishedAt: run.finishedAtIso ?? run.startedAt,
        error: null,
        metrics: {
          listPagesFetched: run.listPagesFetched,
          detailPagesFetched: run.detailPagesFetched,
          acceptedCount: run.acceptedCount,
          rejectedCount: run.rejectedCount,
        },
      } as unknown as Operation,
    ]),
  )

  const aiRuns: AiRunDetail[] = [
    {
      id: 'airun_openssl_v3_draft',
      operationId: 'op_airun_openssl_v3',
      collectorId: 'src_openssl_advisories',
      collectorName: srcOpenSslName,
      taskKind: 'repair',
      status: 'succeeded',
      summary: pick(
        '已为 patchedVersion 字段生成确定性 CSS 选择器，并补充扫描版 PDF 链接拦截守卫。',
        'Drafted deterministic CSS selectors for patchedVersion and guarded PDF bulletin links.',
      ),
      modelProvider: 'openai',
      modelId: 'gpt-4.1-mini',
      totalTokens: 6420,
      modelSummary: {
        invocationCount: 2,
        totalTokens: 6420,
        inputTokens: 4820,
        outputTokens: 1600,
        provider: 'openai',
        modelId: 'gpt-4.1-mini',
      },
      startedAt: '2026-03-24T08:50:00Z',
      startedAtIso: '2026-03-24T08:50:00Z',
      finishedAtIso: '2026-03-24T08:51:12Z',
      attempts: [],
      invocations: [],
    } as unknown as AiRunDetail,
  ]

  const overviewSummary: OverviewSummary = {
    generatedAt: NOW,
    collectorCount: 4,
    activeCollectorCount: 4,
    activeScheduleCount: 4,
    pausedScheduleCount: 0,
    trippedScheduleCount: 0,
    overdueScheduleCount: 0,
    runs24h: { total: 16, succeeded: 15, partial: 1, failed: 0 },
    runs7d: { total: 112, succeeded: 110, partial: 2, failed: 0 },
    verifiedRecordsTotal: 1284,
    rulesVerified: true,
    pendingProposalsCount: 2,
    incidentCount: 1,
    analyticsReady: true,
    analyticsRows: 1284,
    throughputSeries: {
      runs24h: buildSeries24h(),
      runs7d: buildSeries7d(),
    },
    sourceHealth: [
      {
        collectorId: 'src_k8s_releases',
        name: srcK8sName,
        host: 'relnotes.k8s.io',
        lastRunAt: '2026-03-24T08:04:12Z',
        recentRecords: 386,
        recentStatuses: ['succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded'],
        healthRate: 1,
        status: 'healthy',
        limitReached: false,
      },
      {
        collectorId: 'src_openssl_advisories',
        name: srcOpenSslName,
        host: 'openssl-library.org',
        lastRunAt: '2026-03-24T09:02:30Z',
        recentRecords: 298,
        recentStatuses: ['succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'partial'],
        healthRate: 0.93,
        status: 'partial',
        limitReached: false,
      },
      {
        collectorId: 'src_postgres_releases',
        name: srcPostgresName,
        host: 'www.postgresql.org',
        lastRunAt: '2026-03-24T06:33:05Z',
        recentRecords: 356,
        recentStatuses: ['succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded'],
        healthRate: 1,
        status: 'healthy',
        limitReached: false,
      },
      {
        collectorId: 'src_rustsec_advisories',
        name: srcRustSecName,
        host: 'rustsec.org',
        lastRunAt: '2026-03-24T06:02:18Z',
        recentRecords: 244,
        recentStatuses: ['succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded', 'succeeded'],
        healthRate: 1,
        status: 'healthy',
        limitReached: false,
      },
    ],
    attention: [
      {
        collectorId: 'src_openssl_advisories',
        name: srcOpenSslName,
        reason: 'partial_run',
      },
    ],
    dailySchedule: [
      {
        collectorId: 'src_postgres_releases',
        name: srcPostgresName,
        host: 'www.postgresql.org',
        scheduledAt: '2026-03-24T06:30:00Z',
        state: 'completed',
        recordsCount: 16,
        nextRunAt: '2026-03-25T06:30:00Z',
      },
      {
        collectorId: 'src_k8s_releases',
        name: srcK8sName,
        host: 'relnotes.k8s.io',
        scheduledAt: '2026-03-24T08:00:00Z',
        state: 'completed',
        recordsCount: 24,
        nextRunAt: '2026-03-24T12:00:00Z',
      },
      {
        collectorId: 'src_openssl_advisories',
        name: srcOpenSslName,
        host: 'openssl-library.org',
        scheduledAt: '2026-03-24T09:00:00Z',
        state: 'completed',
        recordsCount: 13,
        nextRunAt: '2026-03-24T11:00:00Z',
      },
      {
        collectorId: 'src_rustsec_advisories',
        name: srcRustSecName,
        host: 'rustsec.org',
        scheduledAt: '2026-03-24T12:00:00Z',
        state: 'scheduled',
        recordsCount: 0,
        nextRunAt: '2026-03-24T12:00:00Z',
      },
    ],
  } as unknown as OverviewSummary

  const runtimeDiagnostics: RuntimeDiagnostics = {
    ready: true,
    reason: null,
    ocr: { configured: false, enabled: false },
    slots: {
      http: { used: 1, limit: 8 },
      browser: { used: 0, limit: 2 },
      ai: { used: 0, limit: 2 },
    },
    proxyHealth: { degraded: 0, tripped: 0 },
  } as unknown as RuntimeDiagnostics

  const agentTokens: AgentToken[] = [
    {
      id: 'tok_release_watcher',
      name: 'extrio-release-watcher',
      tokenPrefix: 'ext_sbx_rw01',
      role: 'engineer',
      scopes: ['read:all', 'data:read', 'analytics:query', 'proposals:create'],
      createdByUserId: 'user_sandbox_admin',
      createdAt: '2026-03-05T08:00:00Z',
      expiresAt: '2026-06-05T08:00:00Z',
      revokedAt: null,
      lastUsedAt: '2026-03-24T09:05:00Z',
      ownerType: 'service',
      allowedCollectionIds: ['col_release_notes', 'col_security_advisories'],
      replacedByTokenId: null,
      graceUntil: null,
      status: 'active',
    } as unknown as AgentToken,
    {
      id: 'tok_ops_agent',
      name: 'extrio-ops-agent',
      tokenPrefix: 'ext_sbx_op02',
      role: 'viewer',
      scopes: ['data:read', 'analytics:query', 'proposals:create'],
      createdByUserId: 'user_sandbox_admin',
      createdAt: '2026-03-10T10:00:00Z',
      expiresAt: '2026-06-10T10:00:00Z',
      revokedAt: null,
      lastUsedAt: '2026-03-24T08:15:00Z',
      ownerType: 'service',
      allowedCollectionIds: ['col_security_advisories'],
      replacedByTokenId: null,
      graceUntil: null,
      status: 'active',
    } as unknown as AgentToken,
  ]

  const modelConfiguration: ModelConfiguration = {
    providers: [
      {
        id: 'prov_openai_sandbox',
        name: pick('OpenAI（仅规则草案阶段）', 'OpenAI (Draft-Only)'),
        provider: 'openai',
        baseUrl: 'https://api.openai.com/v1',
        enabled: true,
        hasApiKey: true,
        ready: true,
      } as unknown as ModelConfiguration['providers'][number],
    ],
    models: [
      {
        id: 'model_gpt41_mini',
        providerId: 'prov_openai_sandbox',
        modelId: 'gpt-4.1-mini',
        enabled: true,
        isDefault: true,
        updatedAt: '2026-03-15T10:00:00Z',
        limits: { contextTokens: 128000, maxInputTokens: 64000, maxOutputTokens: 8192, reasoningTokens: 0 },
      },
    ],
    defaultModelId: 'model_gpt41_mini',
    updatedAt: '2026-03-15T10:00:00Z',
  }

  const platformSettings: PlatformSettings = {
    defaultTimezone: 'UTC',
    maxConcurrentHttpRuns: 8,
    maxConcurrentBrowserRuns: 2,
  } as unknown as PlatformSettings

  const networkSettings: NetworkSettings = {
    defaultProxyPoolId: null,
    respectRobotsTxt: true,
  } as unknown as NetworkSettings

  const proxyPools: ProxyPool[] = []
  const opsAlerts: OpsAlertChannel[] = []
  const deliveryTargets: DeliveryTarget[] = []
  const users: User[] = [
    {
      id: user.id,
      username: user.username,
      displayName: user.displayName,
      role: user.role,
      active: true,
      createdAt: '2026-03-01T00:00:00Z',
      updatedAt: NOW,
    } as unknown as User,
  ]

  const sites: Site[] = collectors.map((c) => ({
    host: c.sourceHost,
    collectorCount: 1,
    activeScheduleCount: 1,
    pausedScheduleCount: 0,
    status: c.id === 'src_openssl_advisories' ? 'partial' : 'healthy',
  } as unknown as Site))

  return {
    locale,
    user,
    collectionVersions,
    collections,
    accessProfiles,
    collectors,
    items,
    proposals,
    runs,
    operations,
    aiRuns,
    overviewSummary,
    runtimeDiagnostics,
    agentTokens,
    modelConfiguration,
    platformSettings,
    networkSettings,
    proxyPools,
    opsAlerts,
    deliveryTargets,
    users,
    sites,
  }
}

const SANDBOX_DATASETS: Record<SandboxLocale, SandboxDataset> = {
  en: buildSandboxDataset('en'),
  zh: buildSandboxDataset('zh'),
}

export function getSandboxDataset(locale?: SandboxLocale): SandboxDataset {
  return SANDBOX_DATASETS[locale ?? resolveSandboxLocale()]
}

export function getSandboxUser(locale?: SandboxLocale): SandboxUser {
  return getSandboxDataset(locale).user
}

export const sandboxUser = SANDBOX_DATASETS.en.user
export const sandboxCollectionVersions = SANDBOX_DATASETS.en.collectionVersions
export const sandboxCollections = SANDBOX_DATASETS.en.collections
export const sandboxAccessProfiles = SANDBOX_DATASETS.en.accessProfiles
export const sandboxCollectors = SANDBOX_DATASETS.en.collectors
export const sandboxItems = SANDBOX_DATASETS.en.items
export const sandboxProposals = SANDBOX_DATASETS.en.proposals
export const sandboxRuns = SANDBOX_DATASETS.en.runs
export const sandboxOperations = SANDBOX_DATASETS.en.operations
export const sandboxAiRuns = SANDBOX_DATASETS.en.aiRuns
export const sandboxOverviewSummary = SANDBOX_DATASETS.en.overviewSummary
export const sandboxRuntimeDiagnostics = SANDBOX_DATASETS.en.runtimeDiagnostics
export const sandboxAgentTokens = SANDBOX_DATASETS.en.agentTokens
export const sandboxModelConfiguration = SANDBOX_DATASETS.en.modelConfiguration
export const sandboxPlatformSettings = SANDBOX_DATASETS.en.platformSettings
export const sandboxNetworkSettings = SANDBOX_DATASETS.en.networkSettings
export const sandboxProxyPools = SANDBOX_DATASETS.en.proxyPools
export const sandboxOpsAlerts = SANDBOX_DATASETS.en.opsAlerts
export const sandboxDeliveryTargets = SANDBOX_DATASETS.en.deliveryTargets
export const sandboxUsers = SANDBOX_DATASETS.en.users
export const sandboxSites = SANDBOX_DATASETS.en.sites

export function sandboxCollectionDetail(id: string, locale?: SandboxLocale): CollectionDetail | null {
  const dataset = getSandboxDataset(locale)
  const col = dataset.collections.find((c) => c.id === id)
  if (!col) return null
  const sources = dataset.collectors.filter((s) => s.collectionId === id)
  const fields = col.fieldDraft?.fields ?? []
  return {
    ...col,
    sources,
    sourceContracts: sources.map((s) => ({
      sourceId: s.id,
      sourceName: s.name,
      boundVersionId: col.activeVersion?.id ?? null,
      boundVersionNumber: col.activeVersion?.versionNumber ?? col.latestVersionNumber ?? 1,
      fields,
    })),
  } as unknown as CollectionDetail
}

export function sandboxDatasetSummary(id: string): DatasetSummary {
  const totalRecords = id === 'col_release_notes' ? 742 : id === 'col_security_advisories' ? 542 : 0
  const rejectedRecords = id === 'col_security_advisories' ? 2 : 0
  return {
    collectionId: id,
    totalRecords,
    acceptedRecords: Math.max(0, totalRecords - rejectedRecords),
    rejectedRecords,
    latestObservedAt: NOW,
  } as unknown as DatasetSummary
}

export function sandboxRunEvidence(runId: string): RunEvidenceStatus {
  return {
    runId,
    available: true,
    artifactCount: 4,
    signedRuleVerified: true,
    runtimeLlmCalls: 0,
  } as unknown as RunEvidenceStatus
}
