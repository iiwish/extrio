import { ArrowLeft, Check, Copy, Terminal } from 'lucide-react'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { exitSandbox } from './sandbox-mode'
import './sandbox-banner.css'

const QUICKSTART_COMMAND = `git clone https://github.com/iiwish/extrio.git
cd extrio
docker compose up --build --wait`

export function SandboxBanner() {
  const { t } = useTranslation('common')
  const [open, setOpen] = useState(false)
  const [copied, setCopied] = useState(false)

  async function copyQuickstart() {
    try {
      await navigator.clipboard.writeText(QUICKSTART_COMMAND)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1800)
    } catch {
      setCopied(false)
    }
  }

  return (
    <>
      <div className="sandbox-banner" role="region" aria-label={t('sandbox.bannerAria')}>
        <div className="sandbox-banner-info">
          <span className="sandbox-dot" aria-hidden="true" />
          <strong>{t('sandbox.bannerTitle')}</strong>
          <span className="sandbox-banner-sep" aria-hidden="true">·</span>
          <span className="sandbox-banner-desc">{t('sandbox.bannerSubtitle')}</span>
        </div>
        <div className="sandbox-banner-actions">
          <Button type="button" size="xs" variant="outline" onClick={() => setOpen(true)}>
            <Terminal className="size-3.5" aria-hidden="true" />
            {t('sandbox.quickstartAction')}
          </Button>
          <Button type="button" size="xs" variant="ghost" onClick={() => exitSandbox('/landing')}>
            <ArrowLeft className="size-3.5" aria-hidden="true" />
            {t('sandbox.backToLanding')}
          </Button>
        </div>
      </div>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="sandbox-quickstart-dialog">
          <DialogHeader>
            <DialogTitle>{t('sandbox.quickstartTitle')}</DialogTitle>
            <DialogDescription>{t('sandbox.quickstartDescription')}</DialogDescription>
          </DialogHeader>
          <div className="sandbox-quickstart-block">
            <pre><code>{QUICKSTART_COMMAND}</code></pre>
            <p className="text-xs text-muted-foreground">{t('sandbox.quickstartHint')}</p>
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" size="sm" onClick={() => void copyQuickstart()}>
              {copied ? <Check className="size-3.5" /> : <Copy className="size-3.5" />}
              {copied ? t('sandbox.copied') : t('sandbox.copyCommand')}
            </Button>
            <Button asChild size="sm">
              <a href="https://github.com/iiwish/extrio#readme" target="_blank" rel="noreferrer">
                {t('sandbox.openDocs')}
              </a>
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}
