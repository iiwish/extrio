import { useQuery } from '@tanstack/react-query'
import { api } from '@/api/client'
import { useAuth } from '@/features/auth/auth-gate'

export function usePools(enabled = true) {
  const { user } = useAuth()
  return useQuery({
    queryKey: ['proxy-pools', user.id], queryFn: api.proxyPools, retry: false,
    enabled: enabled && ['administrator', 'engineer'].includes(user.role),
  })
}
