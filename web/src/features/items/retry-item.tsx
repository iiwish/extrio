import { useMutation } from '@tanstack/react-query'
import { RotateCcw } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router-dom'
import { api } from '@/api/client'
import type { HarvestItem } from '@/api/types'
import { Button } from '@/components/ui/button'
import { useAuth } from '@/features/auth/auth-gate'
import { useWorkspaceLink } from '@/lib/workspace-navigation'

export function RetryItem({ item }: { item: HarvestItem }) {
  const { user } = useAuth()
  const { t } = useTranslation('items')
  const link = useWorkspaceLink()
  const retry = useMutation({ mutationFn: () => api.retryItem(item.id) })
  if (item.decision !== 'rejected' || item.collectorDeleted || !['administrator', 'engineer'].includes(user.role)) return null
  if (retry.data) return <span role="status" className="flex flex-wrap items-center gap-2 text-sm">
    {t('detail.retryQueued')}
    <Link className="text-primary underline" to={link(`/runs/${retry.data.resourceId}`)}>{t('detail.retryRun')} →</Link>
  </span>
  return <div className="flex flex-wrap items-center gap-2">
    <Button size="sm" variant="outline" disabled={retry.isPending} onClick={() => retry.mutate()}>
      <RotateCcw />{t(retry.isPending ? 'detail.retryPending' : 'detail.retryItem')}
    </Button>
    {retry.error && <span role="alert" className="text-destructive text-sm">{retry.error.message}</span>}
  </div>
}
