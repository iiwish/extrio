import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import i18next from 'i18next'
import { type ReactNode, useEffect } from 'react'
import { TooltipProvider } from '@/components/ui/tooltip'
import { isSandboxActive } from '@/sandbox/sandbox-mode'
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
  useEffect(() => {
    const handleLanguageChanged = () => {
      if (isSandboxActive()) {
        void client.invalidateQueries()
      }
    }
    i18next.on('languageChanged', handleLanguageChanged)
    return () => {
      i18next.off('languageChanged', handleLanguageChanged)
    }
  }, [client])

  return (
    <QueryClientProvider client={client}>
      <ThemeProvider><TooltipProvider delayDuration={300}>{children}</TooltipProvider></ThemeProvider>
    </QueryClientProvider>
  )
}
