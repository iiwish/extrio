import { AlertCircle, Eye, EyeOff, LoaderCircle, LockKeyhole } from 'lucide-react'
import { createContext, type FormEvent, type ReactNode, useCallback, useContext, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, ApiRequestError, onStepUp } from '@/api/client'
import type { AuthState, AuthUser } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { getSandboxUser, resolveSandboxLocale } from '@/sandbox/sandbox-data'
import { enterSandbox, exitSandbox } from '@/sandbox/sandbox-mode'
import { isPublicStaticSite } from '@/lib/public-static-site'

interface AuthContextValue {
  authEnabled: boolean
  isSandbox: boolean
  user: AuthUser
  logout: () => Promise<void>
}

const developmentUser: AuthUser = {
  id: 'user_local_development',
  username: 'local',
  displayName: 'Local Administrator',
  role: 'administrator',
}

const AuthContext = createContext<AuthContextValue>({
  authEnabled: false,
  isSandbox: false,
  user: developmentUser,
  logout: async () => {},
})

export function useAuth() {
  return useContext(AuthContext)
}

export function SandboxGate({ children }: { children: ReactNode }) {
  const { i18n } = useTranslation()
  const locale = resolveSandboxLocale(i18n.resolvedLanguage ?? i18n.language)
  return (
    <AuthContext.Provider value={{
      authEnabled: false,
      isSandbox: true,
      user: getSandboxUser(locale),
      logout: async () => { exitSandbox('/landing') },
    }}>
      {children}
    </AuthContext.Provider>
  )
}

function AuthForm({ state, onAuthenticated }: { state: AuthState; onAuthenticated: (state: AuthState) => void }) {
  const { t } = useTranslation('auth')
  const setup = state.setupRequired
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [showPassword, setShowPassword] = useState(false)

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setSubmitting(true)
    setError(null)
    const form = new FormData(event.currentTarget)
    const username = String(form.get('username') ?? '')
    const password = String(form.get('password') ?? '')
    try {
      const next = setup
        ? await api.setupAuth({ username, password, displayName: String(form.get('displayName') ?? '') || undefined })
        : await api.login({ username, password })
      onAuthenticated(next)
    } catch (reason) {
      setError(reason instanceof ApiRequestError ? reason.message : t('error.operationFailed'))
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <main className="auth-screen">
      <section className="auth-panel" aria-labelledby="auth-title">
        <a href="/landing" className="auth-brand"><span className="brand-mark">E</span><strong>Extrio</strong><span className="ml-auto text-sm text-primary">{t('website')} ↗</span></a>
        <div className="auth-heading">
          <LockKeyhole aria-hidden="true" />
          <div><h1 id="auth-title">{setup ? t('setup.title') : t('login.title')}</h1><p>{setup ? t('setup.subtitle') : t('login.subtitle')}</p></div>
        </div>
        <form className="auth-form" onSubmit={submit} aria-busy={submitting}>
          {setup && <label><span>{t('form.displayName')}</span><Input name="displayName" autoComplete="name" maxLength={64} placeholder={t('form.displayNamePlaceholder')} /></label>}
          <label><span>{t('form.username')}</span><Input name="username" autoComplete="username" minLength={3} maxLength={64} required autoFocus /></label>
          <div className="auth-password-field"><label htmlFor="auth-password">{t('form.password')}</label><div><Input id="auth-password" name="password" type={showPassword ? 'text' : 'password'} autoComplete={setup ? 'new-password' : 'current-password'} minLength={setup ? 8 : undefined} maxLength={256} required /><Button type="button" variant="ghost" size="icon-sm" aria-label={t(showPassword ? 'form.hidePassword' : 'form.showPassword')} title={t(showPassword ? 'form.hidePassword' : 'form.showPassword')} onClick={() => setShowPassword(value => !value)}>{showPassword ? <EyeOff /> : <Eye />}</Button></div></div>
          {error && <div className="auth-error" role="alert"><AlertCircle />{error}</div>}
          <Button type="submit" size="lg" disabled={submitting}>
            {submitting && <LoaderCircle className="animate-spin" />}{setup ? t('setup.submit') : t('login.submit')}
          </Button>
        </form>
      </section>
    </main>
  )
}

function PasswordConfirmation() {
  const { t } = useTranslation('settings')
  const [confirm, setConfirm] = useState<((ok: boolean) => void) | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let pending: ((ok: boolean) => void) | undefined
    const unregister = onStepUp(() => new Promise<boolean>(resolve => {
      if (pending) return resolve(false)
      pending = resolve
      setError('')
      setConfirm(() => (ok: boolean) => {
        pending = undefined
        setConfirm(null)
        resolve(ok)
      })
    }))
    return () => { unregister(); pending?.(false) }
  }, [])

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || !confirm) return
    const form = event.currentTarget
    const password = String(new FormData(form).get('password'))
    form.reset()
    setBusy(true)
    setError('')
    try {
      await api.reauthenticate(password)
      confirm(true)
    } catch (reason) {
      const code = reason instanceof ApiRequestError ? reason.code : ''
      setError(t(code === 'RATE_LIMITED' ? 'tokens.limited' : code === 'INVALID_CREDENTIALS' ? 'tokens.incorrect' : 'tokens.failure'))
    } finally {
      setBusy(false)
    }
  }

  return <Dialog open={!!confirm} onOpenChange={open => { if (!open && !busy) confirm?.(false) }}>
    <DialogContent showCloseButton={!busy}>
      <DialogHeader>
        <DialogTitle>{t('tokens.verify')}</DialogTitle>
        <DialogDescription>{t('tokens.verifyHint')}</DialogDescription>
      </DialogHeader>
      <form className="grid gap-4" onSubmit={submit}>
        <Input type="password" autoComplete="current-password" name="password" required
          aria-label={t('auth:form.password')} disabled={busy} />
        {error && <p role="alert" className="text-destructive">{error}</p>}
        <DialogFooter>
          <Button type="button" variant="outline" disabled={busy} onClick={() => confirm?.(false)}>{t('common:action.cancel')}</Button>
          <Button type="submit" disabled={busy}>{t('tokens.retry')}</Button>
        </DialogFooter>
      </form>
    </DialogContent>
  </Dialog>
}

export function AuthGate({ children }: { children: ReactNode }) {
  const staticSite = isPublicStaticSite()
  const { t } = useTranslation(['auth', 'common'])
  const [state, setState] = useState<AuthState | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)

  const loadState = useCallback(async () => {
    try {
      setState(await api.authState())
      setLoadError(null)
    } catch (reason) {
      setLoadError(reason instanceof ApiRequestError ? reason.message : t('error.connectFailed'))
    }
  }, [t])

  useEffect(() => {
    if (staticSite) {
      enterSandbox('', { replace: true })
      return
    }
    const initialLoad = window.setTimeout(loadState, 0)
    window.addEventListener('extrio:auth-required', loadState)
    return () => {
      window.clearTimeout(initialLoad)
      window.removeEventListener('extrio:auth-required', loadState)
    }
  }, [loadState, staticSite])

  if (staticSite) {
    return null
  }

  if (loadError) {
    return (
      <main className="auth-screen">
        <section className="auth-panel auth-unavailable">
          <AlertCircle />
          <h1>{t('error.unavailableTitle')}</h1>
          <p>{loadError}</p>
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" onClick={loadState}>{t('action.retry', { ns: 'common' })}</Button>
            <Button asChild><a href="/sandbox">{t('sandbox.tryLiveSandbox', { ns: 'common' })}</a></Button>
            <Button asChild variant="ghost"><a href="/landing">{t('sandbox.backToLanding', { ns: 'common' })}</a></Button>
          </div>
        </section>
      </main>
    )
  }
  if (!state) {
    return <main className="auth-screen" aria-label={t('state.connecting')}><LoaderCircle className="auth-loader animate-spin" /></main>
  }
  if (!state.authenticated || !state.user) {
    return <AuthForm state={state} onAuthenticated={setState} />
  }

  async function logout() {
    await api.logout()
    await loadState()
  }

  return <AuthContext.Provider value={{ authEnabled: state.authEnabled, isSandbox: false, user: state.user, logout }}>
    {children}
    {state.authEnabled && <PasswordConfirmation key={state.user.id} />}
  </AuthContext.Provider>
}
