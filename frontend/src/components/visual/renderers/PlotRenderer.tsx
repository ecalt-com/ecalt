import type { PlotRecipe } from '../../../lib/types'
import { VisualCard, VisualTitle } from '../shared'
import { compileFunctionOfX, fmtNumber } from '../mathText'
import { niceTicks } from '../motion'

const W = 520, H = 320, M = { l: 48, r: 16, t: 12, b: 40 }
const COLORS = ['#8b5cf6', '#06b6d4', '#f59e0b', '#10b981']
const SAMPLES = 200

// SVG axes; function series sampled at ~200 points with the same grammar the
// backend checked; points as dots. A null yRange fits the data.
export default function PlotRenderer({ recipe }: { recipe: PlotRecipe }) {
  const [x0, x1] = recipe.xRange
  const sampled = recipe.series.map((s) => {
    if (s.kind === 'points') return { s, pts: (s.points ?? []).map(([x, y]) => [x, y] as [number, number]) }
    const f = s.expression ? compileFunctionOfX(s.expression) : null
    const pts: [number, number][] = []
    for (let i = 0; i <= SAMPLES; i++) {
      const x = x0 + ((x1 - x0) * i) / SAMPLES
      const y = f ? f(x) : NaN
      pts.push([x, y])
    }
    return { s, pts }
  })

  let [y0, y1] = recipe.yRange ?? [Infinity, -Infinity]
  if (!recipe.yRange) {
    for (const { pts } of sampled) for (const [, y] of pts) if (Number.isFinite(y)) { y0 = Math.min(y0, y); y1 = Math.max(y1, y) }
    for (const a of recipe.annotations ?? []) { y0 = Math.min(y0, a.y); y1 = Math.max(y1, a.y) }
    if (!Number.isFinite(y0)) { y0 = -1; y1 = 1 }
    const pad = (y1 - y0 || 1) * 0.08
    y0 -= pad; y1 += pad
  }

  const sx = (x: number) => M.l + ((x - x0) / (x1 - x0)) * (W - M.l - M.r)
  const sy = (y: number) => H - M.b - ((y - y0) / (y1 - y0)) * (H - M.t - M.b)
  const inY = (y: number) => Number.isFinite(y) && y >= y0 - (y1 - y0) * 0.5 && y <= y1 + (y1 - y0) * 0.5

  const pathFor = (pts: [number, number][]) => {
    let d = '', pen = false
    for (const [x, y] of pts) {
      if (!inY(y)) { pen = false; continue }
      d += `${pen ? 'L' : 'M'}${sx(x).toFixed(1)},${sy(y).toFixed(1)}`
      pen = true
    }
    return d
  }

  const xt = niceTicks(x0, x1), yt = niceTicks(y0, y1, 5)
  const zeroX = x0 <= 0 && x1 >= 0 ? sx(0) : null
  const zeroY = y0 <= 0 && y1 >= 0 ? sy(0) : null

  return (
    <VisualCard>
      <VisualTitle keepCase>{recipe.title}</VisualTitle>
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full max-w-[560px] h-auto text-slate-400 dark:text-slate-500" aria-hidden="true">
        <defs><clipPath id="plot-area"><rect x={M.l} y={M.t} width={W - M.l - M.r} height={H - M.t - M.b} /></clipPath></defs>
        {yt.map((v) => (
          <g key={`y${v}`}>
            <line x1={M.l} x2={W - M.r} y1={sy(v)} y2={sy(v)} stroke="currentColor" strokeOpacity={0.15} />
            <text x={M.l - 6} y={sy(v) + 3} textAnchor="end" fontSize={10} fill="currentColor">{fmtNumber(v)}</text>
          </g>
        ))}
        {xt.map((v) => (
          <g key={`x${v}`}>
            <line y1={M.t} y2={H - M.b} x1={sx(v)} x2={sx(v)} stroke="currentColor" strokeOpacity={0.15} />
            <text x={sx(v)} y={H - M.b + 14} textAnchor="middle" fontSize={10} fill="currentColor">{fmtNumber(v)}</text>
          </g>
        ))}
        {zeroY !== null && <line x1={M.l} x2={W - M.r} y1={zeroY} y2={zeroY} stroke="currentColor" strokeOpacity={0.6} />}
        {zeroX !== null && <line y1={M.t} y2={H - M.b} x1={zeroX} x2={zeroX} stroke="currentColor" strokeOpacity={0.6} />}
        <rect x={M.l} y={M.t} width={W - M.l - M.r} height={H - M.t - M.b} fill="none" stroke="currentColor" strokeOpacity={0.4} />
        <g clipPath="url(#plot-area)">
          {sampled.map(({ s, pts }, i) => s.kind === 'function'
            ? <path key={s.id} d={pathFor(pts)} fill="none" stroke={COLORS[i % 4]} strokeWidth={2.2} />
            : pts.map(([x, y], j) => <circle key={`${s.id}${j}`} cx={sx(x)} cy={sy(y)} r={3.5} fill={COLORS[i % 4]} />))}
          {(recipe.annotations ?? []).map((a, i) => (
            <g key={`a${i}`}>
              <circle cx={sx(a.x)} cy={sy(a.y)} r={4.5} fill="none" stroke="#f43f5e" strokeWidth={2} />
              <text x={sx(a.x) + 7} y={sy(a.y) - 7} fontSize={11} fill="#f43f5e" fontWeight={600}>{a.label}</text>
            </g>
          ))}
        </g>
        <text x={(M.l + W - M.r) / 2} y={H - 6} textAnchor="middle" fontSize={11} fill="currentColor">{recipe.xLabel}</text>
        <text x={12} y={(M.t + H - M.b) / 2} textAnchor="middle" fontSize={11} fill="currentColor" transform={`rotate(-90 12 ${(M.t + H - M.b) / 2})`}>{recipe.yLabel}</text>
      </svg>
      <ul className="flex flex-wrap gap-x-4 gap-y-1 mt-2">
        {recipe.series.map((s, i) => (
          <li key={s.id} className="flex items-center gap-1.5 text-xs text-slate-600 dark:text-slate-300">
            <span className={s.kind === 'function' ? 'w-4 h-0.5 rounded' : 'w-2 h-2 rounded-full'} style={{ background: COLORS[i % 4] }} />
            {s.label}
          </li>
        ))}
      </ul>
    </VisualCard>
  )
}
