import type { ScaleCompareRecipe } from '../../../lib/types'
import { VisualCard, VisualTitle } from '../shared'
import { fmtNumber } from '../mathText'

// Bars sized by value. With logScale each bar's length follows log10(value) on
// an axis of whole powers of ten, and the card says "log scale" plainly, so a
// cell and a planet can share one picture without misleading anyone.
export default function ScaleCompareRenderer({ recipe }: { recipe: ScaleCompareRecipe }) {
  const values = recipe.items.map((i) => i.value)
  const vmax = Math.max(...values), vmin = Math.min(...values)
  const lo = recipe.logScale ? Math.floor(Math.log10(vmin)) - 1 : 0
  const hi = recipe.logScale ? Math.ceil(Math.log10(vmax)) : vmax
  const share = (v: number) => recipe.logScale ? (Math.log10(v) - lo) / (hi - lo) : v / vmax
  const decades = recipe.logScale ? Array.from({ length: hi - lo + 1 }, (_, k) => lo + k) : []
  const decadeStep = Math.max(1, Math.ceil(decades.length / 7))

  return (
    <VisualCard>
      <div className="flex items-start justify-between gap-2">
        <VisualTitle keepCase>{recipe.title}</VisualTitle>
        {recipe.logScale && (
          <span className="shrink-0 whitespace-nowrap text-[10px] font-semibold px-2 py-0.5 rounded-full border border-amber-300 text-amber-700 bg-amber-50 dark:border-amber-500/30 dark:text-amber-300 dark:bg-amber-500/10" title="Each mark on the axis is 10 times the one before">
            Log scale (×10 per mark)
          </span>
        )}
      </div>
      <div className="space-y-2.5">
        {recipe.items.map((it) => (
          <div key={it.id} className="grid grid-cols-[minmax(4.5rem,8rem)_minmax(0,1fr)] items-center gap-3">
            <span className="text-xs font-medium text-slate-700 dark:text-slate-200 truncate" title={it.label}>{it.label}</span>
            <div className="flex items-center gap-2 min-w-0">
              <div className="h-4 rounded-md bg-gradient-to-r from-violet-500 to-cyan-400" style={{ width: `${Math.max(2, share(it.value) * 78)}%` }} />
              <span className="text-[11px] tabular-nums text-slate-500 dark:text-slate-400 whitespace-nowrap">{fmtNumber(it.value)} {recipe.unit}</span>
            </div>
          </div>
        ))}
      </div>
      {recipe.logScale && (
        <div className="grid grid-cols-[minmax(4.5rem,8rem)_minmax(0,1fr)] gap-3 mt-2">
          <span />
          <div className="relative h-4" style={{ width: '78%' }}>
            {decades.map((d, k) => k % decadeStep === 0 && (
              <span key={d} className="absolute -translate-x-1/2 text-[9px] text-slate-400 tabular-nums" style={{ left: `${((d - lo) / (hi - lo)) * 100}%` }}>
                10<sup>{d}</sup>
              </span>
            ))}
          </div>
        </div>
      )}
    </VisualCard>
  )
}
