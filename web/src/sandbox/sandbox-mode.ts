export const SANDBOX_BASE_PATH = '/sandbox'

let active = false
const listeners = new Set<(value: boolean) => void>()

export function isSandboxPath(pathname: string): boolean {
  return pathname === SANDBOX_BASE_PATH || pathname.startsWith(`${SANDBOX_BASE_PATH}/`)
}

export function isSandboxActive(): boolean {
  return active
}

export function setSandboxActive(next: boolean): void {
  if (active === next) return
  active = next
  for (const listener of listeners) listener(active)
}

export function subscribeSandboxMode(listener: (value: boolean) => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export function enterSandbox(subpath = '', options?: { replace?: boolean }): void {
  const normalized = subpath ? (subpath.startsWith('/') ? subpath : `/${subpath}`) : ''
  const target = `${SANDBOX_BASE_PATH}${normalized}`
  setSandboxActive(true)
  if (typeof window !== 'undefined') {
    if (options?.replace) {
      window.history.replaceState(null, '', target)
    } else {
      window.history.pushState(null, '', target)
    }
    window.dispatchEvent(new CustomEvent('extrio:mode-change', { detail: { sandbox: true, path: target } }))
  }
}

export function exitSandbox(target = '/landing'): void {
  setSandboxActive(false)
  if (typeof window !== 'undefined') {
    window.history.pushState(null, '', target)
    window.dispatchEvent(new CustomEvent('extrio:mode-change', { detail: { sandbox: false, path: target } }))
  }
}
