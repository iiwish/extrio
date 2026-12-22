# Extrio v0.2 提取与规范化语义

## 1. 元数据

| 字段 | 内容 |
| --- | --- |
| 文档版本 | `v1.1.1` |
| 状态 | `Ready_For_User_Review` |
| 适用规则 | `extrio.gather.v1` |
| 权威来源 | [`../SSOT.md`](../SSOT.md) 中的 `INV-001`、`INV-002`、`INV-003` |
| 最后更新 | `2026-12-22` |
| 审批责任 | 技术负责人 |

## 2. 目标

本合同定义 HTTP parser、Browser DOM、编译校验器和 Worker 对同一响应的字段提取、类型转换与规范化行为。第三方库默认值不得覆盖本文语义。

v0.2 只支持标量字段提取。数组和嵌套对象可以通过 `valueType=json` 接收 JSONPath 返回的单个 JSON value，但 CSS selector 不支持隐式聚合多个节点。

## 3. 输入文档

### 3.1 HTML

- HTTP transport 使用 WHATWG HTML Living Standard 的 tree-construction 行为构建 DOM。
- 编码按有效 HTTP `Content-Type` charset、BOM、HTML meta charset、UTF-8 的顺序确定；冲突时采用最前面的有效来源并记录诊断。
- 解码错误使用 U+FFFD，不采用平台默认 locale。
- `base URL` 是最终响应 URL；页面 `<base>` 只有在解析后仍属于 allowedHosts 时才用于相对 URL 解析。
- Browser transport 使用导航完成后的 DOM snapshot；snapshot 时点由 `browserPolicy.waitUntil` 和 `browserPolicy.postLoadDelayMs` 共同决定，engine/version、viewport、deviceScaleFactor、locale 和 timezoneId 由 RuleVersion 固定。
- HTTP 与 Browser transport 的 DOM 不保证相同，因此 transport 属于 RuleVersion 行为和 output lineage。
- Browser live render 不承诺仅凭初始响应 bytes 可重复；确定性提取与证据等价回放以持久化 canonical DOM snapshot 为输入，不重新执行 JavaScript。

### 3.2 JSON

- JSON 必须符合 RFC 8259，不允许重复 object key、NaN 或 Infinity。
- 输入解码固定为 UTF-8；错误编码或重复 key 产生 `EXTRACT_DOCUMENT_INVALID`。
- JSON number 在转换前保持十进制词法值；不得先转为平台浮点再生成 identity 或 fingerprint。

### 3.3 官方文档派生输入

签名的 `official_notice_v1` 输入为 `extrio.official-document.v1` JSON envelope，包含详情标题、发布日期、纯文本正文及独立 resolution 来源证据，不将结构化项目字段序列化为公告正文。HTML 正文取发布者正文节点；精确官方原文须核验项目、阶段和日期。PDF 以独立进程解析，限制 5MB、40 页、20 秒 CPU、25 秒墙钟及内存；任一图片页缺少充分文本层即拒收，不执行 OCR 或 PDF 动作。EPS 正文为公开数据与发布者模板的可见渲染文本，技术谱系明确为派生结果而非原始 DOM。原始响应和派生快照分别保留；resolution 错误强制拒收，即使字段 selector 返回非空也不能变为 accepted。

采购标讯模板 `tender_notices_v1` 输出六个字段。公告标题 `title`、发布时间 `publishedAt`、详情链接 `sourceUrl` 和公告正文 `content` 必填，采购人 `buyer` 和预算金额 `budget` 可空。身份键由 `title` 和 `sourceUrl` 组成，变更指纹包括 `title` 和 `content`。历史记录遵循各自冻结的 CollectionVersion。

每条结构化正文去除 U+0000 和首尾空白，最多保留 200,000 个 Unicode 码点，超限时末尾包含换行及 `…[正文已截断]`。多个 PDF 按文档和页序合并，共用一次长度限制。经规则允许且识别为已知页脚的末页只计入总页数及 `footerPages`，不写入正文。变更检测比较完整落盘值，`changeSummary` 对超过 300 个字符的字段值仅保存前 160 个字符、长度与 SHA-256。

## 4. Selector 方言

### 4.1 CSS

- CSS selector 使用 Selectors Level 4 的静态结构子集。
- 支持类型、ID、class、attribute、组合器、`:first-child`、`:last-child`、`:nth-child()`、`:not()`、`:is()` 和 `:where()`。
- 禁止伪元素、动态状态、`:has()`、供应商扩展和需要布局/视觉状态的 selector。
- 字段 selector 必须以 `::text`、`::html` 或 `::attr(name)` 结束。
- `itemsSelector` 不带提取后缀，返回 DOM 顺序的节点集合。

### 4.2 JSONPath

- JSONPath 使用 RFC 9535 语义。
- v0.2 支持 name、index、wildcard、array slice 和 filter selector。
- 禁止实现自定义函数、脚本表达式、递归执行或网络访问。
- 结果顺序遵循 RFC 9535；实现不得按 object hash 顺序重排。

### 4.3 Selector 解析

- Selector 必须由结构化 parser 解析，禁止 `eval`、字符串替换执行或把 selector 转为源代码。
- Selector 最大长度 4096 bytes，嵌套深度最大 32。
- 编译时和运行时必须使用相同的 dialectVersion；RuleVersion 通过 runtimeCompatibility 固定该版本。

## 5. 节点数量语义

每个 FieldRule 必须声明 `multipleMatchPolicy`：

| 值 | 0 个匹配 | 1 个匹配 | 多个匹配 |
| --- | --- | --- | --- |
| `error` | 进入缺失值处理 | 使用唯一结果 | 产生 `EXTRACT_MULTIPLE_MATCHES` |
| `first` | 进入缺失值处理 | 使用唯一结果 | 按文档顺序使用第一个并记录计数 |

- `required=true` 时，0 个匹配按 onError 处理，且 onError 只能是 `reject_item` 或 `fail_run`。
- `required=false` 时，0 个匹配产生 null；运行时再按 onError 和 normalizedItemSchema 判断是否合法。
- 普通字段的 `::text` 返回节点及后代的文本。字符串正文 `content` 和 `body` 使用下述正文提取规则。
- `::html` 返回按 8.7 节生成的 Extrio canonical HTML；属性顺序不参与业务比较。
- `::attr(name)` 在属性不存在时视为 0 个值，空属性值仍是合法空字符串。
- JSONPath 返回单个 JSON value；多个结果遵循 multipleMatchPolicy。

### 5.1 正文文本

字符串正文的 CSS `::text`、`::html` 以及带 `strip_html` 的 JSONPath 使用同一只读遍历。保留 `form` 内的正文，跳过表单控件、脚本、样式、隐藏节点、导航、页眉页脚、侧栏和嵌入对象。行内文字按原顺序拼接。段落、标题、列表项、表格行等块级边界和 `br` 用换行符 `\n` 分隔，同一行的表格单元格用制表符 `\t` 分隔。合并单元格内的连续空白并略去空行，正文的 `collapse_whitespace` 保留这些结构分隔符。未指定 `strip_html` 的 JSON 字符串按原文读取。

## 6. 缺失、null 与空值

- 缺失表示 selector 没有结果；JSON `null` 是一个明确结果，两者不得混同。
- 空字符串在执行 trim 后仍为空时，对 identity 字段等同无效缺失；其他字段保留空字符串，除非 normalizedItemSchema 禁止。
- 空数组和空 object 是合法 JSON value，不等同 null。
- `onError=null` 只适用于 `required=false`；输出 null 必须被 normalizedItemSchema 允许。
- 任何隐式默认值必须写入 CollectionVersion 和 RuleVersion，v0.2 FieldRule 不提供未声明默认值。

## 7. 字符串与 Unicode

- 字符串在类型转换后、transforms 前执行 Unicode NFC normalization。
- identity 和 fingerprint 使用 NFC 后的 UTF-8 字符串。
- `trim` 只移除 Unicode White_Space 属性定义的首尾字符。
- `collapse_whitespace` 把一个或多个 Unicode White_Space 转为单个 U+0020，并执行 trim。
- `lowercase` 与 `uppercase` 使用 Unicode Default Case Conversion，不使用租户或主机 locale。
- 大小写转换可能改变字符数量，转换结果再次执行 NFC。

## 8. 类型转换

### 8.1 string

只接受字符串或 HTML text/attribute 结果。JSON number、boolean 和 object 不自动转字符串。

### 8.2 integer

- 接受十进制字符串或 JSON integer。
- 语法为可选 `-` 加数字，不允许千位符、指数、小数、`+`、locale 数字或前后空白。
- 规范值是无前导零的十进制整数；`-0` 规范为 `0`。
- 范围限制为有符号 64-bit；超出产生类型错误。

### 8.3 number

- 接受 JSON number 或 ASCII 十进制字符串。
- 不允许千位符、货币符号、百分号、NaN、Infinity 或 locale 小数点。
- 使用任意精度十进制解析；identity/fingerprint 使用无无意义尾零的规范十进制字符串。
- 输出为 JSON number 时必须能被 RFC 8785/JCS 安全表达，否则产生类型错误。

### 8.4 boolean

只接受 JSON boolean，以及大小写不敏感的字符串 `true`、`false`、`1`、`0`。规范输出为 JSON boolean。

### 8.5 datetime

`datetimeFormat` 只允许：

- `RFC3339`
- `ISO8601_DATE`
- `UNIX_SECONDS`
- `UNIX_MILLISECONDS`

无 offset 的输入使用 `defaultTimezone`。`defaultTimezone` 必须是 IANA time zone ID；runtimeCompatibility 必须固定 `tzdbVersion`。DST 模糊时间默认拒绝，DST 不存在时间拒绝，不自动偏移。规范输出统一为 UTC RFC 3339，保留输入能够证明的最高精度。

### 8.6 url

- 采用 WHATWG URL parser，以最终响应 URL 或合法 `<base>` 为 base。
- 规范化 scheme/host 小写、IDN 使用 ASCII punycode、移除默认端口和 fragment。
- 保留 path 与 query 参数顺序；不移除业务参数，不自行排序 query。
- 禁止 userinfo；detail URL 必须在解析、DNS 和 redirect 每一步通过 Source 安全检查。

### 8.7 html

- 输入必须来自 `::html`。
- 规范值由 DOM fragment 递归生成：保留节点与子节点顺序；文本节点执行 NFC；元素和属性名使用 parser 规范名；属性按 `(namespace URI 或空字符串, local name)` 的 UTF-8 字节序排序；属性值统一双引号并按 HTML serializer 转义；comment、void element 与字符引用遵循 WHATWG fragment serialization。
- normalized payload 与 fingerprint 使用同一 canonical HTML UTF-8 值，不保留仅由原始属性顺序造成的差异。
- 存储与展示继续受安全合同的 sanitizer 约束；sanitized 展示内容不是 payloadFingerprint 输入。

### 8.8 json

- 输入必须是一个 JSON value。
- 规范化使用 RFC 8785 JCS；不允许外部引用、可执行表达式或非 JSON 类型。

## 9. Transform 顺序

1. Selector 求值。
2. 节点数量策略。
3. 原始值读取。
4. Unicode NFC。
5. transforms 按规则数组顺序执行。
6. valueType 转换；`absolute_url` 是 url 转换的预处理步骤。
7. normalizedItemSchema 校验。
8. identity、outputContractDigest 和 payloadFingerprint 计算。

同一个 transform 在一个字段中最多出现一次。类型不适用的 transform 在编译时拒绝，例如对 integer 使用 `strip_html`。

### 9.1 transforms 值形态

`transforms` 数组项接受两种形态：

- 纯字符串：`trim`、`collapse_whitespace`、`lowercase`、`uppercase`、`absolute_url`、`strip_html`。
- 对象形态：`{"type":"regex_extract","pattern":"<RE2>","group":<0-8>}` 或 `{"type":"url_path","prefix":"/observed/path/"}`；`trim` 等既有 transform 使用纯字符串，对象形态包装其他类型会被 Schema 拒绝。

两种形态可共存于同一数组并按顺序执行。Schema 通过 `oneOf` 限定每个数组项的合法形态。

### 9.2 `regex_extract`

`regex_extract` 在字符串值上执行一次 RE2 搜索，并把指定捕获组作为新的字段值：

| 属性 | 约束 | 语义 |
| --- | --- | --- |
| `type` | 恒为 `regex_extract` | 对象形态标识 |
| `pattern` | 1–512 字节，RE2 兼容 | 搜索模式；直接支持 Unicode 字面字符（如中文） |
| `group` | 整数 0–8，缺省 `0` | 输出第 N 个捕获组；`0` = 整个匹配 |

执行语义：

1. 输入必须已经是字符串（selector 原始值或前序 transform 的输出）；非字符串值跳过该 transform。
2. 命中时：取第 `group` 个捕获组（`group=0` 为整个匹配；索引越界按无匹配处理）替换当前值，继续执行数组中的后续 transforms，随后进入第 6 步 valueType 转换。
3. 未命中时：**输出值不存在**，该字段进入既有缺失值处理——`required=true` 时按 `onError=reject_item|fail_run` 执行质量门（产生 `EXTRACT_NO_MATCH` 类拒绝证据）；`required=false` 且 `onError=null` 时输出 null，此时 `normalizedItemSchema` 必须允许该字段为 null。
4. `pattern` 使用 **RE2 语法**：不支持前瞻 `(?=...)`/`(?!...)`、后顾 `(?<=...)`/`(?<!...)`、反向引用 `\1`–`\9` 与 `(?P=name)`。RE2 无回溯引擎保证线性时间与确定性；离线语义校验器（`re2_pattern_error`）在审核前拒绝越界 pattern，运行时 RE2 引擎是最终裁决者。
5. `regex_extract` 属于 transforms 链，执行先于 valueType 转换：pattern 命中的字符串（如 `"355.6"`）随后按 `valueType=number` 转为 `355.6`。与 identity/fingerprint 的交互与其它 transform 一致——指纹输入取 transforms 完成后的规范值。

### 9.3 `url_path`

输入为纯 ASCII 数字 ID；前缀最长 1024 字符，只包含斜杠、ASCII 字母、数字、下划线和连字符，必须以单个根斜杠开头并以斜杠结尾。以当前响应 URL 为基地址，拼接固定前缀与 ID 后形成同主机 URL。无效 ID 或前缀产生缺失值，不进行请求。该 transform 不支持域名、查询、片段、变量、表达式或路径穿越；生成的详情 URL 仍受网络策略与总预算约束。

## 10. Output contract 与 fingerprint

- outputContractDigest 对 `{normalizedItemSchema, identityFields, fingerprintFields, eventSemantics}` 使用 JCS 和 SHA-256 计算。`eventSemantics` 精确为 `{emitUnchanged, eventTypes, tombstonePolicy}`；无 tombstonePolicy 时 eventTypes 为 `["upsert"]`，存在时为按 UTF-8 字节序排序的 `["tombstone","upsert"]`，缺少 tombstonePolicy 时使用 JSON `null`。Sink 绑定和交付策略不进入该摘要。
- identity 和 payload fingerprint 输入必须是包含字段名与规范类型值的 JCS object，不能只拼接值数组。
- fingerprintFields 缺失或类型错误时，不得产生 Revision。
- 字段描述、UI label、质量阈值和 Schedule 不属于 outputContractDigest。
- normalizedItemSchema 或事件含义变化必须产生新的 outputContractDigest。

## 11. 错误分类

| 错误码 | 含义 |
| --- | --- |
| `EXTRACT_DOCUMENT_INVALID` | HTML/JSON 无法按固定语义解析 |
| `EXTRACT_SELECTOR_INVALID` | Selector 不符合允许方言 |
| `EXTRACT_NO_MATCH` | 必填字段无匹配 |
| `EXTRACT_MULTIPLE_MATCHES` | multipleMatchPolicy=error 且结果超过一个 |
| `EXTRACT_TYPE_INVALID` | 值不能按 valueType 严格转换 |
| `EXTRACT_TIME_AMBIGUOUS` | DST 或时区输入存在歧义 |
| `EXTRACT_URL_FORBIDDEN` | URL 越过 origin 或网络边界 |
| `EXTRACT_SCHEMA_INVALID` | 规范化结果不满足 Item Schema |

错误必须包含字段名、stage、selector 摘要、error code 和 requestId；不得回显包含 secret 或敏感 query 的完整值。

## 12. 兼容与验收

- 共享机器向量见 [`canonicalization-fixtures.json`](./canonicalization-fixtures.json)；所有 inputVariants 必须产生相同 expected canonical UTF-8 bytes 与 SHA-256。
- dialect、HTML parser、Unicode、decimal、URL、datetime 或 transform 语义改变属于行为变化，必须提升 runtime 兼容版本；不兼容变化使用新的 GatherSpec 主版本。
- Python 编译/控制面校验器、执行 runtime 与 TypeScript 合同测试必须共享正例、反例和 golden output fixtures。
- fixtures 必须覆盖多节点、缺失/null/空值、Unicode 版本、DST、decimal、URL、HTML 属性重排、Browser DOM snapshot 和 JSONPath 顺序。
- 同一 fixture 在所有受支持 runtime 上必须产生相同规范化 JSON、entityKey、outputContractDigest、payloadFingerprint、revisionKey 和 eventId。
