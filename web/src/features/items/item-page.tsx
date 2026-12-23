import { useQuery } from '@tanstack/react-query'
import { useMemo, useState } from 'react'
import type { TFunction } from 'i18next'
import { ArrowRight, Braces, CheckCircle2, ExternalLink, FileText, Fingerprint, GitCompareArrows, History, Link2, Network, ShieldCheck } from 'lucide-react'
import { Link, useParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { api } from '@/api/client'
import type { HarvestItem, ItemObservation } from '@/api/types'
import { StatusBadge } from '@/components/status-badge'
import { collectorSourceLabel } from '@/features/collectors/collector-presentation'
import { DeletedSourceBadge } from '@/features/collectors/collector-management'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { DetailPanel } from '@/components/detail-panel'
import '@/features/runs/run-detail.css'
import './item-detail.css'
import { RetryItem } from './retry-item'
import { QueryError } from '@/components/query-error'
import { useWorkspaceLink, useWorkspaceSection } from '@/lib/workspace-navigation'
import { boundedPreview, publishedTimeLabel, readableContent } from '@/lib/content-presentation'

export function ItemPage() {
  const { t } = useTranslation('items')
  const { itemId = '' } = useParams()
  const workspaceLink = useWorkspaceLink()
  const [rawContent, setRawContent] = useState(false)
  const query = useQuery({ queryKey: ['item', itemId], queryFn: () => api.item(itemId) })
  const [section, setSection] = useWorkspaceSection(['content','fields','revisions','quality','lineage'], query.data?.decision === 'rejected' ? 'quality' : 'content')
  const body = useMemo(() => readableContent(query.data?.content ?? ''), [query.data?.content])
  if (query.isLoading) return <div className="page-frame"><Skeleton className="h-96 w-full" /></div>
  const item = query.data
  if (!item && query.error) return <div className="page-frame"><QueryError error={query.error} onRetry={() => void query.refetch()} retrying={query.isFetching} /></div>
  if (!item) return <div className="empty-state"><h1>{t('detail.notFound')}</h1><Button asChild><Link to="/items">{t('detail.backToItems')}</Link></Button></div>

  const revisionLabel = item.revision === null ? t('detail.revisionMissing') : t('detail.revision', { count: item.revision })
  const businessFacts = [
    [t('detail.factBuyer'), item.buyer],
    [t('detail.factRegion'), item.region],
    [t('detail.factBudget'), item.budget],
  ].filter(([, value]) => hasUsefulBusinessValue(value))
  const extracted = item.extractedData && Object.keys(item.extractedData).length
    ? item.extractedData : { buyer: item.buyer, region: item.region, budget: item.budget }
  const resolution = item.lineage.documentResolution
  const documents = Array.isArray(resolution?.documents) ? resolution.documents as Record<string, unknown>[] : []
  const resolvedIdentity = resolution?.kind === 'eps_public_template_render' && !resolution.error
    && resolution.renderedTitle === item.title && Array.isArray(resolution.identityListTitles)
    && resolution.identityListTitles.some((label: unknown) => typeof label === 'string' && titlesConsistent(label, item.listTitle))
  const titleConsistent = titlesConsistent(item.title, item.listTitle) || resolvedIdentity

  return (
    <div className="run-workbench item-workbench">
      <div className="run-page-main item-page-main">
        <QueryError error={query.error} onRetry={() => void query.refetch()} retrying={query.isFetching} />
        <header className="run-page-header item-page-header">
          <div>
            <div className="title-line"><h1>{item.title}</h1><StatusBadge status={item.decision} /></div>
            <div className="run-header-subtitle">
              <span className="item-source-context">{collectorSourceLabel(item.collectorName, item.sourceHost)}</span>{item.collectorDeleted && <DeletedSourceBadge />}
              <span className="run-header-meta">{t('detail.publishedLine', { publishedAt: publishedTimeLabel(item.publishedAt, t('common:dataValue.missing')), revision: revisionLabel })}</span>
            </div>
          </div>
          <Button asChild variant="outline"><a href={item.sourceUrl} target="_blank" rel="noreferrer">{t('detail.openSource')} <ExternalLink /></a></Button>
        </header>

        <Tabs value={section} onValueChange={setSection} className="run-workspace-tabs item-workspace-tabs">
          <div className="run-workspace-nav item-workspace-nav">
            <TabsList variant="line" aria-label={t('detail.viewsAria')}>
              <TabsTrigger value="content"><FileText />{t('detail.tabContent')}</TabsTrigger>
              <TabsTrigger value="fields"><Braces />{t('detail.tabFields')}</TabsTrigger>
              <TabsTrigger value="revisions"><GitCompareArrows />{t('detail.tabRevisions')}{item.observationHistory.length > 0 && <span className="tab-count neutral">{item.observationHistory.length}</span>}</TabsTrigger>
              <TabsTrigger value="quality"><ShieldCheck />{t('detail.tabQuality')}</TabsTrigger>
              <TabsTrigger value="lineage"><Fingerprint />{t('detail.tabLineage')}</TabsTrigger>
            </TabsList>
          </div>

          <TabsContent value="content" className="run-tab-panel item-tab-panel">
            <DetailPanel aria-label={t('detail.summaryAria')} className={`item-record-summary ${item.decision === 'accepted' ? 'success' : 'danger'}`}>
              <div className="item-summary-heading">
                <div><h2>{item.decision === 'accepted' ? t('detail.normalizedAvailable') : t('detail.rejectedByGate')}</h2><p>{item.changeType ? changeTypeLabel(item.changeType, t) : t('detail.notVersioned')}</p></div>
                <dl className="item-summary-facts">
                  <div><dt>{t('detail.publishedAt')}</dt><dd>{publishedTimeLabel(item.publishedAt, t('common:dataValue.missing'))}</dd></div>
                  <div><dt>{t('detail.observedAt')}</dt><dd>{item.observedAt}</dd></div>
                  <div><dt>{t('detail.currentVersion')}</dt><dd>{revisionLabel}</dd></div>
                  <div><dt>{t('detail.observationCount')}</dt><dd>{t('detail.observationCountValue', { count: item.observationHistory.length })}</dd></div>
                </dl>
              </div>
            </DetailPanel>

            <DetailPanel className="run-detail-section item-record-section">
              <header><div><h2>{t('detail.announcementTitle')}</h2><p>{t('detail.announcementSubtitle')}</p></div>{body.isHtml && <div className="segmented" role="group" aria-label={t('detail.bodyView')}><Button size="sm" variant={rawContent ? 'ghost' : 'secondary'} aria-pressed={!rawContent} onClick={() => setRawContent(false)}>{t('detail.readable')}</Button><Button size="sm" variant={rawContent ? 'secondary' : 'ghost'} aria-pressed={rawContent} onClick={() => setRawContent(true)}><Braces />HTML</Button></div>}</header>
              {businessFacts.length > 0 && <dl className="item-business-fields">
                {businessFacts.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
              </dl>}
              <div className={`item-body-reading${item.content ? '' : ' is-empty'}`}>
                {rawContent && body.isHtml ? <pre className="item-raw-content">{item.content}</pre> : <p>{body.text || t('detail.bodyMissing')}</p>}
              </div>
            </DetailPanel>
          </TabsContent>

          <TabsContent value="fields" className="run-tab-panel item-tab-panel">
            <DetailPanel className="run-detail-section">
              <dl className="item-structured-fields">
                {Object.entries(extracted).map(([key, value]) =>
                  <div key={key}><dt>{key}</dt><dd>{typeof value === 'string' ? value : JSON.stringify(value, null, 2)}</dd></div>)}
              </dl>
            </DetailPanel>
          </TabsContent>

          <TabsContent value="revisions" className="run-tab-panel item-tab-panel">
            <DetailPanel className="run-detail-section">
              <header><div><h2>{t('detail.revisionTitle')}</h2><p>{revisionLabel} · {item.changeType ? changeTypeLabel(item.changeType, t) : t('detail.noPublishableVersion')}</p></div><Badge variant="outline">{t('detail.changeCount', { count: item.changeSummary.length })}</Badge></header>
              {item.changeSummary.length > 0 ? <div className="revision-diff item-revision-diff">{item.changeSummary.map((change) => <div key={change.field}><code>{change.field}</code><span className="diff-before">− {boundedPreview(change.before, 300)}</span><ArrowRight /><span className="diff-after">+ {boundedPreview(change.after, 300)}</span></div>)}</div> : <div className="revision-empty"><GitCompareArrows /><div><strong>{item.revision === null ? t('detail.revisionNotGenerated') : t('detail.firstRevision')}</strong><p>{item.revision === null ? t('detail.revisionRejectedDetail') : t('detail.firstRevisionDetail')}</p></div></div>}
            </DetailPanel>

            <DetailPanel className="run-detail-section">
              <header><div><h2>{t('detail.observationTitle')}</h2><p>{t('detail.observationSubtitle')}</p></div></header>
              {item.observationHistory.length > 0 ? <div className="observation-list item-observation-list">
                {item.observationHistory.map(observation =>
                  <ObservationRow key={observation.itemId ?? observation.id} observation={observation} />)}
              </div> : <div className="card-empty">{t('detail.observationEmpty')}</div>}
            </DetailPanel>
          </TabsContent>

          <TabsContent value="quality" className="run-tab-panel item-tab-panel">
            <DetailPanel className="run-detail-section">
              <header><div><h2>{t('detail.qualityTitle')}</h2><p>{item.decision === 'accepted' ? t('detail.qualityAcceptedDetail') : t('detail.qualityRejectedDetail')}</p></div><RetryItem key={item.id} item={item} /></header>
              {item.rejectionReason && <div className="rejection-banner item-quality-rejection"><strong>{t('detail.rejectionReason')}</strong><p>{item.rejectionReason}</p></div>}
              <div className="run-proof-grid item-quality-grid">
                <article className={item.decision === 'accepted' ? 'verified' : 'warning'}><ShieldCheck /><span><strong>{item.decision === 'accepted' ? t('detail.qualityGatePassed') : t('detail.qualityGateRejected')}</strong><small>{item.decision === 'accepted' ? t('detail.qualityGatePassedDetail') : t('detail.qualityGateRejectedDetail')}</small></span></article>
                <article className={titleConsistent ? 'verified' : 'warning'}><CheckCircle2 /><span><strong>{resolvedIdentity ? t('detail.noticeIdentityMatched') : titleConsistent ? t('detail.titleMatch') : t('detail.titleMismatch')}</strong><small>{resolvedIdentity ? t('detail.noticeIdentityDetail') : titleConsistent ? t('detail.titleConsistent') : t('detail.titleInconsistent')}</small></span></article>
                <article className="verified"><Network /><span><strong>{t('detail.sourceBoundaryPassed')}</strong><small>{item.sourceHost}</small></span></article>
                <article className={item.content ? 'verified' : 'neutral'}><FileText /><span><strong>{item.content ? t('detail.bodyExtracted') : t('detail.bodyNotExtracted')}</strong><small>{item.content ? t('detail.bodyAvailable') : t('detail.bodyUnavailableDetail')}</small></span></article>
              </div>
            </DetailPanel>
          </TabsContent>

          <TabsContent value="lineage" className="run-tab-panel item-tab-panel">
            {resolution && <DetailPanel className="run-detail-section item-lineage-section">
              <header><div><h2>{t('detail.documentResolution')}</h2><p>{t(`detail.resolutionKinds.${String(resolution.kind)}`, { defaultValue: String(resolution.kind ?? '') })}</p></div><FileText /></header>
              {typeof resolution.error === 'string' && <div className="rejection-banner item-quality-rejection"><strong>{t('detail.rejectionReason')}</strong><p>{resolution.error}</p></div>}
              <dl className="run-scope-grid">
                {typeof resolution.originalPublishedAt === 'string' && <div><dt>{t('resolutionV2.originalDate')}</dt><dd>{resolution.originalPublishedAt}</dd></div>}
                {typeof resolution.publisherPublishedAt === 'string' && <div><dt>{t('resolutionV2.publisherDate')}</dt><dd>{resolution.publisherPublishedAt}</dd></div>}
                {(resolution.noticeOutcome === 'failed' || resolution.noticeOutcome === 'awarded') && <div><dt>{t('resolutionV2.outcome')}</dt><dd>{t(`resolutionV2.${resolution.noticeOutcome}`)}</dd></div>}
              </dl>
              <div className="item-lineage-links">{documents.map((document, index) => {
                const url = typeof document.url === 'string' && /^https?:\/\//.test(document.url) ? document.url : null
                return <article key={index}><Link2 /><span><small>{t(`detail.documentRoles.${String(document.role)}`, { defaultValue: String(document.role ?? '') })}{typeof document.pages === 'number' && ` · PDF · ${document.pages} ${t('detail.pdfPages')}`}</small>{url && <a href={url} target="_blank" rel="noreferrer">{url} <ExternalLink /></a>}</span></article>
              })}</div>
              <details className="run-technical-details item-technical-details"><summary><Braces /><span><strong>{t('detail.documentEvidence')}</strong><small>{String(resolution.profile)}</small></span><ArrowRight /></summary><pre className="item-raw-content">{JSON.stringify(resolution, null, 2)}</pre></details>
            </DetailPanel>}
            <DetailPanel className="run-detail-section item-lineage-section">
              <header><div><h2>{t('detail.lineageTitle')}</h2><p>{t('detail.lineageSubtitle')}</p></div><Fingerprint /></header>
              <div className="item-lineage-links">
                <article><Network /><span><small>{t('detail.collectorLabel')}</small>{item.collectorDeleted ? <strong>{collectorSourceLabel(item.collectorName, item.sourceHost)}</strong> : <Link to={workspaceLink(`/collectors/${item.collectorId}`)}>{collectorSourceLabel(item.collectorName, item.sourceHost)} <ArrowRight /></Link>}</span></article>
                <article><Link2 /><span><small>{t('detail.sourceLabel')}</small><a href={item.sourceUrl} target="_blank" rel="noreferrer">{item.sourceUrl} <ExternalLink /></a></span></article>
                <article><History /><span><small>{t('detail.latestRunLabel')}</small><Link to={workspaceLink(`/runs/${item.lineage.runId}`)}>{t('detail.viewRunRecord')} <ArrowRight /></Link></span></article>
              </div>
              <details className="run-technical-details item-technical-details">
                <summary><Braces /><span><strong>{t('detail.technicalTitle')}</strong><small>{t('detail.technicalSubtitle')}</small></span><ArrowRight /></summary>
                <dl>
                  <div><dt>Entity key</dt><dd><code>{item.entityKey}</code></dd></div>
                  <div><dt>Run ID</dt><dd><code>{item.lineage.runId}</code></dd></div>
                  <div><dt>Source Revision</dt><dd><code>{item.lineage.sourceRevision}</code></dd></div>
                  <div><dt>Collection Version</dt><dd><code>{item.lineage.collectionVersion}</code></dd></div>
                  <div><dt>Rule Version</dt><dd><code>{item.lineage.ruleVersion}</code></dd></div>
                  <div><dt>Observation ID</dt><dd><code>{item.lineage.observationId ?? t('detail.observationIdMissing')}</code></dd></div>
                  <div><dt>Artifact ID</dt><dd><code>{item.lineage.artifactId}</code></dd></div>
                </dl>
              </details>
            </DetailPanel>
          </TabsContent>
        </Tabs>
      </div>
    </div>
  )
}

function titlesConsistent(detailTitle: string, listTitle: string) {
  return normalizeTitle(detailTitle) === normalizeTitle(listTitle)
}

function normalizeTitle(value: string) {
  return value
    .normalize('NFKC')
    .trim()
    .toLocaleLowerCase()
    .replace(/^(?:【[^】]{1,20}】|\[[^\]]{1,20}\]|\([^)]{1,20}\)|（[^）]{1,20}）)/u, '')
    .replace(/[^\p{L}\p{N}]+/gu, '')
}

function ObservationRow({ observation }: { observation: ItemObservation }) {
  const { t } = useTranslation('items')
  const link = useWorkspaceLink()
  const decision = observation.decision ?? observation.outcome
  return <div>
    <span className="observation-marker">{decision === 'accepted' ? <CheckCircle2 /> : <History />}</span>
    <div>
      <strong>{observation.observedAt}</strong>
      <div className="flex flex-wrap items-center gap-2">
        <StatusBadge status={decision} />
        {observation.rejectionReason && <span>{observation.rejectionReason}</span>}
        {observation.revision && <span>{t('detail.revision', { count: observation.revision })}</span>}
        {observation.changeType && <span>{changeTypeLabel(observation.changeType, t)}</span>}
      </div>
      <small className="flex flex-wrap justify-end gap-3">
        {observation.itemId && <Link to={link(`/items/${observation.itemId}`)}>{t('detail.viewObservationItem')}</Link>}
        <Link to={link(`/runs/${observation.runId}`)}>{t('detail.viewObservationRun')} <ArrowRight /></Link>
      </small>
    </div>
  </div>
}

function changeTypeLabel(type: NonNullable<HarvestItem['changeType']>, t: TFunction) {
  return { new: t('detail.change.new'), updated: t('detail.change.updated'), unchanged: t('detail.change.unchanged') }[type]
}

function hasUsefulBusinessValue(value: string) {
  return !['', '不适用', '未标注', '未披露', '字段缺失', '未知'].includes(value.trim())
}
