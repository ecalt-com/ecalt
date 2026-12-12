import { RotateCcw } from 'lucide-react'
import type { TrajectoryRecipe, VisualMotion } from '../../../lib/types'
import { VisualCard, VisualTitle } from '../shared'
import { fmtNumber } from '../mathText'
import { useTrace } from '../motion'

const W = 560, H = 280, M = { l: 40, r: 20, t: 24, b: 34 }

// x = v·cosθ·t, y = h + v·sinθ·t − g·t²/2 until it lands. Same physics the
// backend checked the lesson's claimed numbers against.
export function trajectoryNumbers(r: TrajectoryRecipe) {
  const g = r.gravity ?? 9.81, h = r.launchHeight ?? 0
  const a = (r.launchAngleDeg * Math.PI) / 180
  const vx = r.initialSpeed * Math.cos(a), vy = r.initialSpeed * Math.sin(a)
  const flightTime = (vy + Math.sqrt(vy * vy + 2 * g * h)) / g
  const peakT = vy / g
  return { g, h, vx, vy, flightTime, range: vx * flightTime, maxHeight: h + (vy * vy) / (2 * g), peakX: vx * peakT }
}

export default function TrajectoryRenderer({ recipe, motion }: { recipe: TrajectoryRecipe; motion?: VisualMotion | null }) {
  const n = trajectoryNumbers(recipe)
  const { progress, canReplay, replay } = useTrace(motion)
  // One scale for both axes so the arc's shape is true.
  const k = Math.min((W - M.l - M.r) / (n.range * 1.08), (H - M.t - M.b) / (n.maxHeight * 1.15))
  const sx = (x: number) => M.l + x * k
  const sy = (y: number) => H - M.b - y * k
  const at = (t: number) => [n.vx * t, n.h + n.vy * t - (n.g * t * t) / 2] as const

  const N = 120
  let d = ''
  for (let i = 0; i <= N; i++) {
    const [x, y] = at((n.flightTime * i) / N)
    d += `${i ? 'L' : 'M'}${sx(x).toFixed(1)},${sy(Math.max(0, y)).toFixed(1)}`
  }
  const [bx, by] = at(n.flightTime * progress)
  const done = progress >= 1

  return (
    <VisualCard>
      <div className="flex items-start justify-between gap-2">
        <VisualTitle keepCase>{recipe.title}</VisualTitle>
        {canReplay && done && (
          <button type="button" onClick={replay} className="text-[11px] text-slate-400 hover:text-violet-500 flex items-center gap-1">
            <RotateCcw size={11} /> Replay
          </button>
        )}
      </div>
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full max-w-[600px] h-auto text-slate-400 dark:text-slate-500" aria-hidden="true">
        <line x1={M.l - 10} x2={W - M.r} y1={sy(0)} y2={sy(0)} stroke="currentColor" strokeWidth={1.5} />
        {n.h > 0 && <rect x={sx(0) - 14} y={sy(n.h)} width={14} height={n.h * k} fill="currentColor" fillOpacity={0.25} />}
        <path d={d} fill="none" stroke="#8b5cf6" strokeWidth={2.2} strokeDasharray="5 4" strokeOpacity={done ? 0.9 : 0.35} />
        <line x1={sx(n.peakX)} x2={sx(n.peakX)} y1={sy(n.maxHeight)} y2={sy(0)} stroke="currentColor" strokeDasharray="2 3" strokeOpacity={0.6} />
        <circle cx={sx(n.peakX)} cy={sy(n.maxHeight)} r={4} fill="#06b6d4" />
        <text x={sx(n.peakX)} y={sy(n.maxHeight) - 9} textAnchor="middle" fontSize={11} fill="#06b6d4" fontWeight={600}>peak {fmtNumber(n.maxHeight)} m</text>
        <circle cx={sx(n.range)} cy={sy(0)} r={4} fill="#f59e0b" />
        <text x={sx(n.range)} y={sy(0) + 18} textAnchor="end" fontSize={11} fill="#f59e0b" fontWeight={600}>lands at {fmtNumber(n.range)} m</text>
        <circle cx={sx(bx)} cy={sy(Math.max(0, by))} r={6} fill="#f43f5e" />
        <text x={sx(0) + 6} y={sy(n.h) - 8} fontSize={10} fill="currentColor">{fmtNumber(recipe.initialSpeed)} m/s at {fmtNumber(recipe.launchAngleDeg)}°</text>
      </svg>
      <p className="text-xs text-slate-500 dark:text-slate-400 mt-1">
        Flight time {fmtNumber(n.flightTime)} s · range {fmtNumber(n.range)} m · highest point {fmtNumber(n.maxHeight)} m (g = {fmtNumber(n.g)} m/s², no air resistance)
      </p>
    </VisualCard>
  )
}
