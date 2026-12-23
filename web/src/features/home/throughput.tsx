import { useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { ThroughputPoint } from '@/api/types'

const clock = new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit' })
const date = new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit' })
export const time = (iso: string) => clock.format(new Date(iso))
export const day = (iso: string) => date.format(new Date(iso)).split('/').reverse().join('/')
export const stamp = (iso: string) => day(iso) + ' ' + time(iso)

// Horizontal tangents at each sample keep sparse spikes inside the measured range.
function Line({ values, max, fill = false, tone }: { values: number[], max: number, fill?: boolean, tone?: string }) {
  const id = useId()
  const step = 720 / (values.length - 1)
  const y = (i: number) => 180 - values[i] / max * 180
  const path = values.map((_, i) => {
    const x = i * step
    return i ? `C${x - step * .56} ${y(i - 1)} ${x - step * .44} ${y(i)} ${x} ${y(i)}` : `M0 ${y(0)}`
  }).join(' ')
  return <svg className={tone} aria-hidden="true" viewBox="0 0 720 180" preserveAspectRatio="none">
    {fill && <>
      <defs><linearGradient id={id} x2="0" y2="1"><stop stopColor="currentColor" stopOpacity=".32"/><stop offset="1" stopColor="currentColor" stopOpacity=".025"/></linearGradient></defs>
      <path d={path + ' L720 180 H0 Z'} fill={`url(#${id})`} />
    </>}
    <path d={path} vectorEffect="non-scaling-stroke" stroke="currentColor" strokeWidth={fill ? 2 : 1.6} fill="none" />
  </svg>
}

export function Spark({ values, label }: { values: number[], label: string }) {
  return <span className="spark" title={label} role="img" aria-label={label}>
    <Line values={values} max={Math.max(1, ...values)} fill />
  </span>
}

export function Throughput({ points }: { points: ThroughputPoint[] }) {
  const { t, i18n } = useTranslation('home')
  const [hover, setHover] = useState<number>()
  const peak = Math.max(1, ...points.flatMap(p => [p.records, p.partialRuns, p.failedRuns]))
  const unit = 10 ** Math.floor(Math.log10(peak / 4))
  const tick = Math.max(1, Math.ceil(peak / 4 / unit) * unit)
  const max = tick * 4
  const number = new Intl.NumberFormat(i18n.language, { notation: 'compact', maximumFractionDigits: 1 })
  const hourly = points.length === 24
  return <div role="group" aria-label={t('trend.title')} className="throughput">
    {[0,1,2,3,4].map(i => <div key={i} className="gridline" style={{ bottom: i * 25 + '%' }}><span>{number.format(i * tick)}</span></div>)}
    <Line values={points.map(p => p.records)} max={max} fill />
    {points.some(p => p.partialRuns) && <Line tone="partial" values={points.map(p => p.partialRuns)} max={max} />}
    {points.some(p => p.failedRuns) && <Line tone="failed" values={points.map(p => p.failedRuns)} max={max} />}
    {points.map((p, i) => {
      const label = t('trend.point', { ...p, from: stamp(p.start), to: hourly && day(p.start) === day(p.end) ? time(p.end) : stamp(p.end) })
      const x = i / (points.length - 1)
      return <div key={p.start} role="img" tabIndex={0} aria-label={label} className="sample"
        style={{ left: x * 100 + '%', width: 100 / (points.length - 1) + '%' }}
        onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(undefined)}
        onFocus={() => setHover(i)} onBlur={() => setHover(undefined)}>
        {(!hourly || i % 3 === 0 || i === 23) && <span>{hourly ? time(p.start) : day(p.start)}</span>}
        {(p.records > 0 || hover === i) && <i style={{ bottom: p.records / max * 100 + '%' }} />}
        {p.partialRuns > 0 && <i className="partial" style={{ bottom: p.partialRuns / max * 100 + '%' }}/>}
        {p.failedRuns > 0 && <i className="failed" style={{ bottom: p.failedRuns / max * 100 + '%' }}/>}
        {hover === i && <div role="tooltip" style={{ transform: `translateX(-${x * 100}%)` }}>{label}</div>}
      </div>
    })}
  </div>
}
