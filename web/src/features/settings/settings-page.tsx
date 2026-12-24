import { OpsAlerts } from './ops-alerts'
import { DeliveryTargets } from './delivery-targets'
import { Database, Bell, Network, Shield, Bot, KeyRound, Settings2 } from 'lucide-react'
import { NetworkPanel } from './network-panel'
import { AccessProfiles, canReadProfiles } from './access-profiles'
import { useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { useAuth } from '@/features/auth/auth-gate'
import { AgentTokens } from './agent-tokens'
import { ModelSettingsPage, SystemSettingsPage } from './model-settings-page'

export function SettingsPage() {
  const { t } = useTranslation('settings')
  const [params, setParams] = useSearchParams()
  const { user, authEnabled, isSandbox } = useAuth()
  const manageTokens = (authEnabled && user.role === 'administrator') || isSandbox
  const access = canReadProfiles(authEnabled, user.role, isSandbox)
  const operations = ['administrator', 'engineer'].includes(user.role)
  const requested = params.get('tab')
  const allowed = ((requested === 'destinations' || requested === 'alerts' || requested === 'network') && operations) ||
    requested === 'models' || (requested === 'tokens' && manageTokens) || (requested === 'access' && access)
  const tab = allowed ? requested : 'diagnostics'
  return <div className="page-frame settings-root">
    <h1 className="sr-only">{t('common:nav.settings')}</h1>
    <Tabs value={tab} onValueChange={(value) => {
      const next = new URLSearchParams(params)
      next.set('tab', value)
      setParams(next)
    }}>
      <TabsList variant="line" className="settings-tabs" aria-label={t('common:nav.settings')}>
        <TabsTrigger value="diagnostics"><Settings2 />{t('tabs.diagnostics')}</TabsTrigger>
        {operations && <TabsTrigger value="alerts"><Bell />{t('alerts.title')}</TabsTrigger>}
        {operations && <TabsTrigger value="network"><Network />{t('network.title')}</TabsTrigger>}
        {operations && <TabsTrigger value="destinations"><Database />{t('destinations.title')}</TabsTrigger>}
        {access && <TabsTrigger value="access"><Shield />{t('tabs.access')}</TabsTrigger>}
        <TabsTrigger value="models"><Bot />{t('tabs.models')}</TabsTrigger>
        {manageTokens && <TabsTrigger value="tokens"><KeyRound />{t('tabs.tokens')}</TabsTrigger>}
      </TabsList>
      <TabsContent value="diagnostics"><SystemSettingsPage /></TabsContent>
      {operations && <TabsContent value="alerts"><OpsAlerts writable={user.role === 'administrator'} /></TabsContent>}
      {operations && <TabsContent value="network"><NetworkPanel writable={user.role === 'administrator'} /></TabsContent>}
      {operations && <TabsContent value="destinations"><DeliveryTargets writable={user.role === 'administrator'} /></TabsContent>}
      {access && <TabsContent value="access"><AccessProfiles /></TabsContent>}
      <TabsContent value="models"><ModelSettingsPage /></TabsContent>
      {manageTokens && <TabsContent value="tokens"><AgentTokens /></TabsContent>}
    </Tabs>
  </div>
}
