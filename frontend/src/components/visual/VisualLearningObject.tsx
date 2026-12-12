import { Suspense, lazy, useEffect, useRef, useState } from 'react'
import type { ComponentType } from 'react'
import { Flag, Loader2 } from 'lucide-react'
import type { StepVisualResponse, VisualMotion, VisualRecipe, VisualRendererType } from '../../lib/types'
import { emitVisualEvent } from './telemetry'
import ReportVisual from './ReportVisual'

import ProcessFlowRenderer from './renderers/ProcessFlowRenderer'
import CycleRenderer from './renderers/CycleRenderer'
import CauseEffectRenderer from './renderers/CauseEffectRenderer'
import ComparisonRenderer from './renderers/ComparisonRenderer'
import TimelineRenderer from './renderers/TimelineRenderer'
import HierarchyRenderer from './renderers/HierarchyRenderer'
import PartToWholeRenderer from './renderers/PartToWholeRenderer'
import BeforeAfterRenderer from './renderers/BeforeAfterRenderer'
import QuantityComparisonRenderer from './renderers/QuantityComparisonRenderer'
import ProgressiveSequenceRenderer from './renderers/ProgressiveSequenceRenderer'
import ImageRenderer from './renderers/ImageRenderer'
import EquationRevealRenderer from './renderers/EquationRevealRenderer'
import PlotRenderer from './renderers/PlotRenderer'
import NumberLineRenderer from './renderers/NumberLineRenderer'
import ScaleCompareRenderer from './renderers/ScaleCompareRenderer'
import TrajectoryRenderer from './renderers/TrajectoryRenderer'
import CutawayRenderer from './renderers/CutawayRenderer'

// The map pulls in ~110 KB of country shapes: its own chunk, loaded only when
// a map visual appears.
const MapOverlayRenderer = lazy(() => import('./renderers/MapOverlayRenderer'))

type RendererProps = {
  recipe: any
  motion?: VisualMotion | null
  onInteraction?: (data: Record<string, unknown>) => void
  onComplete?: () => void
}

// Keyed by backend renderer_type (spec section 25). Deliberately a plain
// object, not a switch — adding a pattern later is a one-line registration,
// and an unregistered type (forward-compat with a server-side pattern this
// build hasn't shipped a renderer for yet) falls through to "render nothing"
// below rather than throwing.
const registry: Partial<Record<VisualRendererType, ComponentType<RendererProps>>> = {
  process_flow: ProcessFlowRenderer,
  cycle: CycleRenderer,
  cause_effect: CauseEffectRenderer,
  comparison: ComparisonRenderer,
  timeline: TimelineRenderer,
  hierarchy: HierarchyRenderer,
  part_to_whole: PartToWholeRenderer,
  before_after: BeforeAfterRenderer,
  quantity_comparison: QuantityComparisonRenderer,
  progressive_sequence: ProgressiveSequenceRenderer,
  // EVE Phase 4 templates
  equation_reveal: EquationRevealRenderer,
  plot: PlotRenderer,
  number_line: NumberLineRenderer,
  scale_compare: ScaleCompareRenderer,
  trajectory: TrajectoryRenderer,
  cutaway: CutawayRenderer,
  map_overlay: MapOverlayRenderer,
}

// Renderers with their own controls (buttons, tappable layers). Their root is
// a labelled figure, not role="img", which would hide those controls from
// screen readers.
const INTERACTIVE = new Set<VisualRendererType>(['progressive_sequence', 'equation_reveal', 'trajectory', 'cutaway'])

export function isRegisteredRenderer(type: string | undefined | null): boolean {
  return !!type && type in registry
}

/** Draws a recipe with its renderer, wrapped with the alt text. Used by the
 *  learner view below and by the admin template gallery and review queue. */
export function RecipeView({ rendererType, recipe, altText, motion, onInteraction, onComplete }: {
  rendererType: VisualRendererType
  recipe: Record<string, unknown>
  altText?: string | null
  motion?: VisualMotion | null
  onInteraction?: (data: Record<string, unknown>) => void
  onComplete?: () => void
}) {
  const Renderer = registry[rendererType]
  if (!Renderer) return null
  const interactive = INTERACTIVE.has(rendererType)
  return (
    <div
      data-testid="visual-root"
      data-renderer={rendererType}
      role={altText ? (interactive ? 'figure' : 'img') : undefined}
      aria-label={altText || undefined}
    >
      <Suspense fallback={<div className="h-40 flex items-center justify-center text-slate-400"><Loader2 size={16} className="animate-spin" /></div>}>
        <Renderer recipe={recipe as unknown as VisualRecipe} motion={motion} onInteraction={onInteraction} onComplete={onComplete} />
      </Suspense>
    </div>
  )
}

interface Props {
  journeyId: string
  stepId: string
  stepVisual: StepVisualResponse
  getToken: () => Promise<string | null>
  /** Signed-in learners (and child profiles) can report a visual. */
  canReport?: boolean
}

// Never executes anything from `recipe` as code/HTML — it's typed data only
// (labels, ids, roles), rendered as text content by the registered
// components above. No dangerouslySetInnerHTML anywhere in this pipeline,
// unlike the mermaid/SVG diagram path in StepDiagram.tsx.
//
// Two shapes of "ready" (see backend visual_orchestrator_service):
//  - native pattern:  renderer_type + recipe set        -> pattern registry
//  - retrieved/generated image: asset_url set instead   -> ImageRenderer
export default function VisualLearningObject({ journeyId, stepId, stepVisual, getToken, canReport = false }: Props) {
  const impressionSent = useRef(false)
  const [takenDown, setTakenDown] = useState(false)
  const vloId = stepVisual.vlo_id
  const isNativePattern = !!stepVisual.renderer_type && !!stepVisual.recipe
  const isAsset = !!stepVisual.asset_url
  const ready = stepVisual.status === 'ready' && !!vloId && (isNativePattern || isAsset)

  useEffect(() => {
    if (!ready || impressionSent.current || !vloId) return
    impressionSent.current = true
    emitVisualEvent(journeyId, stepId, vloId, 'visual_impression', getToken, {
      renderer_type: stepVisual.renderer_type ?? stepVisual.modality,
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ready, vloId])

  if (!ready || !vloId) return null
  if (!isAsset && !isRegisteredRenderer(stepVisual.renderer_type)) return null // forward-compat

  if (takenDown) {
    return (
      <p className="flex items-center gap-2 text-xs text-slate-500 dark:text-slate-400 rounded-xl border border-dashed border-slate-200 dark:border-slate-700/50 px-4 py-3">
        <Flag size={12} /> Thanks, we've taken it down while we check it.
      </p>
    )
  }

  const onInteraction = (data: Record<string, unknown>) =>
    emitVisualEvent(journeyId, stepId, vloId, 'visual_interaction', getToken, data)
  const onComplete = () =>
    emitVisualEvent(journeyId, stepId, vloId, 'visual_completed', getToken, {})

  return (
    <div>
      {isAsset ? (
        <div data-testid="visual-root" data-renderer="image">
          <ImageRenderer stepVisual={stepVisual} />
        </div>
      ) : (
        <RecipeView
          rendererType={stepVisual.renderer_type!}
          recipe={stepVisual.recipe!}
          altText={stepVisual.alt_text}
          motion={stepVisual.motion}
          onInteraction={onInteraction}
          onComplete={onComplete}
        />
      )}
      {canReport && (
        <ReportVisual
          journeyId={journeyId}
          stepId={stepId}
          vloId={vloId}
          getToken={getToken}
          onTakenDown={() => setTakenDown(true)}
        />
      )}
    </div>
  )
}
