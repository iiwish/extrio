import { Check, Copy } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import './mcp-guide.css'

const json = `{
  "mcpServers": {
    "extrio": {
      "command": "extrio-mcp",
      "args": ["--transport", "stdio"],
      "env": { "EXTRIO_API_BASE_URL": "http://127.0.0.1:8000" }
    }
  }
}`
const toml = `[mcp_servers.extrio]
command = "extrio-mcp"
args = ["--transport", "stdio"]
env_vars = ["EXTRIO_API_TOKEN"]

[mcp_servers.extrio.env]
EXTRIO_API_BASE_URL = "http://127.0.0.1:8000"`

const tools = [
  ['data', 'data:read', 'list_collections · get_collection_schema · dataset_summary · query_items · get_item'],
  ['SQL', 'analytics:query', 'query_analytics_sql'],
  ['monitor', 'read:all', 'list_collectors · get_collector · get_run · get_run_evidence · list_ai_runs · list_deliveries · get_data_freshness · get_operational_diagnostics'],
  ['status', 'read:all / proposals:create', 'list_proposals · get_proposal'],
  ['retry', 'runs:trigger', 'reprocess_rejected'],
  ['propose', 'proposals:create', 'create_proposal'],
] as const

function Snippet({ value, prompt, shortcut = false }: { value: string, prompt: boolean, shortcut?: boolean }) {
  const { t } = useTranslation('settings')
  const [result, setResult] = useState<'copied' | 'failed'>()
  useEffect(() => {
    if (result !== 'copied') return
    const timer = window.setTimeout(() => setResult(undefined), 2200)
    return () => window.clearTimeout(timer)
  }, [result])

  async function copy() {
    try {
      await navigator.clipboard.writeText(value)
      setResult('copied')
    } catch { setResult('failed') }
  }
  return <>
    <button type="button" className="mcp-copy" onClick={copy} aria-live="polite">
      {result === 'copied' ? <><Check />{t('mcp.copied')}</> :
        <><Copy />{shortcut ? t('mcp.quickCopy') : prompt ? t('mcp.copyPrompt') : t('mcp.copyConfig')}</>}
    </button>
    {result === 'failed' && <p role="alert">{t('mcp.failed')}</p>}
    {!shortcut && <pre tabIndex={0}>{value}</pre>}
  </>
}

export function AgentPromptCopy() {
  const { t } = useTranslation('settings')
  return <Snippet value={t('mcp.body')} prompt shortcut />
}

export function McpGuide({ landing = false }: { landing?: boolean }) {
  const { t, i18n } = useTranslation('settings')
  const [tab, select] = useState<'prompt' | 'json' | 'toml'>(landing ? 'json' : 'prompt')
  const snippets = { prompt: t('mcp.body'), json, toml }
  const content = <>
    <ol>{(['issue', 'setup', 'verify'] as const).map(step => <li key={step}>{t(`mcp.${step}`)}</li>)}</ol>
    <div className="mcp-snippets">
      {(['prompt', 'json', 'toml'] as const).map(key =>
        <button key={key} type="button" aria-pressed={tab === key} onClick={() => select(key)}>
          {key === 'prompt' ? t('mcp.prompt') : key === 'json' ? 'MCP JSON' : 'Codex TOML'}
        </button>)}
      <Snippet key={tab + i18n.language} value={snippets[tab]} prompt={tab === 'prompt'} />
    </div>
    <p>{tab === 'prompt' ? t('mcp.promptHint') : t('mcp.configHint')}</p>
    <details>
      <summary>{t('mcp.tools')}</summary>
      <dl>{tools.map(([label, scope, names]) => <div key={label}>
        <dt>{label === 'SQL' ? label : t(`mcp.${label}`)} <span>{scope}</span></dt>
        <dd>{names}</dd>
      </div>)}</dl>
    </details>
  </>
  return landing ? <div className="mcp-guide"><h2>{t('mcp.title')}</h2>{content}</div> :
    <details className="mcp-guide"><summary>{t('mcp.title')}</summary>{content}</details>
}
