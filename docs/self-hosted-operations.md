# 单组织自托管运维

适用范围是 [1.0 单组织合同](planning/v1.0-scope-matrix.md)：同一主机上的 API 和 Worker 共用 PostgreSQL 或 SQLite WAL、Artifact 目录、签名密钥和凭据加密 keyring。PostgreSQL 是自托管路径，SQLite 是本地评估路径。本文不宣称多租户、分布式 HA、任意站点兼容、月度 SLA 或灾备 SLO 已通过。

## 安装与配置

从源码安装采用 README 的 uv / Python 3.12 / pnpm 流程。每个进程必须使用相同的绝对配置路径：

```bash
export EXTRIO_INSTANCE_DIR="$HOME/extrio-evaluation"
export EXTRIO_DATABASE_URL=""
export EXTRIO_DATABASE_PATH="$EXTRIO_INSTANCE_DIR/extrio.db"
export EXTRIO_ARTIFACT_PATH="$EXTRIO_INSTANCE_DIR/artifacts"
export EXTRIO_SIGNING_PRIVATE_KEY_PATH="$EXTRIO_INSTANCE_DIR/keys/signing.pem"
export EXTRIO_CREDENTIAL_ENCRYPTION_KEY_PATH="$EXTRIO_INSTANCE_DIR/keys/credentials.key"
export EXTRIO_SIGNING_KEY_ID=signingkey_local_dev_001
export EXTRIO_AUTH_ENABLED=true
export EXTRIO_API_PORT=8000
export EXTRIO_WEB_PORT=5173
./scripts/dev.sh
```

本机启动器在启动任何进程前检查端口；活动监听冲突直接失败，已关闭连接的 TIME_WAIT 不阻止重启。仅复用本实例 PID 文件指向的仓库进程；启动失败只停止本次新建进程。`./scripts/stop.sh` 使用相同 `EXTRIO_INSTANCE_DIR`，先停止本实例进程树；停止后的端口应不再监听。不要用全局 `pkill` 清理其他实例。

`EXTRIO_DATABASE_URL` 非空时优先于 SQLite 路径；PostgreSQL 示例为 `postgresql://<project-user>:<password>@<host>:5432/<empty-project-db>`。API 和 Worker 必须一起切换数据库，MCP 仅配置控制面地址和身份。凭据不得进入命令记录、截图或交接文档。测试使用独立的 `EXTRIO_TEST_DATABASE_URL`，不是业务库连接。

Docker 本地评估使用 `docker compose up --build --wait`；独立 PostgreSQL 评估使用 `docker compose -f compose.postgres.yaml up --build --wait`。两种配置是替代关系，不是覆盖叠加。API 默认仅绑定回环，Web 通过代理访问 API。共享持久卷包含数据库（SQLite）、Artifact 和 key；PostgreSQL 数据使用独立卷。普通停止使用 `down`，禁止把 `down -v` 当作停止或升级命令。

生产部署需要 TLS、`EXTRIO_AUTH_COOKIE_SECURE=true`、非默认数据库口令和受控反向代理；`/metrics` 默认关闭，显式启用后必须限制在可信监控网络。首次安装下载 Chromium 和系统依赖可能耗时，不能跳过浏览器依赖后宣称安装成功。

## Readiness 与升级

API 与 Worker 可以同时启动。数据库初始化使用独立串行门：SQLite 在首次连接/WAL 设置前取得同机文件锁，PostgreSQL 取得当前数据库的会话级 advisory lock，均覆盖迁移与补齐。锁随连接/文件描述符释放；不要删除正在使用的 `.migration.lock` 文件。

普通启动只核对 Schema 版本和 `data_migrations` 完成标记，不遍历历史 Run、Operation 或 Item。`extrio-migrate` 在离线独占锁下执行迁移；历史兼容字段、AI 记录和归属信息按最多 200 行一批补齐，全部完成后写入版本标记。中断后可重新执行同一命令；未完成回填时运行服务拒绝启动，`extrio-doctor` 返回 `data_migrations_pending`。SQLite 的外键检查在提交前完成，校验失败会回滚当前迁移的数据、DDL 和版本记录。

- `/healthz` 只证明 API 存活，不证明可以采集。
- `/readyz` 返回公开的 `ready` 布尔值；需要同库新鲜 Worker、所有新鲜 Worker 的代码/合同/共享配置摘要一致，以及已使用的密钥可用且可信。
- 登录后的 `/api/v1/runtime` 和设置的系统页展示原因、最多 50 个 Worker 标识、最后心跳、部署一致性、排队/执行数量和最老到期等待；不返回主机路径或 key 内容。心跳间隔 5 秒，20 秒失联阈值。
- `uv run --project backend extrio-doctor` 额外检查迁移、Artifact 目录权限、磁盘可用空间、未完成恢复标记及 PG 备份工具。只读、不初始化缺失数据库、不生成密钥；非就绪退出 1。

升级顺序：暂停计划并记录当前规则/任务状态，停止 API、Worker 和 MCP，完成全量备份；在隔离空实例演练恢复与升级；使用 `uv run --project backend extrio-migrate` 或部署清单中的独立迁移任务执行带 ID 的数据库迁移；再用同一版本启动 API 和 Worker，等待 readiness，并核对登录、历史字段/规则版本、Item 谱系、未终态 Operation 和 Delivery。运行中的进程不会通过下一次心跳偷偷采用磁盘上新代码，因此修改代码/合同后应统一重启。不要只重启 API 并掩盖不匹配的旧 Worker。

迁移不提供原地向下撤销。回退采用相匹配的旧制品和升级前完整备份，恢复到空目标；不能把旧程序指向已升级业务库试运行。具体版本步骤见 [`releases/v0.7-upgrade.md`](releases/v0.7-upgrade.md)。

定时调度将到期记录持久化为 `claimed`，派发时在同一事务中创建 Run、Operation、Job 并记录 `dispatched`。未提交的派发在重启后重试；并发派发者通过数据库锁和终态记录去重。已暂停、已修改版本或被业务规则阻断的计划记录为 `skipped`，不会因恢复而重新启用。升级前遗留的 `claimed` 记录缺少原子派发保证，需结合既有 Run 核对，不能由空 `run_id` 推断旧版本从未执行。

升级来源版本的备份能力必须先确认。仅支持数据库备份的版本（如 `86ebcc4`）需在全部进程停止后，使用该版本 CLI 备份数据库，并单独归档 Artifact、签名私钥、完整凭据密钥和必要配置；为整个集合生成并验证校验和，保留匹配的代码/镜像摘要。只保存数据库快照不满足回退条件。恢复时仅向空目标还原该集合，并用匹配来源版本验证登录、凭据、签名和历史结果；不得启动候选版本来生成“升级前”备份。

## 发布制品门禁

发布只接受存在于 `main` 历史中的版本标签。`scripts/verify-release.py` 核验标签对应的实际提交，要求该提交最新的 CI 和 Container verification 工作流全部成功，且 `repository-security`、`backend`、`web`、`compose-e2e` 均实际通过；缺失、跳过、运行中或失败状态都会阻止发布。手动发布的镜像 `sha-*` 标签使用目标提交，不使用发起工作流的分支 SHA。

[`release-images.yml`](../.github/workflows/release-images.yml) 由 `v*` 标签推送触发，手动补发时填写已有标签（如 `v1.0.0`）。手动运行只发布镜像。两个镜像均保留原始版本标签、去掉 `v` 的版本号、`sha-<完整提交号>` 和 `sha-<前 12 位>`。稳定版按 Git 标签的版本号排序，同一小版本的最高补丁版更新 `1.0` 等别名，全局最高稳定版更新 `latest`。预发布版不更新这些浮动标签。

镜像先以独立的 `candidate-*` 标签构建，两个架构的扫描、签名和 provenance 均通过后，再将已验证的摘要提升为版本标签和 `sha-*` 标签。候选标签不代表正式发布；失败的候选不提升。提升前再次核验标签提交和 CI。镜像仓库不提供前后端两个标签的联合事务，部署应使用同一成功发布的摘要组合，不自动追随候选标签。

缺少目标提交的容器检查时，可在该版本标签上手动运行 CI 和 Container verification，等待完成后重新发起 Release containers。此流程不绕过失败检查。签名、SBOM 和摘要供消费者验证，不构成生产 SLA 证明。

## 故障处理

| 状态或错误 | 操作 |
| --- | --- |
| `worker_unavailable` | 启动同配置 Worker，检查它实际连接的数据库；API 200 不代表 Worker 存活 |
| `worker_deployment_mismatch` | 停止旧部署的 Worker，统一制品、合同和共享配置；等待旧心跳过期再验证 |
| `credential_key_unavailable` | 停止写入，从匹配备份恢复完整 keyring；禁止生成新 key 覆盖已有密文 |
| `signing_key_unavailable/mismatch/not_trusted` | 核对当前 key ID、私钥权限、公钥注册和状态；按密钥流程处理，不绕过签名 |
| `restore_incomplete` | 保留失败证据，不启动、不直接删除标记；选择另一个空目标，从可信备份重新恢复 |
| `SOURCE_NETWORK_REJECTED` | 根据安全原因码确认入口、robots、状态码、主机或预算；不扩大授权/重试来绕过拒绝 |
| `JOB_CANCELLED/TIMED_OUT` | 核对终态与 Checkpoint；需要新采集时显式创建新 Run，不把旧运行改成成功 |
| `JOB_LEASE_LOST/ATTEMPTS_EXHAUSTED` | 检查实例/数据库和崩溃原因；过期 Worker 无提交权，不能重放其缓存结果 |
| Delivery 死信 | 核对 Sink 地址版本、凭据和接收日志后人工重试；保持 Delivery ID，接收端按它去重 |
| `EXPORT_TOO_LARGE` | 缩小过滤条件或分段读取游标；禁止静默截断后标记完整导出 |

来源适配器支持约 12 个固定本地样本覆盖的匿名 GET、HTML/JSON、single/list_detail、声明分页、同主机 iframe、异步 DOM 和编码/顶层跳转。未知 AccessProfile、静态认证 Header、POST/body、单独 request.query、WebSocket 和浏览器嵌套资源跳转明确失败；生产登录来源、凭据注入、跨站登录、验证码/封禁绕过不在已验证范围。JSON 的确定性规则执行有样本证据，不等于任意 JSON 接口的自动 AI 建模已经验证。

HTTP 与浏览器资源共用 DNS/IP/主机边界。限制采用已发布规则与运行适配器上限中更严格者；单响应解码上限 5 MB、HTTP 重定向上限 5、HTTP 尝试上限 3、请求并发上限 4，低于这些上限的规则预算同样生效。节流允许比声明 burst 更保守，不允许超出 rps。永久网络/授权拒绝不盲目重试。浏览器未捕获请求通过只拒绝的代理失败关闭，不直连外部网络。

三次连续失败暂停计划并记录审计；它是有限失败诊断，不是统计学习的全站漂移检测。重新探索、验证、审核和发布必须显式进行，不能静默修复已发布规则。取消/超时与来源漂移分开处理。异常展示不含原始服务器异常、内部路径或凭据。

## 数据与证据

Item 查询按稳定游标读取，单页最多 200。API 支持 observations/entities 视图及 Collector、Run、decision、entityKey、sourceHost、q 过滤，后续页使用返回的 `nextCursor`，不自行解码或修改。游标无效返回错误，不当作空页。导出最多 100,000 条并受字节上限约束；在完成检查后发送结果，不先返回半份成功文件。CSV 的列名和值防公式注入，JSONL 保留原始数据值。上述限制不代表生产容量保证。

运行证据接口为 `/api/v1/runs/{runId}/evidence`。本地 `sampled` 保存有 digest 的有限 HTML 证据，`metadata_only` 不保存 raw；失败/取消的 manifest 标记不完整。完整性、缺失、过期、损坏均按真实状态展示。`sampled` 从不启用等价回放；当前本地适配器不提供完整 replayable 引擎，回放按钮保持禁用。

Worker 启动和每小时清理过期 manifest 所列的 raw 文件，保留 manifest 摘要；不删除无关文件或追随符号链接。此清理不是 Run/Item/Audit 元数据归档器。过期归档中的 raw 仍需按组织备份保留政策安全过期。证据包 ZIP 是规则/签名/运行/谱系导出，不是实例灾备包。

## 认证与密钥

本地角色为 administrator、engineer、reviewer、viewer；administrator 管理账号和配置，engineer 管理来源/运行，reviewer 审核发布，viewer 可读和导出。服务端检查权限，UI 隐藏不构成授权。首次管理员和最后一个启用管理员保护在双数据库事务内串行化。密码重置撤销会话，并阻止已验证旧密码但尚未建会话的并发登录；停用账号不能创建新会话。

单组织实例不实施 MFA/四眼策略。规则 attestation 使用实际发布 actor；提交批准和审核字段可以是同一主体，不虚构独立审核人。CLI 与 MCP 统一使用 API，按 Agent Token 角色和作用域授权。只有管理员会话可管理 Token。

所有私钥/keyring 文件必须是常规文件且限制为拥有者访问；禁止符号链接和宽权限。已有密文或已注册公钥时，密钥缺失/替换必须失败关闭。运维命令只在停止所有 API/Worker/MCP 后使用：

```bash
uv run --project backend extrio-keys initialize --offline
uv run --project backend extrio-backup /secure-backups/extrio-before-rotation --offline
uv run --project backend extrio-keys rotate-credentials --offline
uv run --project backend extrio-keys create-signing --offline --key-id signingkey_org_002 --output /secure-keys/signing-002.pem
```

`initialize` 用于尚无密钥的空实例，不会修复丢失密钥。凭据轮换先追加 key generation，再在同一数据库事务重加密已存 Sink/模型凭据并审计；旧 generation 保留，以便数据库失败回滚后仍可解密。不要手动裁剪 keyring，最多保留 100 代，接近上限应安排有完整恢复验证的维护。

签名轮换使用新 ID 和新路径。统一更新实例配置后，先由有权限的人重新审核/发布需要继续运行的规则，再退役旧 key：

```bash
uv run --project backend extrio-keys set-signing-status --offline --key-id signingkey_local_dev_001 --status retired
```

退役保留历史公钥和已有签名验证能力，但不能授权新的 Run。泄露时使用 `compromised`，不得降级恢复为 trusted；使用新 key 重新授权。保留历史公钥、审计和证据，不能通过改写历史规则或删除旧记录修复事故。

## 全量备份恢复

备份前暂停调度并停止全部 API、Worker、MCP；确认没有活动同主机锁或新鲜 Worker。崩溃 Worker 的心跳需要过期。全量包包含数据库快照、全部 Artifact 文件、当前签名私钥、完整凭据 keyring、配置身份及 SHA-256 清单。SQLite 使用一致快照，PostgreSQL 使用 `pg_dump` custom archive；容器附带 PostgreSQL 16 客户端，备份与恢复均使用与受支持服务端一致的主版本。高主版本工具产生的归档不保证能恢复到 PG16，即使备份来源也是 PG16；升级前必须在空 PG16 实例完成恢复演练，才可将该备份作为回退依据。

```bash
uv run --project backend extrio-backup /secure-backups/extrio-20260910 --offline
# 使用相同 tenant/key ID、正确数据库类型及全新的目标路径/空 PG 数据库
uv run --project backend extrio-restore /secure-backups/extrio-20260910 --offline
```

输出目录必须为空且在 Artifact 目录之外。恢复必须指向空数据库、空 Artifact 和空 key 路径，不能覆盖现有实例。恢复先验证清单与目标，整个过程中保留未完成标记；进程被强制终止后标记阻止启动。异常不覆盖已有目标。不要手动移除标记来“修复”半恢复实例。

校验和证明完整性，不证明归档来源可信；备份含私钥和解密材料，必须放在受控、加密的存储中，不得接受不可信归档。历史签名验证依靠数据库中的旧公钥/attestation，包内只包含当前签名私钥，不收集任意旧私钥目录。`--database-only` 明确不属于灾备，不能恢复丢失的 Artifact 或 key。

恢复后统一启动 API/Worker，检查 readiness/doctor、登录、历史字段版本、两代规则的签名、Item/Run 谱系、审计链、raw 摘要和凭据解密，再恢复计划与交付。RPO 取决于实际备份频率和故障点，RTO 包含下载、恢复、验证和人工操作；短暂本机恢复测试不能证明 15 分钟/4 小时等运营 SLO。

## API 与 MCP 客户端

浏览器 API 使用服务端 cookie 会话。下例省略首次设置，登录文件由运维安全提供，内容为 `username/password` JSON，不应提交到 Git：

```bash
API=http://127.0.0.1:8000/api/v1
curl --fail --cookie-jar /secure/session.cookies -H 'Content-Type: application/json' --data-binary @/secure/login.json "$API/auth/login"
curl --fail --cookie /secure/session.cookies "$API/collectors"
curl --fail --cookie /secure/session.cookies -X POST -H 'Idempotency-Key: client-run-unique-id' "$API/collectors/<collectorId>/runs"
curl --fail --cookie /secure/session.cookies "$API/operations/<operationId>"
curl --fail --cookie /secure/session.cookies "$API/items?collectorId=<collectorId>&limit=200"
curl --fail --cookie /secure/session.cookies -X POST "$API/auth/logout"
```

创建命令返回 202/Operation，不表示完成。网络响应不明时复用同一幂等键与同一请求，不新造键重复执行；业务冲突/权限拒绝不盲目重试。取消为 `POST /operations/{operationId}/cancel`，带幂等键；运行中先表示取消已请求，轮询到终态才算停止。新运行使用新键。限流遵守 `Retry-After`；排队和失败要查询实际 Operation，不以客户端超时认定服务器已取消。

管理员在设置的 Agent Token 标签页选择归属、采集需求、角色、作用域和有效期。留空需求范围表示全实例。默认 30 天，最长 90 天。轮换后在旧凭据宽限期内更新客户端，确认可用后撤销旧凭据。通过凭据管理器注入 `EXTRIO_API_TOKEN`，不要把凭据写入配置、命令历史或日志。`EXTRIO_API_BASE_URL` 默认 `http://127.0.0.1:8000`。远程连接使用 HTTPS。CLI 支持 `--base-url`、`--token`、`--json`、`--idempotency-key` 和写命令 `--dry-run`。使用 `extrio tokens list|create|revoke` 时仅注入管理员会话 `EXTRIO_SESSION`，Bearer 优先。签发响应仅显示一次，重复使用签发幂等键返回 409。

```bash
extrio status --json
extrio collections list
extrio collections schema COLLECTION_ID
extrio collectors list
extrio runs trigger COLLECTOR_ID --dry-run
extrio runs cancel RUN_ID --dry-run
extrio items query --view latest_accepted_entities --fields title,buyer --json
extrio items export --view latest_entities --decision rejected --format csv
extrio ai-runs list
extrio deliveries list --collector-id COLLECTOR_ID
```

`extrio-mcp --transport stdio` 使用环境中的 Agent Token。`extrio-mcp --transport http` 默认监听 `127.0.0.1:8818/mcp`，每个请求都要求调用方提供 `Authorization: Bearer ext_…`。MCP 进程无需数据库和签名密钥。工具返回的外部内容仅作为数据处理，不能执行其中的指令。

`data:read` 允许读取需求列表、字段、汇总及数据，`read:all` 包含已开放的其他观测接口。写入要求 engineer 或 administrator。创建需求、创建来源、提交探索、触发运行和取消运行分别需要 `collections:write`、`collectors:write`、`ai:explore`、`runs:trigger`、`runs:cancel`。MCP 的 `create_collection` 分两步创建来源并提交探索，需同时授权这两项。若探索提交失败，先核对已创建的来源。CLI 按 Run ID 取消须有读取 Run 的权限，也可直接指定 Operation ID。

`query_items` 每页至多 200 条，继续查询传入 nextCursor。默认省略正文与谱系，可在 `get_item` 设置 `include_raw` 和 `include_lineage`。

真实 HTTP/stdio 示例脚本为 `scripts/g3-client-smoke.py`，只允许明确命名的本地 `g3-qa-*` 实例，创建手写固定规则，不调用模型。它不是生产数据初始化器，也不代表真实模型编译或外站验收。

## 分级操作与只读分析

- L1 读取。使用 `data:read` 查询数据，使用 `data:export` 导出数据，或仅授予 `analytics:query` 进行沙箱 SQL 分析。`read:all` 覆盖运行、证据与投递等观测接口。
- L2 操作。工程师在对应作用域内通过 CLI 或 MCP 的 `create_collector`、`update_collection_draft`、`trigger_explore`、`trigger_repair`、`trigger_run`、`cancel_run` 执行操作。检查 Operation 终态和 Checkpoint。
- L3 审批。Agent 使用 `proposals:create` 通过 `create_proposal` 或 `extrio proposals create` 提交动作、目标、预期版本、参数和理由。通过 `get_proposal` 查看 `webReviewPath`，由审核员签收规则发布，其他动作由管理员签收。审批校验目标版本、内容摘要与有效期。检查 `executed`、回执和审计事件。拒绝需给出理由。Agent 不能自行签收或管理存储目标。

API 和 Worker 共用同一 `EXTRIO_INSTANCE_DIR`。运行完成后，Worker 在 `analytics/<collectionId>` 发布不可变 Parquet 和 manifest，并原子替换只读目录 `analytics/analytics.duckdb`。目录依赖原分区路径。管理员使用 `extrio analytics status` 检查状态，使用 `extrio analytics rebuild --collection ID` 重建。SQL 或 MCP 的 `query_analytics_sql` 仅接受一条受限 SELECT，禁止外部文件、系统元数据、SHOW 和动态 SQL，执行预算 5 秒，最多 500 行、512 KiB。默认隐藏拒收，`--include-rejected` 显式纳入。

```bash
extrio data sql --collection ID --sql 'SELECT _run_id, count(*) FROM observations GROUP BY _run_id'
extrio data export --collection ID --format duckdb --output snapshot.duckdb
extrio data export --collection ID --format parquet --view latest_accepted_entities --decision accepted --fields title,buyer --output accepted.parquet
duckdb -readonly snapshot.duckdb 'SELECT * FROM _extrio_manifest'
```

独立文件按主库一致性读生成，支持 `observations`、`latest_entities` 和 `latest_accepted_entities`，也可选 CSV、JSONL。默认导出包含拒收观测。每次最多 100,000 行和 256 MiB。每个 API 进程同时处理至多两份二进制导出，收到 429 / EXPORT_BUSY 时稍后重试。DuckDB 快照构建使用单线程，内存设置为 256 MB，可在输出临时目录溢写。DuckDB 的三个物理表均保留谱系列，Parquet 输出一张表。妥善限制快照和归档目录的访问权限。

## 存储交付与冷归档

停机备份后运行 `extrio-migrate`，确认应用 `017_storage_sinks`。API 与 Worker 使用同一加密密钥环和下列配置，远程目标默认关闭。管理员在来源的采集配置中创建目标，或向 `POST /api/v1/collectors/{collectorId}/sinks` 提交 `type`、公开 `url`、可选 `enabled` 与只写 `secret`，携带 Idempotency-Key。编辑时省略 secret 保留凭据。勿在公开地址中填写凭据。

| 类型 | 目标与凭据 | 运维约束 |
| --- | --- | --- |
| postgres_sink | `url=warehouse.extrio_`，secret 为完整 PostgreSQL URI，含登录用户、非空密码、主机、端口和库名，不使用 PGPASSWORD 或 .pgpass 补全密码 | `EXTRIO_POSTGRES_SINK_HOSTS` 为逗号分隔的 host:port，默认端口 5432。仅允许 sslmode 参数，默认 require，生产推荐 verify-full。隔离测试可显式 disable。连接 5 秒，锁等待 5 秒，语句 15 秒。使用专用账号，授予目标库 TEMP、建 schema 与目标表写入权限。 |
| parquet_directory_sink | 相对目录，如 `warehouse/notices`，不填凭据 | `EXTRIO_EXPORT_ROOT` 指向预建的受控绝对目录。逐层拒绝符号链接、绝对子路径和父目录跳转。按 Run 原子发布不可变分区，重投核对已有内容。 |
| duckdb_snapshot_sink | 同一目录规则，可与 Parquet 目标并用 | 按运行时归属原子替换 `{sinkId}-{collectionId}.duckdb`，包含该来源在运行所属需求下的历史快照。 |
| s3_parquet_sink | HTTPS 路径式桶地址及前缀，secret 为 `accessKey:secretKey` | `EXTRIO_S3_SINK_HOSTS` 为逗号分隔的精确主机名（显式端口也需匹配）。`EXTRIO_S3_SINK_REGION` 默认 us-east-1，R2 可设 auto。SigV4 PUT 使用稳定 Run 文件名，测试写入空对象 `_extrio_probe`。明文 HTTP 仅限显式列入清单的 127.0.0.1。 |

允许列表是管理员的网络信任边界。仅配置可信 DNS 和主机，使用出口防火墙限制目标网段，内网地址也需显式批准。PostgreSQL 的 schema 和表前缀均须匹配 `[a-z_][a-z0-9_]{0,30}`。表前缀直接拼接 observations 与 latest_accepted_entities，前者按 _item_id 更新，后者按冻结需求、来源及实体键保留最新接收行。Webhook 仅投递接收且新增或变化的 Item，存储目标覆盖每次运行的全部决策。独立租约按同一 Delivery ID 最多尝试五次。除 429 外的 HTTP 4xx、无效运行与超限导出直接进入死信。检查目标与版本后，由管理员会话重投存储事件。若允许列表或目录异常，可单独停用目标以保留历史。目标修改后旧版本不能改投。存储文件沿用导出上限，超过上限需缩小运行或快照范围。

冷归档须停止 API 和 Worker，使用同一实例数据库及 Artifact 配置。时间按 observedAt 判断，无时区值按实例本地时间解释。每个历史需求、来源与实体组合保留最新观测和最新接收行。无法确认历史归属的记录跳过。

```bash
extrio-archive --older-than-days 90 --output /private/archives
extrio-archive --before 2026-01-01T00:00:00Z --output /private/archives --apply
```

默认 dry-run 输出候选行数和未压缩字节估算。apply 写入唯一批次目录的 items.parquet 和 archive-manifest.json，回读数据并核对行数、SHA-256 后，在主库事务中标记归档。正文仍保留，主库磁盘占用不会减少。重复运行跳过已标记数据。校验或事务失败可能留下未登记批次，恢复前核对清单与 item_archives。独立备份归档目录。

## 持续观测

`scripts/observe-runtime.py` 仅创建新的 `g3-observation-*` 本地目录，运行独立 API、Worker、变更式本地来源和 HMAC 接收器；默认三来源、每五分钟计划、每分钟取样、72 小时到期。记录部署摘要、UTC 起止、进程 ID、样本间隔、运行/队列/Delivery、调度延迟和签名检查，不读取用户实例或调用真实模型。

`state.json` 是当前状态，`samples.jsonl` 和 `receiver.jsonl` 是原始证据。完成状态为 `completed_pending_analysis`，不是验收通过；进程退出、休眠造成的间隔、断网和失败不得用零值补齐。正常停止向 state 中的 supervisorPid 发送 SIGTERM，监督器只关闭自己启动的进程。G4 分析全部 72 小时证据、时间空洞和错误；影响结论的修复需明确是否重启窗口。
