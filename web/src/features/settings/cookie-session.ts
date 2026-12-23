import type { AccessInjection } from '@/api/types'

// Return metadata only. Never retain values in React state or error messages.
export function cookieKeys(raw: string, expected?: AccessInjection) {
  const names = new Set<string>()
  const text = raw.replace(/^Cookie:/i, '')
  let length = 0
  for (const pair of text.split(text.includes('\n') ? '\n' : ';')) {
    const separator = pair.indexOf('=')
    const name = pair.slice(0, separator).replace(/^ +/, '')
    const value = pair.slice(separator + 1)
    if (separator < 1 || !/^[a-zA-Z0-9_-]{1,100}$/.test(name) || names.has(name) || names.size === 30) return null
    if (!/^[ -~]+$/.test(value) || value.startsWith(' ') || value.includes(';')) return null
    length += name.length + 1 + value.trimEnd().length + (names.size ? 2 : 0)
    if (length > 16384) return null
    names.add(name)
  }
  if (expected) {
    const keys = 'name' in expected ? [expected.name] : expected.cookieNames
    if (names.size !== keys.length || keys.some(key => !names.has(key))) return null
  }
  return [...names]
}
