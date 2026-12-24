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

export type McpToolSpec = {
  readonly name: string
  readonly scope: string
}

export type McpToolGroup = {
  readonly id: 'collections' | 'authoring' | 'runs' | 'diagnostics' | 'data' | 'deliveries' | 'proposals'
  readonly tools: readonly McpToolSpec[]
}

export const MCP_TOOL_GROUPS: readonly McpToolGroup[] = [
  {
    id: 'collections',
    tools: [
      { name: 'whoami', scope: 'none' },
      { name: 'list_collections', scope: 'read:all | data:read' },
      { name: 'get_collection', scope: 'read:all' },
      { name: 'get_collection_schema', scope: 'read:all | data:read' },
      { name: 'dataset_summary', scope: 'read:all | data:read' },
      { name: 'create_collection', scope: 'collections:write (+ collectors:write, ai:explore)' },
      { name: 'update_collection_draft', scope: 'collections:write' },
    ],
  },
  {
    id: 'authoring',
    tools: [
      { name: 'list_collectors', scope: 'read:all' },
      { name: 'get_collector', scope: 'read:all' },
      { name: 'create_collector', scope: 'collectors:write' },
      { name: 'trigger_explore', scope: 'ai:explore' },
      { name: 'trigger_repair', scope: 'ai:explore' },
      { name: 'list_ai_runs', scope: 'read:all' },
      { name: 'get_ai_run', scope: 'read:all' },
    ],
  },
  {
    id: 'runs',
    tools: [
      { name: 'get_operation', scope: 'read:all' },
      { name: 'trigger_run', scope: 'runs:trigger' },
      { name: 'cancel_run', scope: 'runs:cancel' },
      { name: 'reprocess_rejected', scope: 'runs:trigger' },
      { name: 'list_runs', scope: 'read:all' },
      { name: 'get_run', scope: 'read:all' },
      { name: 'get_run_evidence', scope: 'read:all' },
    ],
  },
  {
    id: 'diagnostics',
    tools: [
      { name: 'get_data_freshness', scope: 'read:all' },
      { name: 'get_operational_diagnostics', scope: 'read:all' },
    ],
  },
  {
    id: 'data',
    tools: [
      { name: 'query_items', scope: 'read:all | data:read' },
      { name: 'get_item', scope: 'read:all | data:read' },
      { name: 'query_analytics_sql', scope: 'analytics:query' },
    ],
  },
  {
    id: 'deliveries',
    tools: [
      { name: 'list_deliveries', scope: 'read:all' },
      { name: 'get_delivery', scope: 'read:all' },
    ],
  },
  {
    id: 'proposals',
    tools: [
      { name: 'create_proposal', scope: 'proposals:create' },
      { name: 'list_proposals', scope: 'read:all | proposals:create' },
      { name: 'get_proposal', scope: 'read:all | proposals:create' },
    ],
  },
] as const

export const ALL_MCP_TOOLS: readonly string[] = MCP_TOOL_GROUPS.flatMap(group => group.tools.map(tool => tool.name))

type TabKey = 'bootstrap' | 'connect' | 'json' | 'toml'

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
  const [tab, select] = useState<TabKey>(landing ? 'bootstrap' : 'connect')
  const snippets: Record<TabKey, string> = {
    bootstrap: t('mcp.bootstrapBody'),
    connect: t('mcp.body'),
    json,
    toml,
  }
  const isPrompt = tab === 'bootstrap' || tab === 'connect'
  const steps = tab === 'bootstrap'
    ? (['bootstrapStep1', 'bootstrapStep2', 'bootstrapStep3'] as const)
    : (['issue', 'setup', 'verify'] as const)
  const hint = tab === 'bootstrap'
    ? t('mcp.bootstrapHint')
    : tab === 'connect'
      ? t('mcp.promptHint')
      : t('mcp.configHint')

  const content = <>
    <ol>{steps.map(step => <li key={step}>{t(`mcp.${step}`)}</li>)}</ol>
    <div className="mcp-snippets">
      {(['bootstrap', 'connect', 'json', 'toml'] as const).map(key =>
        <button key={key} type="button" aria-pressed={tab === key} onClick={() => select(key)}>
          {key === 'bootstrap' ? t('mcp.bootstrapTab') : key === 'connect' ? t('mcp.connectTab') : key === 'json' ? 'MCP JSON' : 'Codex TOML'}
        </button>)}
      <Snippet key={tab + i18n.language} value={snippets[tab]} prompt={isPrompt} />
    </div>
    <p>{hint}</p>
    <details className="mcp-tools-panel">
      <summary>{t('mcp.tools', { count: ALL_MCP_TOOLS.length })}</summary>
      <div className="mcp-tool-groups">
        {MCP_TOOL_GROUPS.map(group => <div key={group.id} className="mcp-tool-group">
          <h3>{t(`mcp.toolGroups.${group.id}`)} <span>({group.tools.length})</span></h3>
          <table>
            <thead>
              <tr>
                <th>{t('mcp.colTool')}</th>
                <th>{t('mcp.colScope')}</th>
                <th>{t('mcp.colDesc')}</th>
              </tr>
            </thead>
            <tbody>
              {group.tools.map(tool => <tr key={tool.name}>
                <td><code>{tool.name}</code></td>
                <td><span className="mcp-scope">{tool.scope === 'none' ? t('mcp.noExtraScope') : tool.scope}</span></td>
                <td>{t(`mcp.toolDesc.${tool.name}`)}</td>
              </tr>)}
            </tbody>
          </table>
        </div>)}
      </div>
    </details>
  </>
  return landing ? <div className="mcp-guide"><h2>{t('mcp.title')}</h2>{content}</div> :
    <details className="mcp-guide"><summary>{t('mcp.title')}</summary>{content}</details>
}
