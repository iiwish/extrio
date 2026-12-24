import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { TooltipProvider } from '@/components/ui/tooltip'
import { ThemeProvider } from './theme-switch'

export function createAppQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: { staleTime: 15_000, retry: false },
      mutations: { retry: false },
    },
  })
}

const defaultQueryClient = createAppQueryClient()

export function Providers({ children, client = defaultQueryClient }: { children: ReactNode; client?: QueryClient }) {
  return (
    <QueryClientProvider client={client}>
      <ThemeProvider><TooltipProvider delayDuration={300}>{children}</TooltipProvider></ThemeProvider>
    </QueryClientProvider>
  )
}
