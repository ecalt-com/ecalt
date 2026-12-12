import { useEffect, useState } from 'react'
import { previewTemplate, type TemplatePreview } from '../../../../lib/eveApi'
import { RecipeView } from '../../../../components/visual/VisualLearningObject'
import { Badge, Btn, ErrorLine, Message, Section, errorText, fieldCls, useAction, type GetToken } from './ui'

// One example per Phase 4 template (the VALID recipes in
// backend/tests/unit/test_eve_templates.py, made a little richer). Each is
// checked by the backend before it is drawn, exactly as a planned visual is.
export const EXAMPLES: Record<string, Record<string, unknown>> = {
  equation_reveal: { title: 'Solve 2x + 3 = 7', steps: [
    { expression: '2x + 3 = 7', explanation: 'Start with the equation' },
    { expression: '2x = 4', explanation: 'Subtract 3 from both sides' },
    { expression: 'x = 2', explanation: 'Divide both sides by 2' }] },
  plot: { title: 'Squares', xLabel: 'x', yLabel: 'y', xRange: [-3, 3], yRange: [0, 9],
    series: [{ id: 'f', label: 'y = x^2', kind: 'function', expression: 'x^2' },
      { id: 'd', label: 'measured', kind: 'points', points: [[0, 0], [1, 1.2], [2, 3.9]] }],
    annotations: [{ x: 2, y: 4, label: '(2, 4)', onSeries: 'f' }] },
  number_line: { title: 'x > -1', min: -5, max: 5, tick: 1, inequality: 'x > -1',
    intervals: [{ start: -1, end: 5, includeStart: false, includeEnd: true }], marks: [{ value: -1, style: 'open' }] },
  scale_compare: { title: 'From a cell to the Earth', unit: 'm', logScale: true, items: [
    { id: 'c', label: 'Human cell', value: 1e-5 }, { id: 'a', label: 'Ant', value: 0.004 },
    { id: 'p', label: 'Person', value: 1.7 }, { id: 'e', label: 'Mount Everest', value: 8849 }, { id: 'w', label: 'Earth', value: 1.27e7 }] },
  trajectory: { title: 'A football kicked at 45°', initialSpeed: 20, launchAngleDeg: 45,
    claimedRange: 40.77, claimedMaxHeight: 10.19, claimedFlightTime: 2.883 },
  cutaway: { title: 'Inside the Earth', subject: 'Earth', thicknessUnit: 'km', layers: [
    { id: 'crust', label: 'Crust', thickness: 35, description: 'The thin rocky shell we live on.' },
    { id: 'mantle', label: 'Mantle', thickness: 2900, description: 'Hot rock that flows very slowly.' },
    { id: 'outer', label: 'Outer core', thickness: 2200, description: 'Liquid iron and nickel; its motion makes Earth’s magnetic field.' },
    { id: 'inner', label: 'Inner core', thickness: 1220, description: 'Solid iron, as hot as the Sun’s surface.' }] },
  map_overlay: { title: 'Capitals of South Asia', bounds: [60, 5, 100, 40], highlightCountries: ['IN', 'NP', 'BD'],
    markers: [{ id: 'd', label: 'New Delhi', lat: 28.61, lon: 77.21 }, { id: 'k', label: 'Kathmandu', lat: 27.72, lon: 85.32 },
      { id: 'h', label: 'Dhaka', lat: 23.81, lon: 90.41 }] },
}

function Card({ pattern, getToken }: { pattern: string; getToken: GetToken }) {
  const [source, setSource] = useState(() => JSON.stringify(EXAMPLES[pattern], null, 2))
  const [preview, setPreview] = useState<TemplatePreview | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [editing, setEditing] = useState(false)
  const { busy, run, message } = useAction(getToken)

  const check = async (text: string) => {
    setError(null)
    let recipe: unknown
    try { recipe = JSON.parse(text) } catch { setError('Not valid JSON'); return }
    try {
      const r = await run('check', (t) => previewTemplate(pattern, recipe, t))
      if (r) setPreview(r)
    } catch (err) { setError(errorText(err)) }
  }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { check(source) }, [])

  return (
    <article className="rounded-xl border border-slate-200 dark:border-slate-700/50 p-4 space-y-3" data-testid={`template-${pattern}`}>
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone="violet">{pattern}</Badge>
        {preview?.motion && preview.motion.kind !== 'none' && <Badge tone="sky">motion: {preview.motion.kind}</Badge>}
        <button type="button" className="ml-auto text-[11px] text-slate-400 hover:text-violet-500" onClick={() => setEditing((e) => !e)}>
          {editing ? 'Hide recipe' : 'Edit recipe'}
        </button>
      </div>
      {preview && <RecipeView rendererType={preview.pattern} recipe={preview.recipe} altText={preview.alt_text} motion={preview.motion} />}
      {preview?.alt_text && (
        <p className="text-[11px] text-slate-500 dark:text-slate-400"><span className="font-semibold">Screen-reader text:</span> <span data-testid="alt-text">{preview.alt_text}</span></p>
      )}
      {editing && (
        <div className="space-y-2">
          <textarea className={`${fieldCls} font-mono h-48`} value={source} onChange={(e) => setSource(e.target.value)} aria-label={`${pattern} recipe JSON`} spellCheck={false} />
          <Btn busy={busy === 'check'} onClick={() => check(source)} testId={`check-${pattern}`}>Check and draw</Btn>
        </div>
      )}
      <Message message={message} />
      <ErrorLine error={error} />
    </article>
  )
}

export function TemplatesPanel({ getToken }: { getToken: GetToken }) {
  return (
    <Section
      testId="eve-templates"
      title="New diagram types"
      subtitle={<>Each example is checked by the server (maths, physics, map bounds) and drawn with the learner renderer. Edit a recipe to try a mistake, e.g. a wrong step in the equation. Learners get these once <code className="font-mono">EVE_TEMPLATES_V2_ENABLED</code> is on.</>}
    >
      <div className="grid gap-4 xl:grid-cols-2">
        {Object.keys(EXAMPLES).map((p) => <Card key={p} pattern={p} getToken={getToken} />)}
      </div>
    </Section>
  )
}
