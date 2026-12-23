import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { api, ApiRequestError } from '@/api/client'
import type { Proposal, UserRole } from '@/api/types'
import { AuthGate } from '@/features/auth/auth-gate'
import { ProposalsPage } from './proposals-page'

const proposal: Proposal = {
  id: 'proposal_test', status: 'pending', targetType: 'collector', targetId: 'collector_test',
  action: 'toggle_schedule', expectedRevision: 2, rationale: 'Resume daily runs',
  proposedBy: { type: 'agent', id: 'agent_test', name: 'Operator' },
  payload: { enabled: true }, impactSummary: { before: { schedule: { enabled: false } }, proposed: {} },
  payloadDigest: 'test', createdAt: '2026-05-01T00:00:00Z', expiresAt: '2026-05-02T00:00:00Z',
  webReviewPath: '/proposals/proposal_test',
  receipt: { operation: 'create_proposal', action: 'create_proposal', target: {}, beforeSummary: {}, afterSummary: {},
    impactedResources: [], reversible: true, undoHint: 'Reject', auditEventId: 'audit_test' },
}

function mount(role: UserRole, path = proposal.webReviewPath) {
  vi.spyOn(api, 'authState').mockResolvedValue({ authEnabled: true, authenticated: true, setupRequired: false,
    user: { id: 'user', username: 'user', displayName: 'User', role } })
  vi.spyOn(api, 'proposal').mockResolvedValue(proposal)
  vi.spyOn(api, 'proposals').mockResolvedValue({ items: [proposal], total: 1 })
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter initialEntries={[path]}>
    <AuthGate><Routes><Route path="/proposals/:proposalId?" element={<ProposalsPage />} /></Routes></AuthGate>
  </MemoryRouter></QueryClientProvider>)
  return userEvent.setup()
}

afterEach(() => { cleanup(); vi.restoreAllMocks() })

it('filters and follows a proposal link without exposing reviewer actions to a viewer', async () => {
  const user = mount('viewer', '/proposals')
  expect(await screen.findByRole('link')).toHaveAttribute('href', proposal.webReviewPath)
  expect(await screen.findByRole('heading', { name: '提案' })).toBeVisible()
  expect(await screen.findByText('启用')).toBeVisible()
  expect(screen.getByText('停用')).toBeVisible()
  const raw = screen.getByText('查看原始负载 / 技术信息').closest('details')!
  expect(raw).not.toHaveAttribute('open')
  await user.click(raw.querySelector('summary')!)
  expect(raw).toHaveTextContent('agent_test')
  await user.click(screen.getByRole('button', { name: '历史记录' }))
  await user.selectOptions(await screen.findByRole('combobox', { name: '状态' }), 'executed')
  await waitFor(() => expect(api.proposals).toHaveBeenCalledWith('executed', 1, 50, expect.any(AbortSignal)))
  await user.click(await screen.findByRole('link'))
  expect(await screen.findByText('Resume daily runs')).toBeInTheDocument()
  expect(screen.getByRole('heading', { level: 2, name: '变更调度开关' })).toBeInTheDocument()
  expect(document.querySelectorAll('h1')).toHaveLength(1)
  expect(screen.queryByRole('textbox')).toBeNull()
})

it('requires a reason and restricts schedule approval to administrators', async () => {
  const user = mount('reviewer')
  const decide = vi.spyOn(api, 'decideProposal').mockResolvedValue({ ...proposal, status: 'rejected', decidedByUserId: 'reviewer' })
  const reject = await screen.findByRole('button', { name: '拒绝' })
  expect(screen.queryByText('批准并执行')).toBeNull()
  expect(reject).toBeDisabled()
  await user.type(screen.getByRole('textbox'), 'Too frequent')
  await user.click(reject)
  expect(decide).not.toHaveBeenCalled()
  await user.click(within(screen.getByRole('dialog')).getByText('确认'))
  expect(await screen.findByText('已拒绝')).toBeInTheDocument()
  expect(decide).toHaveBeenCalledWith(proposal.id, 'reject', 'Too frequent')
})

it('shows the executed receipt only after server confirmation', async () => {
  const user = mount('administrator')
  const decide = vi.spyOn(api, 'decideProposal').mockRejectedValueOnce(new ApiRequestError({
    code: 'REVISION_CONFLICT', message: 'Conflict', requestId: 'request', retryable: false,
  }, 409))
    .mockResolvedValueOnce({ ...proposal, status: 'executed', decidedByUserId: 'admin' })
  await user.click(await screen.findByText('批准并执行'))
  await user.click(within(screen.getByRole('dialog')).getByText('确认'))
  expect(await screen.findByRole('alert')).toHaveTextContent('请核对提案状态和目标版本')
  expect(screen.queryByText('已执行')).toBeNull()
  await user.click(screen.getByText('批准并执行'))
  await user.click(within(screen.getByRole('dialog')).getByText('确认'))
  expect(await screen.findByText('audit_test')).toBeInTheDocument()
  expect(decide).toHaveBeenCalledWith(proposal.id, 'approve', '')
})

it.each([403, 422, 500, undefined])('shows the specific error for %s instead of a conflict', async (status) => {
  const user = mount('administrator')
  const message = status ? `Request failed (${status})` : 'Connection failed'
  vi.spyOn(api, 'decideProposal').mockRejectedValue(new ApiRequestError({
    code: 'UNEXPECTED_RESPONSE', message, requestId: 'request', retryable: false,
  }, status))
  await user.click(await screen.findByText('批准并执行'))
  await user.click(within(screen.getByRole('dialog')).getByText('确认'))
  expect(await screen.findByRole('alert')).toHaveTextContent(message)
  expect(screen.getByRole('textbox')).toBeInTheDocument()
})

it.each([['2.9', 2], ['-1', 1], ['bad', 1], ['Infinity', 1_000_000]])('normalizes page %s', async (input, expected) => {
  mount('viewer', '/proposals?page=' + input)
  await waitFor(() => expect(api.proposals).toHaveBeenCalledWith('pending', expected, 50, expect.any(AbortSignal)))
})

it('keeps page size and filter when opening an inline review', async () => {
  const user = mount('viewer', '/proposals?status=executed')
  const size = await screen.findByRole('combobox', { name: '每页行数' })
  expect(size.querySelector('[value="200"]')).toBeNull()
  await waitFor(() => expect(size).toBeEnabled())
  expect(await screen.findByRole('link')).toHaveAttribute('href', proposal.webReviewPath + '?status=executed')
  await user.selectOptions(size, '20')
  await waitFor(() => expect(api.proposals).toHaveBeenCalledWith('executed', 1, 20, expect.any(AbortSignal)))
  await user.click(await screen.findByRole('link'))
  expect(await within(await screen.findByRole('article')).findByText('Resume daily runs')).toBeInTheDocument()
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(await screen.findByRole('combobox', { name: '每页行数' })).toHaveValue('20')
  expect(screen.getByRole('combobox', { name: '状态' })).toHaveValue('executed')
})

it('filters historical proposals by type and keeps completed reviews read-only', async () => {
  const user = mount('administrator', '/proposals')
  const history = { ...proposal, id: 'published', status: 'executed' as const, action: 'publish_rule' as const,
    payload: { reviewDecisions: { price: 'risk_accepted' } }, webReviewPath: '/proposals/published',
    impactSummary: { before: { name: 'City procurement', fields: [{ key: 'price', label: '预算', selector: '.budget' }] } } }
  vi.mocked(api.proposals).mockResolvedValue({ items: [proposal, history, { ...proposal, status: 'rejected' }], total: 3 })
  vi.mocked(api.proposal).mockImplementation(async id => id === history.id ? history : proposal)
  await user.click(await screen.findByRole('button', { name: '历史记录' }))
  await user.selectOptions(screen.getByRole('combobox', { name: '变更操作' }), 'publish_rule')
  expect(await screen.findByText('预算 · price')).toBeVisible()
  expect(screen.getByText('接受风险')).toBeVisible()
  expect(screen.getAllByRole('link')).toHaveLength(1)
  expect(screen.queryByRole('textbox')).toBeNull()
  expect(screen.queryByRole('button', { name: '批准并执行' })).toBeNull()
})

it('keeps the all segment active on an all-status deep link', async () => {
  mount('viewer', '/proposals?status=all')
  expect(await screen.findByRole('button', { name: '全部状态' })).toHaveAttribute('aria-pressed', 'true')
})
