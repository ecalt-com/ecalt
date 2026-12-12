import type { NumberLineRecipe } from '../../../lib/types'
import { VisualCard, VisualTitle } from '../shared'
import { MathText, fmtNumber } from '../mathText'

const W = 560, H = 96, PAD = 28, Y = 44

// Ticks every `tick`; intervals as a thick bar; closed ends filled, open ends
// hollow; an interval that reaches the line's end gets an arrowhead (continues).
export default function NumberLineRenderer({ recipe }: { recipe: NumberLineRecipe }) {
  const { min, max, tick } = recipe
  const sx = (v: number) => PAD + ((v - min) / (max - min)) * (W - 2 * PAD)
  const ticks: number[] = []
  for (let v = min; v <= max + tick * 1e-9; v += tick) ticks.push(Number(v.toPrecision(12)))
  const tickLabelEvery = ticks.length > 21 ? 2 : 1
  const accent = '#8b5cf6'

  const dot = (v: number, closed: boolean, key: string) => (
    <circle key={key} cx={sx(v)} cy={Y} r={6} fill={closed ? accent : 'var(--surface, #0f172a)'} stroke={accent} strokeWidth={2.5} className={closed ? '' : 'fill-white dark:fill-slate-900'} />
  )

  return (
    <VisualCard>
      <VisualTitle keepCase>{recipe.title}</VisualTitle>
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full max-w-[600px] h-auto text-slate-500 dark:text-slate-400" aria-hidden="true">
        <defs>
          <marker id="nl-arrow" viewBox="0 0 10 10" refX="5" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse">
            <path d="M0,0 L10,5 L0,10 z" fill="currentColor" />
          </marker>
          <marker id="nl-arrow-accent" viewBox="0 0 10 10" refX="5" refY="5" markerWidth="4" markerHeight="4" orient="auto-start-reverse">
            <path d="M0,0 L10,5 L0,10 z" fill={accent} />
          </marker>
        </defs>
        <line x1={PAD - 18} x2={W - PAD + 18} y1={Y} y2={Y} stroke="currentColor" strokeWidth={1.5} markerStart="url(#nl-arrow)" markerEnd="url(#nl-arrow)" />
        {ticks.map((v, i) => (
          <g key={v}>
            <line x1={sx(v)} x2={sx(v)} y1={Y - 6} y2={Y + 6} stroke="currentColor" strokeWidth={1.2} />
            {i % tickLabelEvery === 0 && <text x={sx(v)} y={Y + 22} textAnchor="middle" fontSize={11} fill="currentColor">{fmtNumber(v)}</text>}
          </g>
        ))}
        {(recipe.intervals ?? []).map((iv, i) => {
          const toMin = iv.start <= min, toMax = iv.end >= max
          return (
            <g key={`iv${i}`}>
              <line
                x1={toMin ? PAD - 14 : sx(iv.start)} x2={toMax ? W - PAD + 14 : sx(iv.end)} y1={Y} y2={Y}
                stroke={accent} strokeWidth={6} strokeLinecap="butt" strokeOpacity={0.85}
                markerStart={toMin ? 'url(#nl-arrow-accent)' : undefined} markerEnd={toMax ? 'url(#nl-arrow-accent)' : undefined}
              />
              {!toMin && dot(iv.start, iv.includeStart, `s${i}`)}
              {!toMax && dot(iv.end, iv.includeEnd, `e${i}`)}
              {iv.label && <text x={(sx(Math.max(iv.start, min)) + sx(Math.min(iv.end, max))) / 2} y={Y - 14} textAnchor="middle" fontSize={11} fill={accent} fontWeight={600}>{iv.label}</text>}
            </g>
          )
        })}
        {(recipe.marks ?? []).map((m, i) => (
          <g key={`m${i}`}>
            {dot(m.value, m.style === 'closed', `md${i}`)}
            {m.label && <text x={sx(m.value)} y={Y - 14} textAnchor="middle" fontSize={11} fill="currentColor" fontWeight={600}>{m.label}</text>}
          </g>
        ))}
      </svg>
      {recipe.inequality && (
        <p className="text-sm text-slate-700 dark:text-slate-200 mt-1"><MathText expr={recipe.inequality} className="font-mono" /></p>
      )}
    </VisualCard>
  )
}
