import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it } from 'vitest'
import { ALL_MCP_TOOLS, McpGuide } from '@/components/mcp-guide'
import en from '@/i18n/locales/en/settings.json'
import zh from '@/i18n/locales/zh/settings.json'
import { setAppLanguage } from '@/i18n/language'

const EXPECTED_31_TOOLS = [
  'whoami',
  'list_collections',
  'get_collection',
  'get_collection_schema',
  'dataset_summary',
  'create_collection',
  'update_collection_draft',
  'list_collectors',
  'get_collector',
  'create_collector',
  'trigger_explore',
  'trigger_repair',
  'list_ai_runs',
  'get_ai_run',
  'get_operation',
  'trigger_run',
  'cancel_run',
  'reprocess_rejected',
  'list_runs',
  'get_run',
  'get_run_evidence',
  'get_data_freshness',
  'get_operational_diagnostics',
  'query_items',
  'get_item',
  'query_analytics_sql',
  'list_deliveries',
  'get_delivery',
  'create_proposal',
  'list_proposals',
  'get_proposal',
] as const

afterEach(() => {
  cleanup()
  setAppLanguage('zh')
})

describe('McpGuide', () => {
  it('matches all 31 backend MCP tools in both locales without drift', () => {
    expect(ALL_MCP_TOOLS).toHaveLength(31)
    expect([...ALL_MCP_TOOLS].sort()).toEqual([...EXPECTED_31_TOOLS].sort())
    expect(Object.keys(zh.mcp.toolDesc).sort()).toEqual([...EXPECTED_31_TOOLS].sort())
    expect(Object.keys(en.mcp.toolDesc).sort()).toEqual([...EXPECTED_31_TOOLS].sort())
  })

  it('defaults to bootstrap scenario on landing and existing-instance scenario in settings', async () => {
    const user = userEvent.setup()
    const { unmount } = render(<McpGuide landing />)
    expect(screen.getByRole('button', { name: zh.mcp.bootstrapTab })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: zh.mcp.connectTab })).toHaveAttribute('aria-pressed', 'false')

    await user.click(screen.getByRole('button', { name: zh.mcp.copyPrompt }))
    expect(await navigator.clipboard.readText()).toEqual(zh.mcp.bootstrapBody)

    await user.click(screen.getByRole('button', { name: zh.mcp.connectTab }))
    await user.click(screen.getByRole('button', { name: zh.mcp.copyPrompt }))
    expect(await navigator.clipboard.readText()).toEqual(zh.mcp.body)
    unmount()

    render(<McpGuide />)
    expect(screen.getByRole('button', { name: zh.mcp.connectTab })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: zh.mcp.bootstrapTab })).toHaveAttribute('aria-pressed', 'false')

    await user.click(screen.getByText(zh.mcp.title))
    for (const tool of EXPECTED_31_TOOLS) {
      expect(screen.getByText(tool)).toBeInTheDocument()
    }
  })

  it('keeps both scenario prompts aligned with security boundaries and closed-loop tools in zh and en', () => {
    for (const locale of [zh.mcp, en.mcp]) {
      for (const term of [
        'https://github.com/iiwish/extrio',
        '--branch v1.0.2',
        '8000',
        '8080',
        'pnpm --dir web build',
        'extrio quickstart --dry-run',
        'EXTRIO_QUICKSTART_PASSWORD',
        '127.0.0.1:8000/readyz',
        'v1.0.2/deploy/docker-compose.quickstart.yml',
        'EXTRIO_IMAGE_TAG=1.0.2',
        'ghcr.io/iiwish/extrio-backend:1.0.2',
        'ghcr.io/iiwish/extrio-web:1.0.2',
        'uv run --project',
        'extrio-mcp --transport stdio',
        'EXTRIO_API_BASE_URL',
        'EXTRIO_API_TOKEN',
        'whoami',
        'list_collections',
      ]) {
        expect(locale.bootstrapBody).toContain(term)
      }
      for (const term of [
        'whoami',
        'get_collection',
        'list_runs',
        'get_ai_run',
        'get_operation',
        'get_delivery',
        'create_collector(collection_id=...)',
        'create_proposal',
        'get_proposal',
        'webReviewPath',
      ]) {
        expect(locale.body).toContain(term)
      }
    }
  })
})
