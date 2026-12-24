# Extrio 产品合同

本文定义产品需求、用户旅程、功能与非功能需求、成功指标和产品验收原则。权威产品原则、当前范围、核心不变量、体验策略和文档冲突处理以 [SSOT](SSOT.md) 为准；版本适用的交付矩阵以 [v1.0 范围矩阵](planning/v1.0-scope-matrix.md) 为准。

当前稳定版候选为 `v1.0.0`（未发布），状态为 `Needs_Review`。已发布版本为 [v1.0.0-rc.3 预发布版](releases/v1.0-rc.3.md)，精确源提交 `4f3929202d65601ced4ace3656eb726c64287459`；该提交的独立检查与实际发布制品验证范围见 RC3 发行记录，不代作后续 main HEAD 或稳定版验证。稳定版的候选验证、安全评估及最终签收门槛见[稳定版交接](releases/v1.0.0.md)。单来源模型样本不证明全站兼容性，72 小时观测沿用已批准豁免，不计为通过。RC 风险接受不等于稳定版风险接受，`Confirmed` 合同状态不表示产品已签收。

RC3 目标 schema 014，包含恢复调度拒绝、创建来源幂等重试及有界目录核验与三个模板包。目录静态样本不等于生产规则、完整历史或真实增量支持；发布摘要 SQLite/PG16 隔离安装通过，平台为 `linux/arm64`，与原生双架构专项的适用范围分开记录。既有实例未升级，不部署生产或启用来源调度。采购网首次覆盖未完成、发行记录中复旦及广东共 106 条质量待处理不计为有效正文。六来源受限验证不表示 1480 个目录来源全部适配，也不替代稳定版签收。

## 文档元数据

| 字段 | 内容 |
| --- | --- |
| 文档版本 | `v0.47.0` |
| 对应产品版本 | `v1.0.0`（未发布） |
| 状态 | `Confirmed` |
| 权威来源 | [`SSOT.md`](./SSOT.md) |
| 最后更新 | `2026-10-22` |
| 审批责任 | 产品负责人 |

采购标讯模板 `tender_notices_v1` 要求 `content` 为多行纯文本。去除 U+0000 后，每条正文最多 200,000 个字符，超限时保留截断标记。变更检测比较落盘值，超过 300 字符的字段变化使用预览、长度和哈希展示。标题、发布时间和详情链接必填，采购人及预算金额可空。列表详情模式从详情容器或受支持的官方原文信封提取正文，保留段落及 PDF 文字层页序。空正文、仅标题及无法验证的原文拒收。分析视图通过 `json_extract_string(extracted_json, '$.content')` 读取合同正文。

## 桌面主题与列表详情

用户可在侧栏选择亮色、暗色或跟随系统。浏览器记住该偏好。用户可在数据列表阅读正文，在提案列表核对影响并按角色审批，关闭抽屉后保留筛选和页码。

## 目标用户与职责

| ID | 角色 | 核心目标 | 主要权限 |
| --- | --- | --- | --- |
| `ACT-001` | TenantAdmin | 管理租户、成员、安全策略和连接 | 成员、角色、AccessProfile、Sink、保留策略 |
| `ACT-002` | CollectionEditor | 定义数据需求并接入 Source | Template、Collection、Source、Collector 草稿和样本测试 |
| `ACT-003` | RuleReviewer | 对数据合同、样本和风险负责 | 批准、发布、拒绝和回滚 RuleVersion |
| `ACT-004` | Operator | 保持采集稳定并处理异常 | Schedule、Run、暂停、恢复、验证回放和告警处置 |
| `ACT-005` | DataConsumer | 使用规范化数据 | 查看数据合同、Delivery 状态和允许访问的输出 |
| `ACT-006` | Auditor | 核验规则、数据和操作历史 | 只读访问版本、Artifact 和 AuditEvent |

同一用户可以拥有多个角色。受保护 Collection 可以启用四眼审批，要求 RuleReviewer 与规则提交者不是同一用户。

## 分析与审批协作

用户可按需求查询观测、最新实体与最新接收实体，核对数据时间、规则证明和待处理数量。管理员可单独或全量重建分析数据。Agent 提案附依据、影响、目标版本、内容摘要和审批链接。审核员或管理员可驳回提案或签发规则，其他提案仅管理员可批准。审批时目标变动需重新提案。已执行操作保留回执和双方身份。

## Agent 与数据消费

`GET /api/v1/items/{itemId}` 的谱系包含同需求、同来源、同实体最近 50 次接收和拒收观测。`POST /api/v1/items/{itemId}/retry` 对指定拒收记录返回 202 和可轮询的 Operation。MCP 工具 `reprocess_rejected` 接收 `collector_id` 或 `item_id`，两者只能指定一个。令牌需要管理员或工程师角色、`runs:trigger` 和对应需求的访问范围。

管理员为各客户端分配角色、作用域和可选的采集需求范围。探索与修复、导出、SQL 分别授权。签发及轮换时明文仅展示一次，有效期默认 30 天，最长 90 天。轮换默认宽限 24 小时。个人凭据依赖签发管理员的状态，服务凭据独立于签发人。签发、轮换、用户与外部存储配置写入要求近 15 分钟内确认密码。Agent 不能签发凭据。用户可用 `extrio` CLI，Agent 可用 CLI 或 MCP，均通过 HTTP 访问控制面。提交探索提案仍需人工审核发布。

数据消费者可选择历史观测、每个实体的末次观测或最近接收的观测，按字段投影并按需读取原文与谱系。最新观测被拒收的实体进入待处理统计，同时保留其最近的有效记录供分析。

## 核心用户场景

### `US-001` 从意图创建数据合同

CollectionEditor 用自然语言或模板描述需要的实体、字段、身份、质量和输出。平台生成 CollectionVersion 草稿；用户可编辑和校验，在冻结后获得不可变数据合同。

### `US-002` 批量接入 Source

CollectionEditor 创建或导入 Source，声明入口、允许访问域名、访问方式和 AccessProfileVersion，然后将 Source 绑定到冻结的 CollectionVersion 形成 Collector。

### `US-003` 编译并发布规则

平台结合 Source、CollectionVersion 和 CollectorOverride 生成 RuleVersionDraft。每个 Collector 通过稳定 `collectionId` 与 `collectionName` 归属一个业务采集需求；工作区同时显示只读需求归属、可编辑来源采集说明、Source 入口、活动 RuleVersion 与候选规则摘要。CollectionEditor 可以修改 Collector 名称；修改来源采集说明或 Source 入口会关闭调度，清除候选、活动规则与 Checkpoint，后续运行需重新探索、审核发布。探索通过 Playwright 固定网页证据，当前默认模型先理解入口拓扑并编译列表发现计划，再结合详情样本编译 `RulePlan`；平台只接受受约束的 CSS/JSONPath、字段、分页、身份和指纹声明，并把通过 Schema、安全与样本验证的结果转换为 GatherSpec。规则编辑表单按执行顺序呈现列表 Item selector、网页业务字段 selector、分页、`detailUrl` 交接和详情字段 selector，不展示系统管理字段，也不重复展示不可编辑的请求配置、字段语义与输出合同；CollectionEditor 可以直接编辑两个阶段的 selector 与分页参数；系统把编辑记录为受控 Override，使用最近探索样本重新验证并生成新的候选 digest。字段语义服从 CollectionVersion。RuleReviewer 查看字段预览、失败样本、网络边界和编译谱系后发布规则；任何编辑都不能改写已发布 RuleVersion。

已核验静态发布模板使用受限 HTTP 原始响应，其余需要渲染的样本使用受限浏览器。官网 JS 分页的公开 GET 接口须有脚本与响应证据。列表与详情可在签名规则中显式使用不同传输方式，仍共享访问主机、robots、GET 和预算限制。字段审核证据来自绑定阶段、精确匹配的列表行和已通过的对应详情样本；JSON 证据明确标为 JSON。已发布输出字段保留只读证据抽屉，不暴露审核编辑控件。PDF 空壳、官方原文指引和登录附件不作为已取得完整正文的证明。

三类已注册采购栏目以签名能力 `official_notice_v1` 解析发布者 HTML、精确官方原文、内嵌 PDF 文本层和 EPS 公开公告模板。模型基于保留证据编译列表及派生 JSON 的字段规则，不决定外发主机或运行网络请求。原始响应、PDF、解析类型、文档 URL、校验值及拒收原因进入本地证据与数据谱系。EPS 源站请求仅为匿名 GET，模板中的公开读取回调离线消费对应 GET 响应；登录探测中止、隐藏数据与登录附件不采。正文缺失、扫描件及身份/阶段/日期冲突产生真实拒收；混合样本需同时审核有效正文与拒收边界，不把解析错误交给模型反复改 selector。

### `US-004` 持续运行和交付

Operator 为 Collector 配置 Schedule。每次 Run 固定 RuleVersion 与输入版本，记录 HarvestObservation，在输出合同或内容变化时产生 HarvestItemRevision，并通过配置的 Webhook 或存储 Sink 进行幂等交付。

### `US-005` 发现并修复 Source 漂移

平台从空结果、结构提取失败、必填字段完整度和响应状态识别漂移。Operator 暂停受影响 Collector，基于新样本重新编译并经审核发布新 RuleVersion。

### `US-006` 回放与审计

Operator 使用历史 Artifact 进行无副作用验证回放；具有额外权限时可以重新处理或重新交付。Auditor 能从 Delivery 追溯至 Item、Run、RuleVersion、CollectionVersion、Source 和操作人。

## 核心用户旅程

1. TenantAdmin 建立成员、角色、AccessProfile 和 Sink。
2. CollectionEditor 选择 TemplateVersion 或创建 Custom CollectionVersion。
3. CollectionEditor 定义字段、身份、质量规则和输出，校验后冻结版本。
4. CollectionEditor 创建或导入 Source，并建立 Collector。
5. 编译服务生成规则草稿和样本证据；CollectionEditor 可以重新生成候选，或在样本验证约束下直接编辑候选规则。
6. RuleReviewer 批准并发布 RuleVersion；Collector 活动版本指针原子切换。
7. Operator 启用 Schedule；平台执行、规范化、持久化和交付。
8. 平台监控运行与数据质量，异常时告警并保存证据。
9. Operator 通过验证回放定位问题，发布新版本或回滚到历史版本。

任何步骤失败时，用户必须看到失败对象、原因分类、可操作的下一步和对应证据；系统不得用成功状态掩盖部分失败。

### 第一版前端闭环

第一版 Web 原型以单 Tenant、标讯 Collection 与多个 Source 的演示数据跑通：`选择已有需求或定义新需求 -> 批量添加精确列表入口 -> 每个入口建立 Collector -> 按需求查看或跨需求运营 -> 识别 single 或 list_detail 模式 -> 生成候选 GatherSpec -> 审核 -> RuleVersion 与 RuleAttestation 发布 -> 立即运行 -> Item 与谱系查看`。Collector 的运行入口是一个具体列表页或单页，不是站点根目录；同域名下业务范围不同的列表分别建立 Collector，分页由 GatherSpec 的 list stage 处理。复用已有需求时使用其稳定 Collection 身份、采集意图和数据合同；同批 Collector 独立拥有规则、状态、Run、Checkpoint 与证据。`single` 直接从入口提取字段；`list_detail` 在同一 Collector、RuleVersion 和 Run 内先遍历分页，从每个列表项提取列表标题与 detail URL，再抓取详情并提取详情标题、发布时间和正文，Run 记录采集时间。公告类 Source 的一个 Item 对应列表中的一条公告，不对应详情正文里的内部表格行。批量导入必须提供逐项结果和部分失败；发布必须持久化不可变规则、签名证明和 AuditEvent，Run 必须展示固定证明；原型必须具有可操作的状态转换、服务端 Operation 进度、质量门、稳定错误和证据，不得以互不相连的静态页面或客户端伪造阶段替代闭环。

原型是面向 `1024px` 及以上视口的桌面端控制台，使用 `1440x900` 作为主要设计与视觉验收视口、`1024x800` 作为最小支持验收视口；移动端和低于 1024px 的窄屏适配不在当前范围。一级导航包含概览、采集需求、采集来源、运行、数据和提案；设置固定在侧栏底部并与核心业务导航分区。概览展示活跃来源、已验证记录、待审提案与 DuckDB 快照，左侧为采集吞吐趋势和来源实时健康表，右侧为今日调度时间线。概览通过 `GET /api/v1/overview/summary` 读取全量聚合，按上海时间显示快照、趋势和调度。24 小时和 7 天分别按运行创建时间划分为 24 个滚动小时桶和 7 个滚动日桶。面积线展示接收条数，部分成功与失败分开统计。已验证记录统计质量判定为 accepted 的观测，仅在所有贡献运行均已验证规则时显示 Ed25519 规则验签标识。DuckDB 行数来自快照清单，槽位来自有权限读取的 Worker 诊断。来源健康表展示最近活跃的最多 10 个来源，健康率为最近最多 14 次已结束运行中的非失败占比。限额截断用琥珀色提示。时间线展示今日调度执行和各来源下一次计划或暂停状态，故障摘要按来源去重，覆盖运行失败、鉴权失效、熔断、逾期和非测试交付失败。读取失败显示错误及刷新入口。Collector、Run 与 Item 使用固定列运营列表。Collector 列表以可换行顶部工具栏作为第一操作面，集中提供状态筛选、支持输入搜索需求名称或合同版本的需求筛选器和右侧新建操作，不显示需求标签、布局切换、页面标题或概览指标卡，也不引入文件夹树。列表逐行固定展示 Source 身份、所属需求、状态、活动规则、最近运行和下一动作；状态和需求筛选写入 URL，需求说明和采集策略进入详情。Run 列表以顶部工具栏作为第一操作面，集中提供状态筛选、按 Collector 名称或 Run ID 搜索、开始时间排序提示和刷新操作，不重复显示页面标题或概览指标卡；每行固定展示 Run 身份、终态、接收与拒绝数量、执行范围与停止原因、开始时间与耗时，状态和搜索条件写入 URL。Item 列表同样以顶部工具栏作为第一操作面，左侧提供 Source、Collector 与质量决定筛选，右侧提供标题、正文、Collector 或 entity key 搜索，不重复显示页面标题或概览指标卡；每行固定展示实体身份、质量决定、变化与 Revision、发布时间、最近采集和 entity key，Collector 展示名与 Source host 相同时只显示一次，筛选与搜索写入 URL。Collector 详情按“采集配置、运行与结果、规则与证据”三个任务视图组织；概览集中展示当前状态、Source、活动规则、运行范围、最近运行和有限的最近结果，规则视图只在候选或活动规则存在时显示，采集配置承载 URL 优先的 Source 定义、定时运行与增量策略。`ready_review` 默认进入规则审核，其余状态默认进入采集配置；字段审核与样本数据归入同一审核工作区，已发布规则的业务可读发布信息直接显示在规则页，完整 GatherSpec 只在规则与证据分区内的规则编辑场景按需查阅。批量导入顺序只用于导入结果定位，不进入 Collector 名称或主标题；同域 Source 通过路径摘要区分。Item 列表以稳定实体而非重复 Run observation 为扫描单位。品牌标识从任意页面返回主页，侧栏只保留品牌、一级导航和底部设置入口，不常驻显示 API 或 Mock 环境提示；顶部栏左侧在一级列表和首页显示当前一级页面，新建与详情等二级工作流统一显示图标返回按钮和“一级页面 / 当前页面”层级导航，正文不重复页面级标题或返回链接。独立 Schedule 管理页、完整 Source 治理、完整 RBAC 管理、Kafka Sink 配置、漂移治理和生产级 Artifact Explorer 保留为后续实现范围。界面使用 SSOT 领域术语、`extrio.control-plane.v1` 与 `extrio.gather.v1` 机器合同，避免形成需要后端迁移的临时对象模型。

Collector 新建与详情的返回操作位于顶部栏层级导航左侧，使用带可访问名称与提示的箭头图标按钮；一级“采集来源”可点击返回保留需求筛选的列表上下文，正文不重复显示页面级标题或返回文字链接。字段和 Item 证据默认隐藏，用户点击阻断项、字段证据或样本后以右侧 Sheet 展示；Sheet 必须支持独立滚动、键盘关闭、焦点返回和明确的对象标题。已发布规则的状态、采集流程、输出字段、验证结果与审核结论直接显示在规则页，不设置额外规则详情 Dialog。规则与证据分区内的规则编辑 Dialog 提供“规则编辑”和“JSON”两个 Tab，完整 GatherSpec 只在“JSON”中按需只读查阅；内部版本 ID 与 digest 不作为独立信息项展示。原始 JSON 不允许直接编辑，规则修改必须通过结构化表单进入受控 Override、候选验证和审核流程。

“运行”一级页面使用同一工作区切换“采集运行”和“AI 任务”，不增加新的侧栏入口。采集运行记录确定性 GatherSpec 的生产执行；AI 任务记录规则生成与修复的独立生命周期。每个 AiRun 固定 Collector、Source URL、触发原因、发起人和可选的一次性操作指引，重试追加 AiAttempt，模型调用追加只含 provider、model、purpose、promptVersion、Token、耗时、响应摘要和归一化错误的 ModelInvocation；不得保存原始提示词、模型思维过程、Source 样本或模型响应正文。AiRun 追加结构化阶段记录，覆盖排队、Source 获取、AI 结构分析、详情发现、样本获取、AI 规则编译、确定性验证和结果整理；活动任务详情自动轮询并显示当前阶段、已完成阶段、时间、耗时和非敏感指标。执行成功只表示候选规则生成完成，`ready_review`、`published` 与 `superseded` 独立表达审核结果。Collector 概览只提供最近 AI 任务的摘要入口，完整阶段、尝试和模型证据进入 AI 任务详情。产品不提供通用 Chat；用户通过绑定当前 AiRun 的一次性指引表达关注字段、页面结构或修复线索，每次重新提交都创建新的可审计 AiRun。

Run 详情的返回操作同样位于顶部栏；主标题使用包含协议与域名的 Source 根 URL 并并列终态，完整入口路径、开始时间、耗时和执行模式作为次级上下文，使同域名下的不同入口保持可辨识。页面不显示无信息眉题，也不让 Run ID 占据业务主信息。页面以“结果、执行过程、范围与增量、质量与证据”四个顶部任务视图组织信息，并与 Collector 详情统一使用左对齐紧凑、仅以文字和底部指示线表达选中的导航样式，不在内容中部放置局部 Tabs。结果视图以单行摘要同时展示运行结论、接收与拒绝、数据变化和耗时。执行证据先显示规则证明、固定采集范围、结果集冻结与 Artifact 保留方式的可读结论，ID、digest、attestation 和 SigningKey 仅在默认折叠的技术信息中按需查阅，不常驻右侧栏。

Item 详情的返回操作位于顶部栏，以公告标题和质量终态作为主信息，以 Source 身份、发布时间和 Revision 作为次级上下文。页面统一使用“数据内容、版本与观察、质量决定、来源与谱系”四个顶部任务视图：内容视图优先呈现规范化字段和正文；版本视图组合逐字段差异与历次观察；质量视图解释交付终态、标题一致性、来源边界和拒绝原因；谱系视图提供 Collector、详情来源和最近 Run 的可操作入口。Entity key、SourceRevision、CollectionVersion、RuleVersion、Observation 和 Artifact ID 只在默认收起的技术信息中按需查阅，页面不常驻右侧证据栏。

一级导航包含概览、采集需求、采集来源、运行、数据和提案。顶栏显示 API 环境、语言、当前账号与角色，登录用户可退出。提案导航仅在有待审批项时显示数量，提案列表按状态筛选并标识规则发布、配置变更和交付操作。概览的“新建采集”入口打开需求归属与来源配置引导。来源列表显示交付目标启用数或失败数，概览故障摘要计入未解决的交付失败，排除测试投递。

设置通过 `?tab=diagnostics|access|models|tokens` 定位运行诊断、访问配置、模型和令牌，`system` 指向运行诊断。运行诊断包含实例状态及管理员专属的采集策略与用户管理。启用认证时，管理员、工程师和审核员可查看访问配置，管理员经二次验证可新建、编辑、轮换凭据或停用，管理员和工程师可在来源配置中为候选规则绑定可用版本。令牌仅供启用认证的管理员管理。

`/settings?tab=models` 在同一工作面按供应商分组展示模型：顶部左侧提供唯一默认模型，右侧提供添加供应商，不展示无异常含义的数量统计；每个供应商组展示 HTTPS API 地址、启停状态、密钥状态和模型数量，模型在所属供应商内添加、编辑、启停、删除或设为默认。用户在供应商对话框直接配置 API Key，编辑时留空保留原密钥。浏览器不持久化密钥，控制面读取响应只返回是否已配置。

探索开始后先验证 Source 的实际可达性。域名解析、拒绝连接、连接关闭、超时或 robots.txt 阻断统一显示简短原因和检查网络、代理、网址的下一步，不向用户暴露 Playwright 或浏览器内核堆栈。

## 功能需求

| ID | 需求 |
| --- | --- |
| `FR-001` | 平台必须支持 TemplateVersion 与 Custom 两种方式创建 CollectionVersion，并在冻结前进行 JSON Schema 和业务语义校验。 |
| `FR-002` | 已冻结 CollectionVersion 必须不可变；字段、身份、质量或输出变化必须创建新版本。 |
| `FR-003` | 平台必须支持单个创建和批量导入精确 Source 入口；一个入口建立一个 Collector，同域名的不同业务列表允许分别建立 Collector，站点根目录不得作为 `exact` 入口，分页 URL 不得拆成多个入口。从“全部需求”进入新建页时默认创建新需求，从具体需求筛选上下文进入时默认复用该需求的 `collectionId`、采集意图和 CollectionVersion，用户仍可切换两种需求模式。CSV 使用 UTF-8，最大 2 MiB、1000 行，必需 `entryUrl` 列并兼容 `sourceUrl`、`url`、`网址`、`入口网址`；`mode` 可省略并默认为 `exact`，当前拒绝其他模式；`name` 与 `scopeHint` 可选。重新选择文件必须替换当前文件条目并保留手动条目；同一 URL 同时来自文件和手动输入时，文件内 `name`、`scopeHint` 等结构化元数据优先。文件级错误不得清空最近一次成功解析的预览。保存前逐项校验 HTTP(S) URL、入口粒度、允许域名、重复项和租户归属，只提交有效项；同批成功 Collector 必须共享稳定 `collectionId`、`collectionName` 与 CollectionVersion。匿名公共 HTTP 生产默认关闭；仅在部署配置明确允许时由 TenantAdmin 在界面采集策略中启用。 |
| `FR-004` | Collector 必须明确引用一个 SourceRevision、一个 CollectionVersion、至多一个 AccessProfileVersion 和一组受控 CollectorOverride。 |
| `FR-005` | 接入编译必须通过默认模型生成受约束 RulePlan，并输出 GatherSpec、编译输入摘要、编译器版本、Agent 元数据、RulePlan Artifact、样本 Artifact 和校验报告；配置了默认模型但模型不可用，或 RulePlan 未通过 Schema、语义、安全和样本验证时，不得生成可审核候选。 |
| `FR-005.1` | 规则生成与修复必须提供可实时轮询、刷新可恢复的结构化阶段记录；阶段记录只保存阶段、状态、时间、耗时、指标与归一化错误。生成入口允许最多 500 字的一次性操作指引，指引作为不可信模型输入并固定在 AiRun 上，不得绕过受约束 selector 方言、网络边界、输出合同、确定性验证或人工发布门。 |
| `FR-006` | 发布前必须通过 Schema、语义、安全边界和样本质量门；只有 RuleReviewer 可以发布或回滚，活动规则必须具有有效 RuleAttestation。 |
| `FR-007` | 平台必须支持 `single` 与 `list_detail` 两种采集模式、HTTP/受限浏览器传输以及 `none`、`page`、`next_link` 分页策略；浏览器规则必须固定 waitUntil 与 postLoadDelayMs，使异步填充的列表在接入验证和生产执行中使用同一 DOM snapshot 时点；同域 iframe 外壳必须解析为可执行的同域列表入口并冻结进 GatherSpec；`list_detail` 必须保留产生详情 URL 的列表记录上下文，不得把详情页内部重复结构擅自改成 Item 粒度。 |
| `FR-008` | 平台必须支持 Schedule 的创建、启用、暂停和归档；当前版本必须禁止同一 Collector 产生重叠 Run。 |
| `FR-009` | Run 必须支持取消、超时、部分成功、重试和固定版本执行；运行历史必须可查询。`list_detail` Run 必须核对详情 URL 发现数与实际抓取数；存在缺口时记录 `detail_fetch_incomplete`，以部分成功或失败终结，不推进 Checkpoint，并向用户显示缺失数量和恢复动作。详情响应疑似与列表记录错配时必须以受限单 URL 重取复核，不得接收错页内容。 |
| `FR-010` | 平台必须按稳定实体键创建 HarvestItem；每次有效观察创建 HarvestObservation；输出合同摘要或 payload 指纹变化时追加 HarvestItemRevision。`list_detail` Item 的 canonical title 来自详情文档，列表标题单独保留；两者归一后不一致的候选必须拒绝，且不得生成 Revision、Observation 或 Delivery。 |
| `FR-011` | 平台必须支持 Webhook、PostgreSQL、Parquet 目录、DuckDB 快照与 S3 兼容目标，并为每个 Item 事件或存储 Run 和 SinkVersion 建立可重试、可审计的 Delivery；同目标人工重新交付不得创建重复逻辑 Delivery。存储目标管理、测试与重投仅限管理员会话。 |
| `FR-012` | 平台必须通过 `metadata_only`、`sampled`、`replayable` 三种 ArtifactManifest 证据等级提供运行证据；只有完整 `replayable` 证据可用于等价验证回放，生产重新交付必须单独授权。 |
| `FR-013` | 平台必须检测 Source 漂移、连续失败、队列滞后、交付失败和异常数据量，并关联到可操作对象。Operation 持久化入队时间；排队超过交互阈值时界面必须说明 Worker 与 API 数据库一致性检查及自动恢复行为。 |
| `FR-014` | 平台必须提供本地多用户与角色（administrator、engineer、reviewer、viewer；RBAC）、不可变 AuditEvent、凭据引用和敏感信息脱敏。 |
| `FR-015` | 平台必须支持 RuleVersion 回滚；回滚不得改变已经创建或运行中的 Run。 |
| `FR-016` | Operator 必须能够独立于 GatherSpec 配置版本化 CollectionPolicy：首次运行默认采集最近 30 天，后续运行从最近一次成功 Checkpoint 减去 3 天回看窗口开始；Run 必须固定 policy version、窗口边界和 Checkpoint 前值。 |
| `FR-017` | 日期降序列表必须在连续两页均早于窗口边界时提前停止；只有完整成功 Run 可以原子推进 Checkpoint，失败、取消、超时和预算截断不得推进。 |
| `FR-018` | Collector 详情必须展示并允许编辑采集名称、意图和 Source 入口，同时展示活动规则与候选规则摘要。名称编辑不得影响执行；意图或入口变化必须清除当前候选并阻断新 Run，直到新候选经审核发布。候选规则编辑必须以实际执行顺序集中呈现可修改的列表 Item selector、可编辑网页业务字段 selector、分页参数、`detailUrl` 交接和输出字段 selector；系统管理字段不得进入编辑表单；请求配置、字段类型、错误策略、转换、安全边界与 Item 边界不得在表单重复展示，只在只读 JSON 中查阅；规则页直接以人可理解的发布信息说明规则状态、采集模式、字段与验证结果，完整 GatherSpec 只在规则与证据分区内的“编辑规则”Dialog 内以“JSON”Tab 按需只读展示，内部版本 ID 与 digest 不作为独立信息项展示；原始 JSON 不得直接编辑。两个阶段的 selector 与分页参数编辑必须形成受控 Override、新 digest 与新的审核决定集，使用最近探索样本通过 Schema、发现和必填字段质量验证；字段语义只能通过新 CollectionVersion 变化，已发布 RuleVersion 不得原地更新。 |
| `FR-019` | TenantAdmin 必须能够分别管理多个规则编译模型供应商和多个模型，并快速切换唯一默认模型。供应商保存 HTTPS API 地址；用户可在写请求中直接提交 API Key，控制面必须立即使用独立主密钥加密且不得持久化或返回明文，模型只属于一个供应商；生产 Run 不得读取该配置或调用模型。 |
| `FR-020` | 每次异步规则生成或修复必须持久化 AiRun、AiAttempt 与 ModelInvocation 历史，并可按列表和详情查询。执行终态与人工审核终态必须分离；发布时把对应最新候选标记为 `published`，旧候选标记为 `superseded`。审计记录不得保存原始提示词、Source 样本或模型响应正文。 |

## 非功能需求

| ID | 需求 |
| --- | --- |
| `NFR-001` | 运行期不得调用 LLM、生成代码或加载用户提供的可执行代码。外部站点适配器仅由部署方预装并通过启动配置白名单启用。 |
| `NFR-002` | 所有输出必须可追溯至 Tenant、CollectionVersion、SourceRevision、AccessProfileVersion（如适用）、Collector、RuleVersion、RuleAttestation、Run、HarvestObservation 和 ArtifactManifest。 |
| `NFR-003` | 平台必须按 at-least-once 处理与交付，并通过稳定幂等键使重复尝试可识别。 |
| `NFR-004` | 控制面月度可用性目标为 `99.9%`，计划维护窗口不超过每月 4 小时并提前通知。 |
| `NFR-005` | Schedule 到 Run 入队的延迟目标为 `p95 <= 5 分钟`、`p99 <= 15 分钟`；该目标在公开 benchmark 前不构成已验证 SLO，1.0 适用负载以范围矩阵为准。 |
| `NFR-006` | 平台自身导致的已确认 HarvestItem 丢失率必须低于 `0.01%`；每一次未交付必须具有明确状态和证据。 |
| `NFR-007` | 元数据 `RPO <= 15 分钟`、`RTO <= 4 小时`；Artifact `RPO <= 24 小时`、`RTO <= 8 小时`。 |
| `NFR-008` | Source 凭据、租户数据和网络访问必须满足 [`security-compliance.md`](./security-compliance.md)。 |
| `NFR-009` | GatherSpec 同一主版本内必须保持向后兼容；不兼容变化必须使用新的 Schema 主版本。 |
| `NFR-010` | 指标不得使用 Run ID、Item ID 或 URL 等无界高基数字段作为常驻标签。 |
| `NFR-011` | 浏览器 API 必须符合 `extrio.control-plane.v1`：所有用户可见失败具有稳定错误码、可理解说明、关联对象和 request ID；所有写请求具有幂等键，异步探索与 Run 通过可恢复 Operation 暴露进度和终态。 |
| `NFR-012` | 关键操作界面必须支持键盘操作、清晰焦点、非颜色唯一状态表达和 WCAG 2.2 AA 对比度。 |
| `NFR-013` | 公开 Alpha 必须通过本地多用户账户与角色（administrator/engineer/reviewer/viewer，首次设置创建 administrator）、Argon2 密码哈希和服务端可撤销会话保护控制面；外部 OIDC/SSO、MFA step-up 与独立服务身份仍为后续范围。 |

## 未验证设计目标

以下数值是架构设计目标，不是当前版本已经验证的容量、SLO 或对用户的服务承诺。只有公开 benchmark 和对应部署证据覆盖后，数值才能升级为发布保证：

| 维度 | 目标 |
| --- | --- |
| 活跃 Tenant | 100 |
| 活跃 Collector | 10,000 |
| 每日规范化 Item | 1,000,000 |
| 同时运行的 Run | 200 |
| HTTP 全局并发请求 | 500 |
| 浏览器上下文并发 | 25 |
| 单 Run 最大 Item | 100,000 |
| 单 Run 默认最长时间 | 4 小时 |
| 单响应默认最大解压后体积 | 20 MiB |

租户、Source 和 Collector 必须具有可配置配额；任何超限必须以显式状态结束，不得静默截断。

## 数据质量与成功指标

### 产品成功指标

| ID | 指标 | 产品验证目标（1.0 适用性见范围矩阵） |
| --- | --- | --- |
| `KPI-001` | 支持范围内 Source 从创建到首个有效样本的中位时间 | 不超过 30 分钟 |
| `KPI-002` | 支持范围内 Source 不编写代码即可发布的比例 | 不低于 90% |
| `KPI-003` | 已发布规则 30 天内无需重编译的比例 | 不低于 85% |
| `KPI-004` | 必填字段完整度 | 每个 Run 不低于 CollectionVersion 门槛，默认 95% |
| `KPI-005` | 同一 Sink 可识别的重复 Delivery 比例 | 低于 0.1% |
| `KPI-006` | Source 漂移发现时间 | Schedule 间隔不超过 12 小时时，不超过 2 个计划 Run且最长不超过 24 小时；更低频 Schedule 不超过 2 个计划 Run |
| `KPI-007` | 平台故障导致的 Source 恢复时间中位数 | 不超过 4 小时 |

“支持范围内 Source”指：具有合法访问权；不要求绕过验证码、付费墙或访问控制；符合 list/detail；使用 HTTP 或受限浏览器；使用 `page` 或 `next_link`；响应体积和运行时间在设计容量内。

### 质量门

- 必填字段完整度低于 CollectionVersion 门槛时，Run 不得标记为完整成功。
- 身份字段为空时必须拒绝 Item，不得生成不稳定实体键。
- 字段类型转换失败必须遵循规则中明确的 `onError`，不得使用隐式猜测。
- 空结果只有在历史基线和 Source 语义允许时才能视为成功，否则进入漂移评估。

## 边界与异常场景

- Source 重定向到未授权域名时立即阻断请求并产生安全事件。
- Source 入口只允许 HTTP(S)。匿名公共 HTTP 生产默认关闭；仅在部署配置明确允许时由 TenantAdmin 在界面采集策略中启用。携带 AccessProfileVersion 或任何凭据的 Source 请求必须使用 HTTPS，且凭据不会因 redirect 自动转发到其他 origin。
- Source 返回登录页、验证码页或封禁页时不得继续尝试绕过；Run 进入失败或部分成功。
- CollectionVersion 升级不会自动切换现有 Collector；必须重新编译、验证和发布。
- RuleVersion 发布与 Schedule 触发并发时，Run 使用创建事务中读取到的活动版本。
- 同一实体内容未变化时可以记录已观察时间，但默认不产生新的 Item 事件。
- Source 列表中未出现历史实体不代表删除；只有规则能明确识别撤销或删除时才产生 tombstone。
- Sink 不可用不会回滚已经确认的采集结果；Delivery 独立重试并最终进入 DeadLettered。
- Run 结果在 finalization 质量门完成前不得交付；Failed、Cancelled 和 TimedOut Run 默认不提升生产 ItemEvent 或 Delivery。
- ArtifactManifest 不是完整 `replayable` 模式、chunk 不连续或 Artifact 已过保留期时，系统必须明确说明无法进行证据等价回放，不能退化为实时 Source 请求并声称结果等价。

## 集成需求

- 身份认证：本地多用户与角色（administrator/engineer/reviewer/viewer）属于公开 Alpha 能力，首次设置创建 administrator，密码使用 Argon2 哈希并配合不透明服务端会话；外部 OIDC/SSO、MFA、多租户隔离与独立工作负载身份属于后续演进范围。
- 来源凭据由人工管理员通过二次确认后配置。规则绑定 AccessProfile 不可变版本，密钥轮换独立于规则发布。默认禁止外发登录后样本，仅 `redacted_samples` 允许模型处理脱敏样本。鉴权失效的运行暂停来源调度，不推进检查点，不触发 AI 修复。
- LLM：只允许编译服务使用，并记录 provider、model、promptVersion 和 toolchainVersion。
- Kafka：使用预配置 Sink，支持稳定消息键和幂等 producer 配置。
- 数据导出支持 CSV、JSONL、Parquet 和独立 DuckDB 文件。按历史归属限定需求，实体筛选遵循最新观测或最新接收口径。
- 管理员通过加密凭据环与允许运维清单配置外部目标。存储交付按运行异步执行，失败不影响采集和 Checkpoint。离线归档回读校验成功后仅标记历史版本，保持最新观测和最新接收实体可用。
- Webhook：使用预配置 HTTPS Sink，支持签名、幂等头、超时和重试。
- 对象存储：保存 raw、样本和验证报告，使用租户前缀、加密和生命周期策略。
- 可观测性：支持 OpenTelemetry trace、结构化日志、低基数指标和告警路由。

## 产品验收原则

1. 每个 `FR-*` 必须在 [`releases/v0.2-acceptance.md`](./releases/v0.2-acceptance.md) 中至少映射一个可观察验收场景。
2. 每个 `NFR-*` 必须具有自动化报告、压测、安全测试、恢复演练或人工检查证据。
3. 阻断级安全问题、跨租户访问、凭据泄露、静默数据丢失或无法追溯的生产数据均阻止发布。
4. 产品负责人和技术负责人明确批准发布证据后，1.0 才能进入生产。
5. 同一分钟的连续采集必须以实际入库先后确定最新有效版本与实体状态，不能以随机 ID 选择旧版本；未变化观测不追加 Revision 或重复交付。来源增量验收必须有真实检查点及窗口证据，不能用重复抓取去重或隔离 fixture 的通过替代。
6. 显式 `checkpointMode=observed` 策略支持受限续跑与采集覆盖检查点；覆盖只表示发现的公告已持久化为接收或可追踪拒收，不代表正文全部有效。拒收不交付，显式重处理保留历史且不推进覆盖。默认严格策略保持全部接收后推进。`official_notice_v2` 将官方原始发布日期作为输出、转载日期留在谱系，并以买方和项目元数据核验原文身份；旧规则保留原语义。

列表各页均须验证响应语义。采购网限流页和覆盖模式未知空 HTML 作为明确异常停止，不能被当作列表耗尽；停止后不发送详情请求，原有持久进度及证据保留。错误活动检查点通过新不可变策略版本失效，旧运行和数据不改写；恢复后先重建首次覆盖，再验证增量。历史策略的覆盖记录不代表当前策略已覆盖。

有限恢复批次须显式创建，保留种子失败 Run、固定规则/策略及原进度，不开启来源 Schedule。固定最多 3 次尝试和 24 小时期限，冷却 30 分钟/2 小时/6 小时；尊重更长 Retry-After，超期或预算耗尽转人工处理，不无限续期。每次最多 3 页、50 条和 120 次网络请求，批次最多预留 360 次，覆盖 robots、跳转、详情及复核请求。共享允许主机的来源执行互斥；刷新或重启不重置预算，失去租约的恢复 Run 不自动重复请求。冻结合同、签名、结构或访问限制异常停止；工程师和管理员可创建/取消，只读角色仅查看。接续验证成功不表示历史覆盖、正文完整或商业上线已验收。
7. 高频来源的相邻页锚点恢复计入每轮页数预算，无法恢复则不能推进；近期栏目有限条数不能代替既定历史窗口。中央公告历史搜索仅开放固定官网查询及其官方详情主机。广东询比采购通过显式 `official_notice_v3`、公开范围与类型、GUID 和实际模板约束接入；受限公告及扫描件仍不交付，调度由用户独立授权。

## 公开官网

同一 Web 构建提供免登录的 `/landing`，支持中英文切换、架构示例、自托管指引与登录入口。示例不读取业务数据或执行操作。控制台 `/` 保持桌面端鉴权边界。
