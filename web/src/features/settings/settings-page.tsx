import { Network } from 'lucide-react'
import { NetworkPanel } from './network-panel'
import { AccessProfiles, canReadProfiles } from './access-profiles'
import { Shield, Bot, KeyRound, Settings2 } from 'lucide-react'
import { useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { useAuth } from '@/features/auth/auth-gate'
import { AgentTokens } from './agent-tokens'
import { ModelSettingsPage, SystemSettingsPage } from './model-settings-page'

export function SettingsPage() {
  const { t } = useTranslation('settings')
  const [params, setParams] = useSearchParams()
  const { user, authEnabled } = useAuth()
  const manageTokens = authEnabled && user.role === 'administrator'
  const access = canReadProfiles(authEnabled, user.role)
  const network = ['administrator', 'engineer'].includes(user.role)
  const requested = params.get('tab')
  const tab = (requested === 'network' && network) || requested === 'models' || (requested === 'tokens' && manageTokens) || (requested === 'access' && access) ? requested : 'diagnostics'
  return <div className="page-frame settings-root">
    <h1 className="sr-only">{t('common:nav.settings')}</h1>
    <Tabs value={tab} onValueChange={(value) => {
      const next = new URLSearchParams(params)
      next.set('tab', value)
      setParams(next)
    }}>
      <TabsList variant="line" className="settings-tabs" aria-label={t('common:nav.settings')}>
        <TabsTrigger value="diagnostics"><Settings2 />{t('tabs.diagnostics')}</TabsTrigger>
        {network && <TabsTrigger value="network"><Network />{t('network.title')}</TabsTrigger>}
        {access && <TabsTrigger value="access"><Shield />{t('tabs.access')}</TabsTrigger>}
        <TabsTrigger value="models"><Bot />{t('tabs.models')}</TabsTrigger>
        {manageTokens && <TabsTrigger value="tokens"><KeyRound />{t('tabs.tokens')}</TabsTrigger>}
      </TabsList>
      <TabsContent value="diagnostics"><SystemSettingsPage /></TabsContent>
      {network && <TabsContent value="network"><NetworkPanel writable={user.role === 'administrator'} /></TabsContent>}
      {access && <TabsContent value="access"><AccessProfiles /></TabsContent>}
      <TabsContent value="models"><ModelSettingsPage /></TabsContent>
      {manageTokens && <TabsContent value="tokens"><AgentTokens /></TabsContent>}
    </Tabs>
  </div>
}
