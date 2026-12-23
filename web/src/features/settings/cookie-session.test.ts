import { expect, it } from 'vitest'
import { cookieKeys } from './cookie-session'

it('preserves case and order, handles padding, and validates legacy rotation', () => {
  expect(cookieKeys('Cookie: sid=a==; SID=b')).toEqual(['sid', 'SID'])
  expect(cookieKeys('sid=a\ntoken=b')).toEqual(['sid', 'token'])
  expect(cookieKeys('sid=a', { location: 'cookie', name: 'sid' })).toEqual(['sid'])
  expect(cookieKeys('sid=a', { location: 'cookie', cookieNames: ['sid', 'token'] })).toBeNull()
})

it.each(['sid=', 'sid= abc', 'bad.key=a', 'a=a; a=b', 'a=中', 'a=x\r\nb=y', 'a=x\0', 'a=a; b=b\nc=c',
  'a=' + 'x'.repeat(16383), Array.from({ length: 31 }, (_, i) => 'k' + i + '=x').join(';')])('rejects invalid cookie set %#', raw => {
  expect(cookieKeys(raw)).toBeNull()
})
