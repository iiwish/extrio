import type { components } from './generated/schema'

type Schemas = components['schemas']

export type Proposal = Schemas['Proposal']
export type ProposalList = Schemas['ProposalList']
export type Overview = Schemas['Overview']
export type OverviewBucket = Schemas['OverviewBucket']

export type DatasetSummary = Schemas['DatasetSummary']
export type Collection = Schemas['Collection']
export type CollectionInput = Schemas['CollectionInput']
export type CollectionField = Schemas['CollectionField']
export type CollectionVersion = Schemas['CollectionVersion']
export type CollectionVersionPublishInput = Schemas['CollectionVersionPublishInput']
export type CollectionVersionList = Schemas['CollectionVersionList']
export type CollectionTemplate = Schemas['CollectionTemplate']
export type CollectionTemplateList = Schemas['CollectionTemplateList']
export type FieldSuggestion = Schemas['FieldSuggestion']
export type FieldSuggestionList = Schemas['FieldSuggestionList']
export type FieldSuggestionInput = Schemas['FieldSuggestionInput']
export type ApplyTemplateInput = Schemas['ApplyTemplateInput']
export type ApplySuggestionInput = Schemas['ApplySuggestionInput']
export type CollectionMigrationPlan = Schemas['CollectionMigrationPlan']
export type CollectionMigrationInput = Schemas['CollectionMigrationInput']
export type CancelCollectionMigrationInput = Schemas['CancelCollectionMigrationInput']
export type SourceFieldContract = Schemas['SourceFieldContract']
export type CollectionUpdateInput = Schemas['CollectionUpdateInput']
export type CollectionDetail = Omit<Schemas['CollectionDetail'], 'sources'> & { sources: CollectorDetail[] }

export type CollectorStatus = Schemas['CollectorStatus']
export type RunStatus = Schemas['RunStatus']
export type OperationStatus = Schemas['OperationStatus']
export type OperationPhase = Schemas['OperationPhase']
export type CollectionMode = Schemas['CollectionMode']
export type ItemDecision = Schemas['ItemDecision']
export type FieldReviewDecision = Schemas['FieldReviewDecision']
export type ModelProvider = Schemas['ModelProvider']
export type AuthUser = Schemas['AuthUser']
export type AuthState = Schemas['AuthState']
export type AuthSetupInput = Schemas['AuthSetupInput']
export type AuthLoginInput = Schemas['AuthLoginInput']
export type UserRole = Schemas['UserRole']
export type User = Schemas['User']
export type UserPage = Schemas['UserPage']
export type CreateUserInput = Schemas['CreateUserInput']
export type UpdateUserInput = Schemas['UpdateUserInput']

export type PlatformError = Schemas['PlatformError']
export type SiteSchedulePolicy = Schemas['SiteSchedulePolicy']
export type SiteScheduleResult = Schemas['SiteScheduleResult']
export type ThroughputPoint = Schemas['ThroughputPoint']
export type SourceHealth = Schemas['SourceHealth']
export type ScheduleEvent = Schemas['ScheduleEvent']
export type OverviewSummary = Schemas['OverviewSummary']
export type ScheduleSummary = Schemas['ScheduleSummary']
export type EffectiveRateLimit = Schemas['EffectiveRateLimit']
export type Site = Schemas['Site']
export type SiteList = Schemas['SiteList']
export type SitePauseResult = Schemas['SitePauseResult']
export type SiteResumeResult = Schemas['SiteResumeResult']
export type SiteNetworkInput = Schemas['SiteNetworkInput']
export type SiteNetworkResult = Schemas['SiteNetworkResult']
export type FailureClusterList = Schemas['FailureClusterList']
export type Operation = Schemas['Operation']
export type RuntimeDiagnostics = Schemas['RuntimeDiagnostics']
export type RunEvidenceStatus = Schemas['RunEvidence']
export type OperationActivity = Schemas['OperationActivity']
export type CandidateField = Schemas['CandidateField']
export type GatherSpec = Omit<Schemas['gather-spec.schema'], '$defs' | 'collect'> & {
  collect: Omit<Schemas['collect'], 'list'> & {
    list: Omit<Schemas['listStage'], 'filterVariants'> & { filterVariants?: FilterVariant[] }
  }
}
export type CandidateRule = Omit<Schemas['CandidateRule'], 'gatherSpec'> & { gatherSpec: GatherSpec }
export type ItemLineage = Schemas['ItemLineage']
export type HarvestItem = Schemas['HarvestResult']
export type ItemObservation = HarvestItem['observationHistory'][number]
export type Run = Schemas['Run']
export type RecoveryBatch = Schemas['RecoveryBatch']
export type AiRun = Schemas['AiRun']
export type AiRunDetail = Schemas['AiRunDetail']
export type AiAttempt = Schemas['AiAttempt']
export type ModelInvocation = Schemas['ModelInvocation']
export type OpsAlertChannel = Schemas['OpsAlertChannel']
// PATCH can omit fields with server defaults. Only creation requires name, URL and events.
export type OpsAlertPatch = Partial<Schemas['OpsAlertPatch']>
export type OpsAlertInput = OpsAlertPatch & Required<Pick<OpsAlertPatch, 'name' | 'url' | 'events'>>
export type OpsAlertTestResult = Schemas['OpsAlertTestResult']
export type AccessInjection = AccessProfileInput['injectionSpec']
export type ProfileBinding = Schemas['ProfileBinding']
export type AccessProfileVerification = Schemas['AccessProfileVerification']
export type AccessProfile = Schemas['AccessProfile']
export type AccessProfileInput = Schemas['AccessProfileInput']
export type Collector = Schemas['Collector']
export type CollectionPolicy = Schemas['CollectionPolicy']
export type CollectionPolicyInput = Schemas['CollectionPolicyInput']
export type CollectorSchedule = Schemas['CollectorSchedule']
export type CollectorScheduleInput = Schemas['CollectorScheduleInput']
export type CollectorDetail = Omit<Schemas['CollectorDetail'], 'candidate'> & {
  candidate: CandidateRule | null
  collectionFields?: CollectionField[]
}
export type CreateCollectorInput = Schemas['CreateCollectorInput']
export type ExplorationInput = Schemas['ExplorationInput']
export type UpdateCollectorInput = Schemas['UpdateCollectorInput']
export type CollectorLifecyclePlan = Schemas['CollectorLifecyclePlan']
export type CollectorLifecycleInput = Schemas['CollectorLifecycleInput']
export type CollectorLifecycleResult = CollectorDetail | { id: string; deleted: true }
export type CollectorReassignmentPlan = Schemas['CollectorReassignmentPlan']
export type CollectorReassignmentInput = Schemas['CollectorReassignmentInput']
export type CollectionAttribution = Schemas['CollectionAttribution']
export type IntakeBatchInput = Schemas['IntakeBatchInput']
export type IntakeBatch = Schemas['IntakeBatch']
export type IntakeBatchDetail = Schemas['IntakeBatchDetail']
export type IntakeBatchList = Schemas['IntakeBatchList']
// openapi-typescript widens anyOf(required) in filterVariants to unknown.
export type FilterVariant = {
  id: string
  label: string
  queryParams?: Schemas['queryParams']
  body?: Schemas['requestBody']
  clickSelectors?: string[]
}
export type CandidateRuleEditInput = Omit<Schemas['CandidateRuleEditInput'], 'filterVariants'> & { filterVariants?: FilterVariant[] | null }
export type CreateCollectorsInput = Schemas['CreateCollectorsInput']
export type RepairInput = Schemas['RepairInput']
export type BatchCollectorImportItem = Omit<Schemas['BatchCollectorImportItem'], 'collector'> & { collector: CollectorDetail | null }
export type BatchCollectorImportResult = Omit<Schemas['BatchCollectorImportResult'], 'results'> & { results: BatchCollectorImportItem[] }
export type CollectorPage = Omit<Schemas['CollectorPage'], 'items'> & { items: CollectorDetail[] }
export type RunPage = Schemas['RunPage']
export type CollectionPage = Schemas['CollectionPage']
export type NumberedPagination = Schemas['NumberedPagination']
export type AiRunPage = Schemas['AiRunPage']
// The console requests full session records without projection.
export type ItemPage = Omit<Schemas['ItemPage'], 'items'> & { items: HarvestItem[] }
export type AgentToken = Schemas['AgentToken']
export type AgentTokenInput = Schemas['AgentTokenInput']
export type IssuedAgentToken = Schemas['IssuedAgentToken']
export type ModelSetting = Schemas['ModelSetting']
export type ModelSettingInput = Schemas['ModelSettingInput']
export type PlatformSettings = Schemas['PlatformSettings']
export type PlatformSettingsInput = Schemas['PlatformSettingsInput']
export type ModelConfiguration = Schemas['ModelConfiguration']
export type ModelConfigurationInput = Schemas['ModelConfigurationInput']
export type ModelProviderConfiguration = Schemas['ModelProviderConfiguration']
export type ModelProviderConfigurationInput = Schemas['ModelProviderConfigurationInput']
export type ModelConfigurationItem = Schemas['ModelConfigurationItem']
export type ModelConfigurationItemInput = Schemas['ModelConfigurationItemInput']
export type DeliveryTarget = Schemas['DeliveryTarget']
export type DeliveryTargetTestResult = Schemas['DeliveryTargetTestResult']
// The generator treats the required-only allOf branch as Record<string, never>
// and properties with defaults as required, including for PATCH.
export type DeliveryTargetUpdateInput = Partial<Schemas['DeliveryTargetUpdateInput']>
export type DeliveryTargetInput = DeliveryTargetUpdateInput &
  Pick<DeliveryTarget, 'name' | 'kind' | 'host' | 'databaseName' | 'username'>
export type Sink = Schemas['Sink']
export type SinkPage = Schemas['SinkPage']
export type SinkInput = Schemas['SinkInput']
export type SinkUpdateInput = Schemas['SinkUpdateInput']
export type DeliveryStatus = Schemas['DeliveryStatus']
export type Delivery = Schemas['Delivery']
export type DeliveryAttempt = Schemas['DeliveryAttempt']
export type DeliverySummary = Schemas['DeliverySummary']
export type DeliveryDetail = Schemas['DeliveryDetail']
export type DeliveryPage = Schemas['DeliveryPage']
export type ExportFormat = 'csv' | 'jsonl' | 'duckdb' | 'parquet'

export type NetworkSettings = Schemas['NetworkSettings']
export type ProxyPool = Schemas['ProxyPool']
export type ProxyEndpoint = Schemas['ProxyEndpoint']
export type EgressPolicy = Schemas['EgressPolicy']
export type RateLimitOverride = Schemas['RateLimitOverride']
// Required-only allOf branches generate Record<string, never>. Restore their required keys.
export type ProxyPoolInput = Partial<Schemas['ProxyPoolPatch']> & Pick<ProxyPool, 'name' | 'mode'>
export type ProxyEndpointInput = Partial<Schemas['ProxyEndpointPatch']> & Pick<ProxyEndpoint, 'scheme' | 'host' | 'port'>
