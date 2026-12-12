import { useState } from 'react'
import clsx from 'clsx'
import type { CutawayRecipe, VisualMotion } from '../../../lib/types'
import { VisualCard, VisualTitle } from '../shared'
import { fmtNumber } from '../mathText'
import { useReveal } from '../motion'

const FILLS = ['#a78bfa', '#818cf8', '#f59e0b', '#f97316', '#ef4444', '#facc15', '#22d3ee', '#34d399']
const R = 120

// Concentric rings, outermost first. Drawn to scale only when every layer has
// a thickness (then a thin crust really is thin); otherwise equal bands with
// any known thickness in the label. Tap a layer (or its row) for details.
export default function CutawayRenderer({ recipe, motion, onInteraction }: {
  recipe: CutawayRecipe; motion?: VisualMotion | null; onInteraction?: (d: Record<string, unknown>) => void
}) {
  const layers = recipe.layers
  const toScale = layers.every((l) => l.thickness != null)
  const total = toScale ? layers.reduce((s, l) => s + (l.thickness as number), 0) : layers.length
  const [selected, setSelected] = useState<string | null>(null)
  const { count } = useReveal(layers.length, motion)

  // Outer radius of each layer: everything from it inwards.
  const radii = layers.map((_, i) => {
    const inner = layers.slice(i)
    const amount = toScale ? inner.reduce((s, l) => s + (l.thickness as number), 0) : inner.length
    return (amount / total) * R
  })
  const pick = (id: string) => { setSelected((s) => (s === id ? null : id)); onInteraction?.({ layer: id }) }
  const current = layers.find((l) => l.id === selected)

  return (
    <VisualCard>
      <VisualTitle keepCase>{recipe.title}</VisualTitle>
      <div className="flex flex-col sm:flex-row gap-4 items-center sm:items-start">
        <svg viewBox={`0 0 ${2 * R + 8} ${2 * R + 8}`} className="w-48 h-48 shrink-0" aria-hidden="true">
          {layers.map((l, i) => i < count && (
            <circle
              key={l.id} cx={R + 4} cy={R + 4} r={Math.max(radii[i], 1.5)}
              fill={FILLS[i % FILLS.length]} fillOpacity={selected && selected !== l.id ? 0.35 : 0.9}
              stroke="#0f172a" strokeOpacity={0.35} strokeWidth={1}
              className="cursor-pointer transition-[fill-opacity] duration-300" onClick={() => pick(l.id)}
            />
          ))}
        </svg>
        <div className="flex-1 min-w-0 w-full">
          <p className="text-[11px] text-slate-400 mb-1.5">
            {recipe.subject}, outside to centre · {toScale ? 'drawn to scale' : 'not to scale'}
          </p>
          <ul className="space-y-1">
            {layers.map((l, i) => (
              <li key={l.id}>
                <button
                  type="button" onClick={() => pick(l.id)} aria-expanded={selected === l.id}
                  className={clsx('w-full flex items-center gap-2 text-left text-xs rounded-lg px-2 py-1.5 transition-colors',
                    selected === l.id ? 'bg-violet-50 dark:bg-violet-500/10' : 'hover:bg-slate-50 dark:hover:bg-slate-800/50')}
                >
                  <span className="w-3 h-3 rounded-sm shrink-0" style={{ background: FILLS[i % FILLS.length] }} />
                  <span className="font-medium text-slate-700 dark:text-slate-200">{l.label}</span>
                  {toScale && radii[i] - (radii[i + 1] ?? 0) < R * 0.02 && (
                    <span className="text-[10px] text-slate-400">(too thin to see at this scale)</span>
                  )}
                  {l.thickness != null && (
                    <span className="ml-auto text-slate-400 tabular-nums">{fmtNumber(l.thickness)} {recipe.thicknessUnit}</span>
                  )}
                </button>
              </li>
            ))}
          </ul>
          {current?.description && (
            <p className="mt-2 text-xs text-slate-600 dark:text-slate-300 bg-slate-50 dark:bg-slate-800/50 rounded-lg px-3 py-2">{current.description}</p>
          )}
        </div>
      </div>
    </VisualCard>
  )
}
