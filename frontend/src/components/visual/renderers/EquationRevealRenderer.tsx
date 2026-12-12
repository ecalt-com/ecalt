import { RotateCcw } from 'lucide-react'
import type { EquationRevealRecipe, VisualMotion } from '../../../lib/types'
import { VisualCard, VisualTitle } from '../shared'
import { MathText } from '../mathText'
import { useReveal } from '../motion'

// One line per step, revealed in turn when motion is `reveal` (all at once
// with reduce-motion). The backend checked every step follows from the last.
export default function EquationRevealRenderer({ recipe, motion }: { recipe: EquationRevealRecipe; motion?: VisualMotion | null }) {
  const { count, canReplay, animating, replay } = useReveal(recipe.steps.length, motion)
  return (
    <VisualCard>
      <div className="flex items-start justify-between gap-2">
        <VisualTitle keepCase>{recipe.title}</VisualTitle>
        {canReplay && !animating && (
          <button type="button" onClick={replay} className="text-[11px] text-slate-400 hover:text-violet-500 flex items-center gap-1">
            <RotateCcw size={11} /> Replay
          </button>
        )}
      </div>
      <ol className="space-y-2">
        {recipe.steps.map((s, i) => (
          <li
            key={i}
            className={`grid grid-cols-[1.5rem_minmax(0,auto)_minmax(0,1fr)] items-baseline gap-x-3 transition-opacity duration-500 ${i < count ? 'opacity-100' : 'opacity-0'}`}
            aria-hidden={i >= count}
          >
            <span className="text-[11px] text-slate-400 tabular-nums">{i + 1}.</span>
            <MathText expr={s.expression} className="font-mono text-base text-slate-800 dark:text-slate-100 whitespace-nowrap" />
            <span className="text-xs text-slate-500 dark:text-slate-400">{s.explanation}</span>
          </li>
        ))}
      </ol>
    </VisualCard>
  )
}
