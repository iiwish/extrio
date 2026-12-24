import { McpGuide } from '@/components/mcp-guide'
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  ArrowRight, ArrowUpRight, Bot, Boxes, Braces, CheckCircle2, Database,
  FileKey2, Globe2, Layers, LockKeyhole, Play, ShieldCheck, Sparkles, Terminal,
} from 'lucide-react'
import { setAppLanguage } from '@/i18n/language'
import { enterSandbox } from '@/sandbox/sandbox-mode'
import './landing.css'

const repo = 'https://github.com/iiwish/extrio'
const quickstartUv = `git clone --branch v1.0.1 --depth 1 https://github.com/iiwish/extrio.git
cd extrio
pnpm --dir web install --frozen-lockfile && pnpm --dir web build
uv run --project backend extrio quickstart`
const compose = `curl -fsSLO https://raw.githubusercontent.com/iiwish/extrio/v1.0.1/deploy/docker-compose.quickstart.yml
EXTRIO_IMAGE_TAG=1.0.1 docker compose -f docker-compose.quickstart.yml up --pull always --wait`

export function Landing() {
  const { i18n } = useTranslation()
  const en = i18n.language === 'en'
  const copy = (zh: string, english: string) => en ? english : zh
  const [selected, select] = useState(1)
  const docs = repo + (en ? '#readme' : '/blob/HEAD/README.zh-CN.md')
  const title = copy('为 Agent 采集网页数据', 'Web data for agents.')
  useEffect(() => {
    const previous = document.title
    document.title = 'Extrio · ' + title
    return () => { document.title = previous }
  }, [title])

  const stages = [
    [Sparkles, 'AI Draft', copy('审核 AI 起草的字段与提取规则。', 'Review fields and extraction rules drafted by AI.'), 'field: title\nselector: article h1\nextract: text'],
    [FileKey2, copy('Ed25519 签名规则', 'Ed25519 Signed Rule'), copy('签名绑定已审核的规则版本，执行前校验完整性。', 'The signature binds the reviewed version. Verify it before execution.'), 'algorithm: Ed25519\nsubject: GatherSpec\nverification: required'],
    [Boxes, copy('确定性采集', 'Deterministic Harvest'), copy('采集器只执行已签名规则，运行时不调用模型。', 'Run only signed rules, with no model calls at runtime.'), 'input: signed rule\nruntime: deterministic\noutput: items'],
    [Database, 'Parquet / DuckDB', copy('将分区作为只读数据查询，供 Agent 分析。', 'Query immutable partitions in a read-only sandbox for agents.'), 'SELECT title\nFROM items\nLIMIT 10'],
  ] as const
  const cards = [
    [ShieldCheck, 'INV-001 / INV-002', copy('签名后执行', 'Signed execution'), copy('AI 只参与起草。审核发布后，Ed25519 签名锁定不可变规则版本，采集运行期零 LLM 调用。', 'AI drafts the rule. Publishing seals the reviewed version with an Ed25519 signature. Harvests run without an LLM.')],
    [Database, 'Parquet / DuckDB', copy('从分区到交付', 'From partitions to delivery'), copy('不可变 Parquet 分区保留采集结果。用 DuckDB 只读 SQL 沙箱查询，或交付到 PostgreSQL、S3 和 DuckDB。', 'Keep harvests in immutable Parquet partitions. Query them in a read-only DuckDB SQL sandbox or deliver to PostgreSQL, S3 and DuckDB.')],
    [Bot, 'extrio CLI / HTTP MCP', copy('Agent 提案，人工审批', 'Agents propose, people approve'), copy('通过统一的 extrio CLI 或鉴权 HTTP MCP 接入。令牌限定到 Collection，变更分为提交提案和人工审批执行两个阶段。', 'Use the extrio CLI or authenticated HTTP MCP with Collection-scoped tokens. Agents submit changes as proposals. A human reviews and authorizes execution.')],
    [LockKeyhole, 'AccessProfileVersion', copy('隔离目标侧凭据', 'Isolated target credentials'), copy('凭据版本与加密密钥分层管理，支持密钥轮换。每次跳转都检查凭据发送范围，遇到 auth_expired 即熔断。', 'Separate credential versions from rotating encryption keys. Check credential scope at every redirect and stop on auth_expired.')],
  ] as const

  const openSandbox = (event: React.MouseEvent<HTMLAnchorElement>) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return
    event.preventDefault()
    enterSandbox()
  }

  return <main className="landing" lang={i18n.language} id="top">
    <nav>
      <a href="#top"><Layers />Extrio</a>
      <a href="#architecture">{copy('核心架构', 'Architecture')}</a>
      <a href="#features">{copy('能力矩阵', 'Capabilities')}</a>
      <a href="#agents">{copy('Agent 与数据面', 'Agents & data')}</a>
      <a href="#mcp">{copy('MCP 接入', 'MCP setup')}</a>
      <button onClick={() => setAppLanguage(en ? 'zh' : 'en')}><Globe2 />{en ? '中文' : 'English'}</button>
      <a href="/sandbox" onClick={openSandbox}><Play />{copy('在线沙盒', 'Live Sandbox')}</a>
      <a href="/login">{copy('进入控制台', 'Console')} <ArrowUpRight /></a>
    </nav>
    <header>
      <span>{copy('v1.0.1 · 自托管数据基础设施', 'v1.0.1 · Self-hosted infrastructure')}</span>
      <h1>{title}</h1>
      <p>{copy('审核 AI 草稿，签名发布规则。采集时无需调用大模型。', 'Review AI drafts. Sign rules. Run without an LLM.')}</p>
      <div>
        <a href="#mcp"><Bot />{copy('复制给 Agent 一键启动', 'Copy Prompt for Your Agent')}<ArrowRight /></a>
        <a href="/sandbox" onClick={openSandbox}><Play />{copy('Live Sandbox 在线只读体验', 'Live Sandbox (Read-only)')}<ArrowRight /></a>
        <a href={docs}>{copy('查看文档', 'Documentation')}<ArrowUpRight /></a>
      </div>
    </header>
    <section id="architecture" aria-label={copy('架构示例', 'Architecture example')}>
      <div className="pipeline">
        <div className="pipeline-bar"><Layers /><b>Extrio</b> / &nbsp; web-trending <span>{copy('交互示例', 'Interactive example')}</span></div>
        <div className="pipeline-body">
          <div>
            <div className="pipeline-steps">{stages.map(([Icon, name], index) =>
              <button key={name} aria-pressed={selected === index} onClick={() => select(index)}>
                <Icon />{name}
              </button>)}</div>
            <div className="pipeline-code" aria-live="polite">
              <b><Braces /> {stages[selected][1]} <span>0{selected + 1} / 04</span></b>
              <pre>{stages[selected][3].split('\n').map((line, index) =>
                <code key={line}><i>{index + 1}</i>{line}</code>)}</pre>
              <p>{stages[selected][2]}</p>
            </div>
          </div>
          <aside>
            <b><Bot />{copy('Agent 提案', 'Agent Proposals')}</b>
            <p>{copy('根据采集结果，提议调整 web-trending 的采集计划。', 'Propose a schedule change for web-trending based on the harvest.')}</p>
            <code>toggle_schedule</code>
            <b><LockKeyhole />Scoped MCP</b>
            <p>Collection / web-trending</p>
            <strong>{copy('等待人工审核', 'Awaiting human review')}</strong>
          </aside>
        </div>
        <div className="pipeline-bar"><CheckCircle2 /> Ed25519 Verified <span>Parquet → DuckDB → Agent</span></div>
      </div>
    </section>
    <section id="features">
      {cards.map(([Icon, label, title, description], index) =>
        <article key={label} id={index === 1 ? 'agents' : undefined}>
          <div><Icon />{label}</div><h2>{title}</h2><p>{description}</p>
        </article>)}
    </section>
    <section id="mcp"><McpGuide landing /></section>
    <section id="start">
      <div>
        <h2>{copy('自托管 Extrio', 'Self-host Extrio')}</h2>
        <p>{copy('可先在 Live Sandbox 在线只读体验核心闭环，或直接复制上方提示词给你的 AI Agent 在本机启动：uv quickstart（127.0.0.1:8000，含中性演示源）或 Docker Compose（127.0.0.1:8080，初始为空）。', 'Explore the read-only Live Sandbox with zero setup, or hand the prompt above to your AI agent to launch locally via uv quickstart (127.0.0.1:8000, includes demo source) or Docker Compose (127.0.0.1:8080, starts empty).')}</p>
        <a href="#mcp"><Bot />{copy('复制给 Agent 一键启动', 'Copy Prompt for Agent')}<ArrowRight /></a>
        <a href="/sandbox" onClick={openSandbox}><Play />{copy('打开在线只读沙盒', 'Open Read-only Sandbox')}<ArrowRight /></a>
        <a href={docs}>{copy('部署文档', 'Setup guide')}<ArrowUpRight /></a>
        <a href={repo}>GitHub <ArrowUpRight /></a>
      </div>
      <div>
        <b><Terminal />uv Quickstart · {copy('127.0.0.1:8000（含演示源）', '127.0.0.1:8000 (with demo source)')}</b>
        <pre>{quickstartUv}</pre>
        <b><Terminal />Docker Compose · {copy('127.0.0.1:8080（免编译，初始为空）', '127.0.0.1:8080 (no build, starts empty)')}</b>
        <pre>{compose}</pre>
      </div>
    </section>
  </main>
}
