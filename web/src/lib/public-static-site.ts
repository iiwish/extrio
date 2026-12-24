export function isPublicStaticSite(
  value: string | boolean | undefined = import.meta.env.VITE_PUBLIC_STATIC_SITE,
): boolean {
  if (typeof value === 'boolean') return value
  const normalized = value?.trim().toLowerCase()
  return normalized === 'true' || normalized === '1'
}
