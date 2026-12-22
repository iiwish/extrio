export function publishedTimeLabel(value: string, missingLabel: string) {
  return value === '字段缺失' ? missingLabel : value
}

export function runTimestamp(run: { startedAtIso?: string; startedAt: string }, locale: string) {
  if (!run.startedAtIso) return run.startedAt
  const date = new Date(run.startedAtIso)
  if (Number.isNaN(date.getTime())) return run.startedAt
  return new Intl.DateTimeFormat(locale === 'en' ? 'en-GB' : 'zh-CN', { year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', hour12:false }).format(date)
}

// Legacy HTML starts with a recognizable element and includes its closing tag.
// A literal <script> or an address in angle brackets is ordinary notice text.
function looksLikeHtml(content: string) {
  if (/^\s*<!doctype\s+html\s*>/i.test(content)) return true
  if (/^\s*<(script|style)(?:\s[^>]*)?>[\s\S]*?<\/\1\s*>\s*(?:<|$)/i.test(content)) return true
  return /^\s*<(html|body|main|article|section|form|div|p|h[1-6]|ul|ol|li|table|tr|td|th|pre|blockquote|span|b|strong|em|a)(?:\s[^>]*)?>[\s\S]*?<\/\1\s*>/i.test(content)
}

export function boundedPreview(text: string, limit: number) {
  if (text.length <= limit) return text
  // Limit the work even for historical full-length diffs, without splitting surrogate pairs.
  const points = Array.from(text.slice(0, limit * 2 + 1))
  return points.length > limit ? points.slice(0, limit).join('') + '…' : text
}

export function contentPreview(content: string) {
  const prefix = content.slice(0, 2048)
  const sample = content.length > prefix.length ? prefix + content.slice(-128) : prefix
  const text = looksLikeHtml(sample) ? htmlText(prefix) : prefix
  return boundedPreview(text.replace(/\s+/g, ' ').trim(), 120)
}

export function readableContent(content: string) {
  if (!looksLikeHtml(content)) return { text: content, isHtml: false }
  return { text: htmlText(content), isHtml: true }
}

function htmlText(content: string) {
  // Parse inertly and render only text. Never insert source DOM or load its embedded resources.
  const template = document.createElement('template')
  template.innerHTML = content
  const fragment = template.content
  fragment.querySelectorAll('script,style,template,noscript,iframe,object,embed,svg,nav,header,footer,aside,button,input,select,textarea,option,datalist,[hidden],[aria-hidden="true"]').forEach(node => node.remove())
  fragment.querySelectorAll<HTMLElement>('[style]').forEach(node => {
    if (node.style.display === 'none' || node.style.visibility === 'hidden') node.remove()
  })
  fragment.querySelectorAll('br,p,div,h1,h2,h3,h4,h5,h6,li,tr,section,article').forEach(node => node.append(document.createTextNode('\n')))
  fragment.querySelectorAll('td,th').forEach(node => node.append(document.createTextNode('\t')))
  return (fragment.textContent ?? '').split('\n').map(line => line.trim()).filter(Boolean).join('\n')
}
