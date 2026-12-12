export type StepType = 'concept' | 'practice' | 'challenge' | 'explore'
export type AgeGroup = 'kids' | 'teens' | 'adults' | 'all'
export type Difficulty = 'beginner' | 'intermediate' | 'advanced'

export interface JourneyStep {
  id: string
  title: string
  description: string
  type: StepType
  estimated_minutes: number
  completed: boolean
  content?: string
  // School courses: set when the teacher changed this step after the student
  // finished it (from GET /progress `updated_step_ids`).
  updated?: boolean
  content_updated_at?: string
}

export type MarketplaceStatus = 'private' | 'pending_review' | 'published' | 'rejected'

export interface Journey {
  id: string
  language?: string  // ISO 639-1; absent or 'en' for English
  question: string
  title: string
  description: string
  age_group: AgeGroup
  difficulty: Difficulty
  estimated_hours: number
  steps: JourneyStep[]
  tags: string[]
  icon: string
  hero_image_url?: string | null
  created_at: string
  marketplace_status: MarketplaceStatus
  popularity_score: number
  like_count: number
  forked_from_id?: string | null
  is_owner: boolean
  // For a school student viewing an assigned course: whether the teacher left
  // the in-course tutor on. null/undefined for everyone else.
  tutor_enabled?: boolean | null
}

export type LearnerPurpose = 'research_paper' | 'professional_growth' | 'personal_curiosity' | 'teaching_others' | 'fun'
export type TopicExpertise = 'beginner' | 'intermediate' | 'advanced' | 'expert'

export interface ExploreRequest {
  question: string
  age_group?: AgeGroup
  level?: string
  learner_purpose?: LearnerPurpose
  topic_expertise?: TopicExpertise
  refinement_context?: string
}

export interface JourneysResponse {
  journeys: Journey[]
  total: number
}

// ── Spark (free tier) ─────────────────────────────────────────────────────────

export interface MissionStep {
  title: string
  type: StepType
  minutes: number
}

export interface Mission {
  id: string
  title: string
  tagline: string
  category: string
  difficulty: Difficulty
  estimated_minutes: number
  icon: string
  steps: MissionStep[]
}

export interface SparkRequest {
  question: string
  session_id: string
}

export interface SparkResponse {
  answer: string
  mission: Mission
  sparks_used: number
  sparks_remaining: number
}

// ── Session ───────────────────────────────────────────────────────────────────

export interface SessionStatus {
  session_id: string
  sparks_used: number
  sparks_remaining: number
  limit: number
}

// ── Quiz ─────────────────────────────────────────────────────────────────────

export interface QuizQuestion {
  quiz_id: string
  concept: string
  difficulty: 'surface' | 'exploratory' | 'deep' | 'research'
  intro_phrase: string
  question: string
  hint_available: number
}

export interface QuizSet {
  quiz_set_id: string
  questions: QuizQuestion[]
  pass_threshold: number
}

export interface QuizHint {
  hint_num: number
  hint_text: string
  hints_remaining: number
}

export type QuizVerdict = 'excellent' | 'on_track' | 'off_track'

export interface QuizResult {
  verdict: QuizVerdict
  is_correct: boolean
  user_answer: string
  correct_answer: string
  explanation: string
  feedback: string
  missed: string | null
  hints_used: number
  concept: string
  difficulty: string
}

// ── Visual Intelligence ──────────────────────────────────────────────────────
// Mirrors backend/app/models/visual_schemas.py / visual_recipe_schemas.py.
// See backend/plans/visual-intelligence/frontend-changes.md for the contract.

export type VisualStrategy =
  | 'NONE' | 'REUSE_VLO' | 'NATIVE_RENDER' | 'RETRIEVE_LICENSED_ASSET'
  | 'GENERATE_IMAGE' | 'GENERATE_VIDEO' | 'TEXT_ONLY'

export type VisualRendererType =
  | 'process_flow' | 'cycle' | 'cause_effect' | 'comparison' | 'timeline'
  | 'hierarchy' | 'part_to_whole' | 'before_after' | 'quantity_comparison' | 'progressive_sequence'
  // EVE Phase 4 templates (backend flag EVE_TEMPLATES_V2_ENABLED)
  | 'equation_reveal' | 'plot' | 'number_line' | 'scale_compare' | 'trajectory' | 'cutaway' | 'map_overlay'

export interface StepVisualResponse {
  journey_id: string
  step_id: string
  status: 'pending' | 'unavailable' | 'ready'
  strategy?: VisualStrategy
  vlo_id?: string
  modality?: string
  renderer_type?: VisualRendererType
  recipe?: Record<string, unknown>
  pedagogical_role?: string
  // Set instead of renderer_type/recipe for retrieved/generated-image VLOs
  // (modality 'retrieved_image' | 'generated_image').
  asset_url?: string
  asset_type?: string
  attribution?: string
  license_type?: string
  // EVE Phase 4: screen-reader description for every ready visual, and a
  // motion hint whose reduced-motion variant is always the static final frame.
  alt_text?: string | null
  motion?: VisualMotion | null
}

export interface VisualMotion {
  kind: 'pan_zoom' | 'reveal' | 'trace' | 'none'
  duration_ms?: number
  step_ms?: number
  reduced: 'static'
}

export type VisualReportReason = 'wrong' | 'confusing' | 'inappropriate' | 'broken' | 'other'

export interface VisualConnection { from: string; to: string }

export interface ProcessFlowRecipe {
  pattern: 'process_flow'
  title: string
  nodes: { id: string; label: string; role: 'input' | 'process' | 'output' }[]
  connections: VisualConnection[]
  progressiveReveal: boolean
}

export interface CycleRecipe {
  pattern: 'cycle'
  title: string
  nodes: { id: string; label: string }[]
  connections: VisualConnection[]
  progressiveReveal: boolean
  looping: boolean
}

export interface CauseEffectRecipe {
  pattern: 'cause_effect'
  title: string
  nodes: { id: string; label: string; role: 'cause' | 'mechanism' | 'effect' }[]
  connections: VisualConnection[]
}

export interface ComparisonRecipe {
  pattern: 'comparison'
  title: string
  columns: { id: string; label: string; items: string[] }[]
}

export interface TimelineRecipe {
  pattern: 'timeline'
  title: string
  events: { id: string; label: string; when: string }[]
  progressiveReveal: boolean
}

export interface HierarchyRecipe {
  pattern: 'hierarchy'
  title: string
  nodes: { id: string; label: string; parentId: string | null }[]
}

export interface PartToWholeRecipe {
  pattern: 'part_to_whole'
  title: string
  whole: string
  parts: { id: string; label: string; description?: string | null }[]
}

export interface BeforeAfterRecipe {
  pattern: 'before_after'
  title: string
  before: { label: string; description: string }
  after: { label: string; description: string }
}

export interface QuantityComparisonRecipe {
  pattern: 'quantity_comparison'
  title: string
  items: { id: string; label: string; value: number; unit?: string | null }[]
}

export interface ProgressiveSequenceRecipe {
  pattern: 'progressive_sequence'
  title: string
  steps: { id: string; label: string; content: string }[]
  autoPlay: boolean
}

// ── EVE Phase 4 recipes (validated server-side: maths, physics, bounds) ──────

export interface EquationRevealRecipe {
  pattern: 'equation_reveal'
  title: string
  steps: { expression: string; explanation: string }[]
}

export interface PlotRecipe {
  pattern: 'plot'
  title: string
  xLabel: string
  yLabel: string
  xRange: [number, number]
  yRange?: [number, number] | null
  series: { id: string; label: string; kind: 'function' | 'points'; expression?: string | null; points?: [number, number][] }[]
  annotations?: { x: number; y: number; label: string; onSeries?: string | null }[]
}

export interface NumberLineRecipe {
  pattern: 'number_line'
  title: string
  min: number
  max: number
  tick: number
  marks?: { value: number; label?: string | null; style: 'closed' | 'open' }[]
  intervals?: { start: number; end: number; includeStart: boolean; includeEnd: boolean; label?: string | null }[]
  inequality?: string | null
}

export interface ScaleCompareRecipe {
  pattern: 'scale_compare'
  title: string
  unit: string
  items: { id: string; label: string; value: number }[]
  logScale: boolean
}

export interface TrajectoryRecipe {
  pattern: 'trajectory'
  title: string
  initialSpeed: number
  launchAngleDeg: number
  launchHeight?: number
  gravity?: number
  claimedRange?: number | null
  claimedMaxHeight?: number | null
  claimedFlightTime?: number | null
}

export interface CutawayRecipe {
  pattern: 'cutaway'
  title: string
  subject: string
  layers: { id: string; label: string; description?: string | null; thickness?: number | null }[]
  thicknessUnit?: string | null
}

export interface MapOverlayRecipe {
  pattern: 'map_overlay'
  title: string
  bounds: [number, number, number, number]
  highlightCountries?: string[]
  markers?: { id: string; label: string; lat: number; lon: number }[]
}

export type VisualRecipe =
  | ProcessFlowRecipe | CycleRecipe | CauseEffectRecipe | ComparisonRecipe | TimelineRecipe
  | HierarchyRecipe | PartToWholeRecipe | BeforeAfterRecipe | QuantityComparisonRecipe | ProgressiveSequenceRecipe
  | EquationRevealRecipe | PlotRecipe | NumberLineRecipe | ScaleCompareRecipe | TrajectoryRecipe
  | CutawayRecipe | MapOverlayRecipe

export type VisualEventType =
  | 'visual_impression' | 'visual_started' | 'visual_completed'
  | 'visual_replayed' | 'visual_skipped' | 'visual_interaction' | 'visual_error'

// ── Mind Signature ────────────────────────────────────────────────────────────

export interface CapabilityIndicators {
  conceptual_depth: number
  cross_domain_reach: number
  applied_reasoning: number
  emerging_frontiers: number
}

// ── Passport ──────────────────────────────────────────────────────────────────

export interface CapabilityEntry {
  missionId: string
  missionTitle: string
  icon: string
  category: string
  completedAt: string
}
