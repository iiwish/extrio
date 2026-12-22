# Extrio 控制面 API 合同

## 实例、取消与证据

`GET /api/v1/runtime` 需认证，返回 ready/reason、liveWorkers/mismatchedWorkers、最多 50 个 Worker 的 ID/lastSeen/deploymentMatches、queuedJobs/runningJobs/oldestDueSeconds 和检查时间；不返回服务器路径、配置明文或凭据。公开 `/healthz` 是存活，`/readyz` 只返回 ready，未就绪使用 503。

`POST /api/v1/operations/{id}/cancel` 要求 engineer/administrator 和 Idempotency-Key。排队任务可直接进入 cancelled；执行中先保存 cancelRequested，终态由持有租约的 Worker 完成，不能把响应成功理解为进程已停止。终态幂等，过期租约无提交权，取消/超时不推进 Checkpoint。

`GET /api/v1/runs/{id}/evidence` 需认证，返回实际 mode/state、文件数、校验字节数、到期时间和 canReplay/replayReason。当前本地 sampled/metadata_only 始终 canReplay=false，缺失/过期/损坏不得显示完整证据。`Run.localEvidenceRef/localEvidenceDigest` 与 nullable `ItemLineage.artifactId` 保留真实引用边界。Worker 错误使用稳定类别与有界 reason，不返回原始网络/库异常。

## 来源访问档案

`GET /access-profiles` 及 `GET /access-profiles/{id}` 仅允许人工 administrator、engineer 和 reviewer 读取元数据。创建用 POST，更新形状用 `PUT /access-profiles/{id}` 或在 `PUT /access-profiles` 请求体中指定 `id`，轮换与禁用分别用该资源的 `POST /rotate-secret` 和 `POST /disable`。写操作要求人工 administrator 在 15 分钟内确认密码，密码最长 256 字符。Agent Token 无档案接口权限。响应、审计和幂等记录不保存密钥材料。

创建或更新使用 `name`、`authType`、`allowedOrigins`、`allowedPathPrefixes`、`injectionSpec`，可选 `authProbe`、`modelExposure` 和只写 `secret`。形状更新创建新版本，需提供新密钥或另行轮换。轮换请求只含 `secret`。Bearer 与 API Key 使用字符串，Basic 使用 username 和 password 对象，会话使用 Cookie Header 字符串或 Playwright storageState 对象。每个会话档案只导入指定名称，storageState 只保留精确匹配域名的 Cookie，并保留其路径限制。

创建单个 Collector 或编辑候选规则时提交 `accessProfileRef` 的 `profileId` 和 `version`。服务端补全 `shapeDigest`，签名发布后由 Worker 对照版本验证。默认 `deny` 阻止探索和修复，返回 409 `MODEL_EXPOSURE_DENIED`。管理员显式选择 `redacted_samples` 才可使用脱敏样本。鉴权失效时 Operation 为 failed，Run 为 `auth_expired`。更新凭据前，运行、探索与修复返回 409 `AUTH_EXPIRED_REQUIRES_CREDENTIAL`。轮换不自动恢复调度。

## 全量概览

`GET /overview?timezone=<IANA>` 对已认证用户提供全量数据库聚合，不使用 Run/Item 列表上限。默认时区 UTC；未知时区返回 422 / INVALID_REQUEST，定位 `/timezone`。响应包含 generatedAt、timezone、today、week、monthEntities、collectors 和日/周/月 14/12/12 个趋势桶。自然日、周一和自然月转换为 UTC 半开区间；运行按持久化 created_at 归桶，成功率分母只包含终态，cancelled/timed_out/auth_expired 计失败，queued/running/finalizing 单列。每个请求在一个数据库一致读事务内生成快照。

本月实体先按实体列表的来源/实体键和观测排序取最新行，再按该行 UTC 入库时间确定月份，避免依赖历史 observedAt 的未声明展示时区。counts 由服务端聚合而不是下载全表后在客户端计算。需要关注入口是独立的来源/最近运行列表投影，不是全量异常数量。MSW 隔离模式不回退读取真实概览，明确返回不可用。

## Item 查询

`GET /items` 与 `GET /items/export` 共享 `view=observations|latest_entities|latest_accepted_entities|entities`、`collectorId`、`runId`、`decision`、精确 `entityKey`、精确 `sourceHost` 与最多 500 字的 `q`。`q` 按标题、正文、来源名称和 entity key 做字面子串搜索，`%`、`_` 不作为通配符。

默认 `observations` 返回原始观测。`latest_entities`（别名 `entities`）按 `collectorId + 历史 collectionId + entityKey` 分组，按 observedAt、入库时间和 id 降序取首行。`latest_accepted_entities` 先限定 accepted 再执行相同排名。两种实体视图均在排名后应用用户筛选。单条详情只返回属于指定视图的 ID。列表按 observedAt/entityKey/id 降序分页，实体列表含筛选后总数，非紧凑实体列表含全局 facets。不同请求不共享快照。导出复用筛选、排序和投影。

`fields` 支持重复传参及逗号分隔，只裁剪 `extractedData`。最多 100 个字段，每个字段名去除首尾空白后长 1–64 个字符，参数值合计上限 6500 个字符，超限或空字段返回 422。查询与导出指定不存在的 `collectorId` 均返回 404。Agent 默认 `compact=true`，可通过 `includeRaw` 和 `includeLineage` 单独取正文与谱系。列表返回规范化 `viewSemantics` 和按其他筛选条件统计的最新拒收实体数 `pendingQualityCount`。指定运行或来源时，已知观测覆盖模式的普通运行返回 `coverageComplete`。需求的 `/schema` 与 `/summary` 提供字段及基于冻结归属的观测数、最新接收实体数、待处理数和最近运行。

## 快照与存储目标

`GET /items/export` 的 `collectionId` 依据运行时归属筛选。`format=csv|jsonl|parquet|duckdb` 统一限制 100,000 行与 256 MiB，超限返回 400 / EXPORT_TOO_LARGE。二进制格式使用固定谱系列及 `extracted_json`，仅 `fields` 裁剪提取字段，原文与紧凑开关仅适用于文本导出。DuckDB 的 observations 表包含所选记录，latest_entities、latest_accepted_entities 分别保留这些记录中满足对应全局排名的行。清单包含 collectionId、exportedAt、latestRunId、rowCount 与 pendingQualityCount。无需求范围时 collectionId 可为空。latestRunId 取导出行对应的最新已终结 Run，无匹配时为空。pendingQualityCount 按列表口径统计最新拒收实体，保留 runId、sourceHost、q 等筛选，忽略 view 和 decision。每个 API 进程最多同时提供两份二进制导出，额度占满时返回 429 / EXPORT_BUSY，可稍后重试。

`/collectors/{collectorId}/sinks` 接受固定类型与公开 `url`，`secret` 只写，更新省略时保留。Webhook 允许工程师和管理员管理，存储目标的创建、更新、删除、测试与重投仅限管理员会话，包括幂等回放。仅提交 `{"enabled":false}` 可在目标不可达时停用存储目标。Agent 无权配置目标。配置格式及允许列表见[运维指南](../self-hosted-operations.md#存储交付与冷归档)。每次成功修改递增版本。存储投递的 itemEventId 为 `run:<runId>`，重投保留 deliveryId 和尝试记录，版本不匹配进入死信。

## 需求字段草稿与预览

`PATCH /collections/{collectionId}` 接受 `revision` 与 `fieldDraft: {fields: [...]}`，要求工程师或管理员、Idempotency-Key 及当前 revision；归档需求拒绝写入。每个字段包含 key、label、type、required、identity、fingerprint、description；最多 100 个，key 必须唯一、以英文字母开头、仅含字母数字下划线且不超过 64 字符，身份字段必须必填。空数组表示有意清空草稿，不回退为来源字段。草稿写入与幂等回执、AuditEvent 原子提交，不修改任何来源或已发布版本。

`GET /collections/{collectionId}` 返回 `fieldDraft`（存在时）与 `sourceContracts`，每个来源合同包含 sourceId、sourceName、state、ruleVersion、fields、完整 schema 与 quality。state 为 published、candidate、unavailable 或 empty。活动版本无法读取时返回 unavailable，不使用候选字段替代；没有活动版本时才可显示 candidate。字段投影包含输出 Schema 中的所有属性，不仅限于详情页样本字段。草稿是需求编辑状态，不是可执行 CollectionVersion。

## 字段版本、模板与建议

`POST /collections/{id}/publish-version` 要求 reviewer/administrator、Idempotency-Key、当前 revision 和可选 note，返回 201 与不可变版本；读取使用 `GET /collections/{id}/versions` 和 `/versions/{versionId}`。版本冻结 fields、normalizedItemSchema、identityFields、fingerprintFields、outputContractDigest、发布者和时间。版本号在需求内单调递增，发布、需求活动指针、revision、审计和幂等回执原子提交；数据库禁止更新或删除版本行。列表 activeVersion 返回版本摘要，需求详情可返回完整版本。

`GET /collection-templates` 返回版本化模板；`POST /collections/{id}/apply-template` 接受 revision 和 templateId，确认后替换草稿，不发布。`POST /collections/{id}/field-suggestions` 接受 revision，返回 202 与持久任务；`GET /collections/{id}/field-suggestions` 返回最近 20 项及模型调用审计。`POST /collections/{id}/field-suggestions/{suggestionId}/apply` 接受 revision、非空且无重复的 selectedKeys，按 key 合并到草稿。三类写入均要求 engineer/administrator、Idempotency-Key；过期建议、跨需求建议、已应用结果及归档需求不能修改草稿。任务状态为 queued/running/succeeded/failed，appliedAt 独立表示人工接受，不等于字段发布。

## 来源绑定与迁移

新来源绑定创建时需求的 activeVersionId；没有已发布字段版本时保留旧静态合同路径。`GET /collectors/{id}` 的 collectionFields 来源为待迁移目标或当前固定版本，不读取 fieldDraft。来源的 collectionVersion 是实际绑定，pendingCollectionVersion 只表示待审核目标。

`GET /collectors/{id}/collection-migration?targetVersionId=...` 返回固定目标、逐字段 changes、blockers、planDigest。`POST` 同一路径要求 reviewer/administrator、Idempotency-Key、targetVersionId、planDigest 和全部 confirmedChanges，创建待重编译状态；活动运行或操作阻断迁移。迁移期间禁止新运行、旧候选发布及只修复旧规则的快捷入口，已有绑定与活动规则保留。候选的固定版本引用、Schema、identity、fingerprint 和摘要须匹配待迁移目标，人工发布时才原子切换绑定并清空旧 checkpoint。`POST /collectors/{id}/collection-migration/cancel` 接受 targetVersionId，活动操作期间拒绝；来源定义未修改时恢复迁移前候选，否则要求重新生成，活动规则不变。

## Collection 管理

`GET /collections` 返回全部独立需求摘要及来源统计；`GET /collections/{id}` 返回需求及全部关联来源，不受来源列表 50 条默认上限影响。来源中的 collectionName 是当前需求名称的投影。

`POST /collections` 接受 name（1–200 字符）和 intent（1–10000 字符），无需来源，返回 201。`PATCH /collections/{id}` 接受 revision 与 name/intent，或 revision 与 status（active/archived）；元数据编辑和归档/恢复分开提交。归档需求禁止修改元数据和接入来源；恢复后可继续使用。元数据编辑不改写已有 Collector.intent、候选规则、RuleVersion、Run 或 Item。

`DELETE /collections/{id}` 接受 revision，成功返回 200 和 `{id, deleted: true}`。存在关联来源时返回 COLLECTION_HAS_SOURCES（409），存在已发布版本或字段建议历史时返回 COLLECTION_HAS_HISTORY（409），不执行级联删除。归档只控制需求的管理状态，不停止已有来源的运行与定时计划。

写操作要求 engineer/administrator 和 Idempotency-Key；幂等记录与需求写入在同一数据库事务提交。并发版本不匹配返回 COLLECTION_CONFLICT（409）；归档限制返回 COLLECTION_ARCHIVED（409）；不存在返回 COLLECTION_NOT_FOUND（404）。来源接入和需求删除/归档在相同 Collection 行锁下检查，禁止并发创建孤立来源。SQLite 使用写事务串行化，PostgreSQL 使用行锁与命令键事务锁。

迁移 003 创建 collections 表；启动按稳定 collectionId 回填缺失需求，保留同一需求不同来源的目标文本。既有需求元数据不被重复回填覆盖。空需求可通过现有 `/collectors/batch` 的 collectionId 添加来源，服务端使用当前需求名称、业务目标与 collectionVersion。

## 1. 元数据

| 字段 | 内容 |
| --- | --- |
| 合同 ID | `extrio.control-plane.v1` |
| 合同版本 | `v1.20.0` |
| 对应产品版本 | `v0.6` |
| 状态 | `Confirmed` |
| 机器合同 | [`openapi.yaml`](./openapi.yaml) |

## 2. 边界

Web 只访问 `/api/v1`。FastAPI 控制面是领域状态的唯一在线写入者；浏览器不直接访问 Worker、PostgreSQL、Redis 或对象存储内部地址。OpenAPI 是浏览器 API 的机器权威，GatherSpec、平台消息和 Artifact 继续由各自 JSON Schema 管理。

所有响应均返回 `X-Request-ID`。错误使用稳定的 `PlatformError`，至少包含 `code`、`message`、`requestId` 和 `retryable`；字段错误使用 JSON Pointer `pointer`，不得要求前端解析自然语言判断行为。

控制面默认启用身份认证。`/auth/state` 提供首次设置和当前会话状态；`/auth/setup` 只允许原子创建首个管理员，密码长度为 8 至 256 个字符；`/auth/login` 创建不透明服务端会话；`/auth/logout` 立即吊销当前会话。浏览器使用 `extrio_session` Cookie。标注 `agentBearer` 的操作接受 Scoped Agent Token。密码、密码哈希和会话 token 不进入响应合同。

### 分析与变更提案

`POST /analytics/query` 要求会话或 `analytics:query`。仅支持单条 SELECT 或 WITH SELECT。语法树校验仅允许下列三个视图、查询内定义的 CTE 和获准的分析函数，禁止系统目录、动态 SQL、分号与外部访问。单个 API 进程同时执行至多两条分析查询，超额返回可重试的 429。查询 `observations`、`latest_entities`、`latest_accepted_entities` 时默认隐藏拒收，最新实体先排名后过滤。通过 `json_extract_string(extracted_json, '$.title')` 提取字段。默认 100 行，上限 500 行，单行 64 KiB、总计 512 KiB，超限截断。执行预算 5 秒。管理员通过 `extrio analytics status` 和 `extrio analytics rebuild [--collection ID]` 检查或恢复目录。外部读者以只读模式打开 `$EXTRIO_INSTANCE_DIR/analytics/analytics.duckdb`，本地目录包含全部决策。定向重建跳过清单或分区受损的其他采集需求，标记其需要重建并记录告警。

`POST /proposals` 要求工程师或管理员角色，Agent 需 `proposals:create`。可选 Idempotency-Key 按主体去重。只有创建权限的 Agent 可查看自己的提案，`read:all` 可查看全部提案。来源以 managementRevision、需求以 revision、投递以 redeliveryCount 为 expectedRevision。payload 分别为发布的 reviewDecisions、调度的 enabled、目标变更的 intent 或删除和重放的空对象。服务端核对规范化 JSON 的 SHA-256 十六进制摘要并冻结目标快照摘要。payload 和 impactSummary 各自的紧凑 UTF-8 JSON 上限为 65536 字节。发布决定必须逐项匹配所有候选字段，取值为 approved、risk_accepted 或 excluded，并符合必填和风险约束。默认有效期 24 小时，读取提案时按到期时间展示和筛选过期状态。人工审核员可批准 publish_rule，管理员可批准所有动作。批准同步执行并返回 executed 与 receipt，重复审批或目标漂移返回 409。拒绝须填写 note。

### Agent 身份

`POST /agent-tokens`、`GET /agent-tokens` 与 `POST /agent-tokens/{id}/revoke` 仅限管理员会话。签发响应带 `Cache-Control: no-store`，凭据由 32 个随机字节生成，数据库仅存前缀和 SHA-256 摘要。可选幂等键重用时返回 409，回执只记录 ID。最后使用时间按分钟限写，写入失败仅记录告警。个人凭据依赖签发人的管理员权限和启用状态。服务凭据独立于签发人，受撤销、有效期及轮换宽限期约束。列表状态按 `revoked`、`expired`、`issuer_inactive`、`active` 的优先级判断。

签发和轮换默认有效期 30 天，上限 90 天。历史无期限凭据继续有效。`POST /agent-tokens/{id}/rotate` 保留角色、类型、作用域和需求范围，原凭据默认宽限 24 小时，允许 0 至 72 小时且不超过原到期时间。新凭据仅返回一次。签发、轮换、创建或修改用户、创建或修改外部存储目标要求会话在 15 分钟内通过密码验证。超时返回 403 `STEP_UP_REQUIRED`，通过 `POST /auth/reauthenticate` 提交当前密码后重试。复验与登录共用限流。

`allowedCollectionIds` 为空或 null 表示全实例。限定范围时禁止新建需求，列表、统计与导出只覆盖获授权的需求。历史记录按创建时的归属授权，无法证明归属的历史提案仅全实例身份可见。越界操作返回 403。探索和修复要求 `ai:explore`，批量导出要求 `data:export`，SQL 要求 `analytics:query`。

携带 Authorization 时以 Bearer 身份为准，无效凭据返回 401。接口需同时满足原有角色与 OpenAPI 的 `x-agent-scopes-any` 中至少一项。未列入白名单的操作返回 403。Agent 只能访问允许的 `/api/v1/` 路由及 `/healthz`、`/readyz`。具有取消权限的 Agent 请求取消不存在的操作时返回 404，取消非运行操作时返回 403。`GET /agent-identity` 校验当前 Agent 身份。Agent 写入携带审计主体，运行、操作和 AI 任务通过 `actorType`、`agentTokenId`、`initiatedBy` 标注归属。

## 3. 异步命令

Source 探索和 Run 是异步命令：

1. POST 请求校验权限、幂等键和领域前置条件后返回 `202 Accepted`。
2. 响应体是 `Operation`，`Location` 指向 `/api/v1/operations/{operationId}`。
3. 前端按 `pollAfterMs` 查询 Operation；服务端可通过 `Retry-After` 覆盖查询间隔。新建 Operation 同时返回 UTC `queuedAt`，供刷新后继续计算队列等待时间；历史迁移记录可以缺省该字段。探索 Operation 同时返回 `aiRunId`，使 Collector 进度可以直接进入同一 AI 任务详情。
4. Operation 状态只能按 `queued -> running -> terminal` 前进；终态为 `succeeded`、`failed`、`cancelled` 或 `timed_out`，不得回到非终态。
5. `progress` 和 `phase` 由服务端事实驱动。前端不得用定时器伪造阶段、数量或成功结果。
6. `resourceType/resourceId` 指向 Collector 或 Run。Operation 成功后前端重新读取该资源获得权威快照。
7. Collector 在探索期间通过 `activeOperationId` 暴露可恢复的 Operation；Run 通过 `operationId` 保留创建它的 Operation。页面刷新后必须继续读取原 Operation，不重新创建命令。

非终态 Operation 的 `error` 必须为空；所有终态的 `phase=completed` 且 `progress=100`。失败、取消和超时终态必须携带稳定 PlatformError，成功终态的 `error` 必须为空。

Run 仍是领域聚合，并固化 `collectionMode` 与 `operationId`；Operation 只表示创建/执行命令的可观察进度，不替代 Run、RunAttempt 或 RunFinalization。

规则生成与修复同时建立独立 `AiRun`。`POST /collectors/{collectorId}/explorations` 接受可选 `guidance`，`POST /collectors/{collectorId}/repairs` 接受兼容字段 `note`；两者最多 500 字，作为不可信操作指引固定到本次任务并提供给受约束模型编译器。指引不能改变网络边界、选择器方言、输出合同、确定性验证或人工发布门。`GET /ai-runs` 返回按创建时间倒序的任务投影，并可通过 `collectorId` 限定单个采集器；`GET /ai-runs/{aiRunId}` 追加全部 `AiAttempt` 与 `ModelInvocation`。AiRun 固定 Collector 名称、Source URL、任务类型、触发原因和发起人；`resultStatus` 表达候选是否生成，`reviewStatus` 独立表达 `not_ready`、`ready_review`、`published` 或 `superseded`。新的候选规则进入待审核时，更早的待审核任务标记为 `superseded`；发布事务把当前待审核 AiRun 关联至 `publishedRuleVersionId`。

每次 Worker 重试追加 AiAttempt；每次模型调用追加 purpose、provider、model、promptVersion、开始/结束时间、Token 用量、可空成本、响应摘要和归一化错误。新建 AiRun 和对应 Operation 追加同一份结构化 `activity` 阶段历史；阶段转换关闭上一条 running 记录并保存耗时和指标，失败时把实际失败阶段标记为 failed，终态 Operation 仍使用 `phase=completed`。AiRun 审计数据不得包含原始提示词、模型思维过程、Source HTML/JSON 样本、模型响应正文、API Key 或可用凭据。升级已有本地数据库时，历史 explore Operation 必须回填为 AiRun；无法恢复的阶段和模型用量保持缺省或零，不得推断伪造。

## 4. 幂等与并发

所有写请求必须携带 `Idempotency-Key`。同一 Tenant、actor、HTTP method、规范化资源目标和 key 的重试返回同一逻辑结果；相同 key 携带不同 payload 返回 `IDEMPOTENCY_KEY_REUSED`。当前版本禁止同一 Collector 存在重叠非终态 Run，并返回 `RUN_ALREADY_ACTIVE`；探索冲突返回 `OPERATION_ALREADY_ACTIVE`。

批量 Source 导入以一次逻辑命令处理。`POST /collectors/batch` 的 `sources` 每项包含必填 `entryUrl`，可选 `mode`、`name` 与 `scopeHint`；`mode` 省略时默认为 `exact`，当前拒绝其他模式。`exact` 入口必须是具体列表页或单页，站点根目录以 `EXACT_ENTRY_REQUIRED` 逐项拒绝。合法项独立提交，非法项进入逐项 `error`；业务部分失败或全部逐项拒绝仍返回 `200`，不使用 WebDAV `207 Multi-Status`。传输或命令级失败才返回非 2xx PlatformError。客户端对相同逻辑提交及响应丢失后的不确定重试复用同一 Idempotency-Key；修改提交内容或在确定结果后发起另一批导入时使用新 key。

Source URL 只接受 `http` 与 `https`。匿名公共 HTTP 生产默认关闭；仅当部署配置明确允许且 TenantAdmin 保持采集策略开启时可用。携带 AccessProfile 或凭据的 Source 必须使用 HTTPS。`HTTPS_REQUIRED` 同时表示凭据传输不安全或当前部署/租户不允许匿名 HTTP，`INVALID_URL` 表示协议或 URL 结构不受支持。

## 5. 分页与缓存

列表接口返回 `{items, page: {nextCursor}}`。cursor 是不透明值，客户端不得解析或拼接。`limit` 最大 200。领域命令成功后，前端按资源 ID 失效相关查询，不把列表缓存当成写入事实。

### 5.1 模型设置

模型输入与输出项允许可选 `limits` 对象，含四个必需整数：`contextTokens`（4096–2000000）、`maxInputTokens`（1–contextTokens）、`maxOutputTokens`（256–contextTokens）、`reasoningTokens`（0–contextTokens）。输出与推理预留及安全余量后必须仍有输入空间，未知字段、布尔或小数值拒绝。省略 limits 使用保守默认配置；GET 保留配置，PUT 为全量更新，客户端修改其他项目时必须保留 limits。

`AiRun.evidence` 是可选 `AdaptiveEvidenceSummary`：包含协议版本、阶段、预算与计数方式、限额来源、页面索引/读取统计、最近 48 个读取动作、最多 32 条结构化验证反馈和 validated 状态。历史记录无该对象仍合法。停止原因区分上下文、调用次数、token、输出及时间预算；节点、范围和快照摘要可见，网页正文、原始提示词及模型响应不返回。

`GET /settings/models` 返回供应商配置列表、模型配置列表、唯一默认模型 ID 和最近更新时间。供应商包含稳定 ID、唯一配置名称、供应商类型、HTTPS API 地址、启停状态和 `credentialConfigured`；模型包含稳定 ID、所属供应商 ID、真实模型 ID、启停状态和默认状态。`PUT /settings/models` 使用幂等键完整替换元数据，并允许供应商携带只写的可选 `apiKey`：非空值替换加密凭据，省略该字段保留原凭据。供应商允许零模型保存，模型必须引用存在的供应商，同一供应商下模型 ID 唯一，默认模型必须属于已启用供应商且自身已启用。

API Key 仅允许出现在 `PUT /settings/models` 请求的 `apiKey` 字段中。服务端使用独立主密钥加密保存，幂等记录只保存请求摘要；响应、日志和模型元数据均不得包含明文或密文。`credentialConfigured` 只表示服务端持有可解密凭据。`GET/PUT /settings/model` 作为单供应商环境变量引用兼容接口保留；新界面和后续客户端使用 `/settings/models`。该配置只属于探索和候选规则编译边界，Run API 与执行 Worker 不读取它。

Source 首次导航失败返回 `SOURCE_UNREACHABLE`。错误正文包含 Source 主机、归一化连接原因和检查动作，`retryable` 表示可在修正网址、网络或代理后重试；响应不得包含 Playwright 或浏览器内核的堆栈与源码路径。

## 6. GatherSpec 与候选规则

CandidateRule 包含适合审核的摘要和完整 `gatherSpec`。`gatherSpec` 必须通过 [`gather-spec.schema.json`](./gather-spec.schema.json)，前端只显示服务端返回的对象，不拼装或补全机器合同。

`PATCH /collectors/{collectorId}` 接受完整的可编辑定义 `name + intent + sourceUrl + managementRevision`，要求工程师或管理员及持久幂等键。名称变化只更新展示身份；意图或规范化 Source URL 变化原子关闭调度，把 Collector 置为 `draft`，清除候选、审核决定、`activeRuleVersion` 和 Checkpoint。已存 RuleVersion、Run 与 Item 保持不可变；后续运行必须重新探索、审核发布。旧 revision 返回 `COLLECTOR_CONFLICT`；实际排队或执行任务返回 `TASK_ALREADY_ACTIVE`，非终态 Run 返回 `RUN_ALREADY_ACTIVE`，待迁移版本返回 `MIGRATION_ALREADY_ACTIVE`。归档来源须先恢复。

### 来源生命周期与归属

Collector 的独立 `lifecycle=active|archived` 与探索/发布 `status` 分离；旧载荷缺省按 active 和 `managementRevision=0` 读取。`GET /collectors?lifecycle=active|archived|all` 默认只返回活动来源；需求详情仍关联已归档来源，但 publishedSourceCount 排除已归档来源。归档来源继续占用规范化 URL。

`GET /collectors/{collectorId}/lifecycle` 返回最新名称、URL、生命周期、通用 blockers、deleteBlockers、hasHistory、historyCounts、scheduleEnabled 和 planDigest。historyCounts 列出 operations、ai_runs、rules、runs、items、sinks、deliveries 的保留数量；hasHistory 表示存在来源历史，不作为删除阻断。`POST` 同一路径接受 `action=archive|restore|delete` 与 planDigest，仅工程师/管理员可执行，并要求 Idempotency-Key。事务内重新锁定来源、检查摘要、实际持久队列、AI 任务、Run 和迁移。归档关闭调度并禁止探索、修复、候选编辑、策略修改、发布和运行；恢复不启动任务、不恢复调度、不重发历史投递。投递管理与已有 payload 不受归档影响。

删除保留来源身份行和全部历史外键，写入 deleted_collectors 墓碑并关闭调度，不级联清理业务历史。deleteBlockers 只包含实际活动任务、运行和未完成迁移；数量与预览摘要一同复核。常规来源读取与所有执行入口对墓碑返回 COLLECTOR_NOT_FOUND；来源列表（包括 all）、需求关联和来源统计排除墓碑，规范化 URL 可以供新来源使用。新来源不继承历史身份，已删除来源不能恢复。归档来源继续占用 URL。

Run、AI Run、Operation、Item 的读取投影可包含只读 collectorDeleted=true，原始历史 payload 不写回该标记。历史查询、数据导出、来源 evidence-bundle、sinks 和 deliveries 读取支持已删除来源的原 ID。已有投递仍按原合同执行，不因删除重发或取消。删除回执与审计在同一事务持久化，旧写入者不能复活来源。

`GET /collectors/{collectorId}/reassignment?targetCollectionId=...` 返回原/目标需求、目标意图、固定版本与 revision、字段 changes、历史计数、无法核实的历史记录、blockers 和 planDigest。`POST` 接受 targetCollectionId、planDigest、confirmedChanges（全部差异字段 key），同样要求工程师/管理员、幂等键和事务内复核。目标必须是不同的活动需求。空来源直接绑定；有历史时逐项确认字段差异。命令保留来源名称和 URL，采用目标意图及固定合同，关闭调度、清除后续执行依据并要求重新探索、审核发布。

旧历史不随当前来源重新归属。Run、AI Run、Operation、Item 可返回只读 `collectionAttribution={collectionId,collectionName,collectionVersion}`，由独立不可变归属记录生成，不写回旧规则、运行或 Item 原始 payload。运行归属只从存量归属或不可变规则解析；无法可靠还原时不猜测，预览列出具体 type/id，并以 `HISTORY_OWNERSHIP_UNRESOLVED` 阻断调整。实体合并和采集增量比较隔离不同历史需求；旧 Webhook 配置及历史投递 payload 保留。MCP 来源摘要明确 lifecycle，历史查询携带同一归属语义，执行走同一核心保护。

Collector 列表与详情响应必须包含稳定 `collectionId`、`collectionName` 与 `collectionVersion`。`POST /collectors/batch` 为新需求中至少一个成功来源生成一个 Collection 身份，并把同一身份写入每个成功 Collector 和批量结果；逐项失败不改变已成功对象的归属。新需求批次全部拒绝时不创建空需求，批量结果的 `collectionId` 与 `collectionVersion` 明确为 `null`，`collectionName` 保留请求名称，逐项错误保持可读；客户端不得生成需求详情链接或宣称已创建来源。选择既有需求的批次即使全部拒绝，也返回真实既有需求身份与版本，不修改该需求定义。`name` 是 Source 级 Collector 展示名，`collectionName` 是共享业务需求名称，两者不得在客户端混用。可选 `scopeHint` 是 Source 特定的规则编译提示，不改变 CollectionVersion 的输出语义；模型发现、首次编译和修复均使用该提示，确定性 Run 不读取它。

`PATCH /collectors/{collectorId}/candidate-rule` 只编辑候选规则，不更新 RuleVersion。请求完整覆盖列表 Item selector、分页和当前输出字段 selector；`list_detail` 客户端通过可选的 `listFields` 完整覆盖全部列表阶段字段 selector，并保持其中 `detailUrl` 与兼容字段 `detailLinkSelector` 一致。服务端将编辑记录为编译 `overrideRefs`、重算候选 digest 和 GatherSpec `ruleDigest`、执行 Schema 校验，并使用最近一次成功探索的 sampled HTML 验证列表发现和必填字段。缺省 `listFields` 的 v1 客户端继续只更新 `detailUrl`；未知或不完整的列表字段集合被拒绝。验证失败返回 `CANDIDATE_VALIDATION_FAILED`，没有样本返回同一稳定错误；成功后 Collector 进入 `ready_review`，旧审核决定清空。发布仍通过独立命令创建新的不可变 RuleVersion。

MVP 支持：

- `single`：只执行必填 list stage，detail 不存在。
- `list_detail`：list stage 发现并规范化 detail URL，随后执行可选 detail stage。

accepted 结果必须具有 `revision >= 1`、非空 Observation 和空 `rejectionReason`。rejected 结果只是本次 Run 的拒绝候选，`revision`、`observationId` 必须为空且 `observationHistory` 为空；不得用 Revision 0 或伪 Observation 表示拒绝。

公告类 `list_detail` 的 `HarvestResult` 使用公告级语义：`listTitle` 来自列表阶段，`title`、`publishedAt` 与 `content` 来自详情文档，`sourceUrl` 是实际详情 URL，`observedAt` 是本次 Run 的采集时间。列表标题与详情标题必须同时保留以支持一致性审核；详情正文里的表格行不自动改变 Item 粒度。

CollectorDetail 返回当前不可变 CollectionPolicyVersion 与可空 Checkpoint。`POST /collectors/{collectorId}/collection-policy` 创建新版本并重置旧 policy 的 Checkpoint；首次窗口、回看天数、连续旧页数、最大列表页和最大 Item 均为显式字段。新 Run 的 `policyContextStatus=fixed`，并固定 `policyVersion`、`policyDigest`、`executionMode`、`windowStart` 和 `checkpointBefore`，完整成功后返回 `checkpointAfter`。引入该合同前的历史 Run 使用 `policyContextStatus=legacy_unavailable`，上述四个不可恢复字段返回 `null`，不得绑定当前策略伪造历史证据。

CollectorDetail 同时返回当前 CollectorSchedule。`PUT /collectors/{collectorId}/schedule` 原子创建并启用新的 Schedule revision，支持启停、五段 Cron、`Asia/Shanghai` 时区和固定 `overlapPolicy=forbid`。启用后服务端计算 `nextRunAt`；调度扫描使用稳定 occurrence key 去重，遇到未发布规则或活动 Run 时记录 skipped occurrence，不创建重叠 Run。

分页属于 list stage 内部策略，不是额外 Stage；批量入口是多个 Source，不是多阶段。

## 7. 规则完整性证据

发布事务必须持久化不可变 RuleVersion、追加式 RuleAttestation、活动规则指针和不可变 AuditEvent。Run 接受前重新计算 RFC 8785 canonical rule digest 并验证 Ed25519 证明、Tenant、RuleVersion、SigningKey 状态和 trust revision；Worker 在任何 Source 请求前使用固定上下文再次验证。

Run 必须返回 `ruleDigest`、`ruleAttestationId`、`signingKeyId`、`trustRevision` 和 `integrityStatus`，并在证据区展示。`RULE_ATTESTATION_INVALID` 表示完整性门阻断，不得回退到只检查 digest。

## 8. Mock 与真实 API

MSW 必须使用与 OpenAPI 相同的 `/api/v1` 路径、状态码和响应结构。开发环境可通过 `VITE_ENABLE_MOCKS=true` 启用；生产构建默认禁用。`VITE_API_BASE_URL` 可以指向真实 FastAPI，但不得改变 API 主版本语义。

## 9. 兼容与冻结

- `/api/v1` 只允许向后兼容扩展；删除字段、收紧已发布请求、改变状态语义或错误码需要新的 API 主版本。
- 未知 enum、未知必填字段和不支持的 GatherSpec/runtime 必须在 Source 请求前失败。
- OpenAPI、TypeScript 类型和 Python 模型在 CI 中生成或比较；手工页面类型不得覆盖机器合同。
