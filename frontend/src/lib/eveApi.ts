// EVE admin API (backend app/api/v1/endpoints/admin_eve.py, plans/eve-visual-engine).
// Every call is admin-only; a non-admin gets 403. Money is in cents.
import { request } from './api'
import type { VisualMotion, VisualRendererType } from './types'

const BASE = '/api/v1/admin/eve'
const get = <T>(path: string, token: string) => request<T>(`${BASE}${path}`, undefined, token)
const send = <T>(method: string, path: string, body: unknown, token: string) =>
  request<T>(`${BASE}${path}`, { method, body: body === undefined ? undefined : JSON.stringify(body) }, token)

// ── Phase 1: budget and kill switches ───────────────────────────────────────

export interface EveBudget {
  enabled: boolean
  day: string
  config: Record<string, number>
  monthly_revenue_cents: number
  monthly_caps_cents: Record<string, number>
  tracks: Record<string, { month_spent_before_today_cents: number; daily_caps_cents: Record<string, number> }>
  ledger_today: { track: string; tier: string; spent_cents: number; calls: number }[]
  kill_switches: { scope: string; tripped: boolean; reason: string | null; updated_by: string | null; updated_at: string | null }[]
  breakers_open: string[]
  global: { spend_cents: number; revenue_mtd_cents: number; ratio_pct: number | null; alarm_pct: number; breach: boolean }
}

export const getEveBudget = (token: string) => get<EveBudget>('/budget', token)
export const setEveConfig = (key: string, value: number, token: string) =>
  send<{ key: string; value: number }>('PUT', `/config/${encodeURIComponent(key)}`, { value }, token)
export const setKillSwitch = (scope: string, tripped: boolean, reason: string | null, token: string) =>
  send<{ scope: string; tripped: boolean }>('PUT', `/kill-switches/${encodeURIComponent(scope)}`, { tripped, reason }, token)
export const getProvenance = (assetId: string, token: string) =>
  get<Record<string, unknown>>(`/provenance/${encodeURIComponent(assetId)}`, token)

// ── Phase 2: QA review queue ────────────────────────────────────────────────

export type QueueStatus = 'needs_review' | 'sample' | 'rejected'

export interface QaEvent {
  stage: 'auto' | 'human' | 'report' | 'sample'
  gate: string | null
  passed: boolean | null
  hard: boolean | null
  score: number | null
  verdict: string | null
  detail: Record<string, unknown> | null
  actor: string | null
  created_at: string
}

export interface QaItem {
  vlo_id: string
  concept_key: string
  grade_band: string | null
  modality: string
  renderer_type: VisualRendererType | null
  recipe: Record<string, unknown> | null
  asset_url: string | null
  attribution: string | null
  license_type: string | null
  source_name: string | null
  qa_verdict: string | null
  used_by: { journey_id: string; step_id: string }[] | null
  events: QaEvent[] | null
}

export interface QaStats {
  days: number
  verdicts: Record<string, number>
  human_decisions: number
  agreement_pct: number | null
  reports: number
}

export const getQaQueue = (status: QueueStatus, token: string) =>
  get<{ status: QueueStatus; items: QaItem[] }>(`/qa/queue?status=${status}&limit=50`, token)
export const decideQa = (vloId: string, decision: 'approved' | 'rejected', reason: string | null, token: string) =>
  send<{ vlo_id: string; qa_verdict: string; status: string }>('POST', `/qa/${encodeURIComponent(vloId)}/decision`, { decision, reason }, token)
export const getQaStats = (token: string, days = 30) => get<QaStats>(`/qa/stats?days=${days}`, token)

// ── Phase 3: routing ────────────────────────────────────────────────────────

export interface RoutingStats {
  days: number
  plans: number
  by_strategy: Record<string, number>
  served_by_tier: Record<string, number>
  served: number
  t0_t1_share_pct: number | null
}

export const getRoutingStats = (token: string, days = 30) => get<RoutingStats>(`/routing/stats?days=${days}`, token)

// ── Phase 4: template preview ───────────────────────────────────────────────

export interface TemplatePreview {
  pattern: VisualRendererType
  recipe: Record<string, unknown>
  alt_text: string | null
  motion: VisualMotion | null
}

export const previewTemplate = (pattern: string, recipe: unknown, token: string) =>
  send<TemplatePreview>('POST', '/templates/preview', { pattern, recipe }, token)

// ── Phase 5: freshness and atoms ────────────────────────────────────────────

export interface FreshnessSource { id: string; kind: 'wikipedia' | 'rss'; ref: string; enabled: boolean; last_changed_at: string | null }
export interface FreshnessTopic {
  topic_key: string
  title: string
  enabled: boolean
  atoms_pilot: boolean
  facts: number
  dependants: number
  sources: FreshnessSource[]
}
export interface FreshnessFact { fact_key: string; statement: string; value: string; terms: string[] | null; epoch: number }
export interface FreshnessChange { key: string; old: string; new: string; statement: string }
export interface FreshnessRunResult {
  sources: number
  unchanged: number
  changed: number
  unreachable: number
  budget_closed: number
  extraction_failed: number
  error: number
  vlos_invalidated: number
  cost_cents: number
  results: { source: string; topic: string; status: string; facts_changed?: number; facts_added?: number; changes?: FreshnessChange[] }[]
  skipped?: string
}
export interface FreshnessReport {
  days: number
  rows: { topic_key: string; run_date: string; sources_checked: number; sources_changed: number; facts_changed: number; facts_added: number; vlos_invalidated: number; atoms_generated: number; cost_cents: number }[]
  by_topic: Record<string, { days: number; cost_cents: number; vlos_invalidated: number }>
  atoms: { estimate_cents_per_concept: number; topics: { topic_key: string; sets: number; avg_cents: number; total_cents: number; estimate_cents: number; ratio_to_estimate: number | null }[] }
}
export interface AtomSummary { atom_key: string; concept_key: string; level: string; lang: string; epoch: number; model: string | null; cost_cents: number; created_at: string }
export interface AtomPayload {
  analogies: { text: string; maps_to: string }[]
  misconceptions: { belief: string; correction: string }[]
  questions: { question: string; options: string[]; answer_index: number; explanation: string }[]
}
export interface AtomSet extends Partial<AtomSummary> { topic_key: string; payload: AtomPayload; cached: boolean }

export const getFreshnessTopics = (token: string) => get<{ topics: FreshnessTopic[] }>('/freshness/topics', token)
export const upsertFreshnessTopic = (key: string, body: { title: string; enabled: boolean; atoms_pilot: boolean }, token: string) =>
  send('PUT', `/freshness/topics/${encodeURIComponent(key)}`, body, token)
export const addFreshnessSource = (key: string, body: { kind: 'wikipedia' | 'rss'; ref: string }, token: string) =>
  send('POST', `/freshness/topics/${encodeURIComponent(key)}/sources`, body, token)
export const getFreshnessFacts = (key: string, token: string) =>
  get<{ topic_key: string; facts: FreshnessFact[] }>(`/freshness/topics/${encodeURIComponent(key)}/facts`, token)
export const runFreshness = (key: string | null, token: string) =>
  send<FreshnessRunResult>('POST', `/freshness/refresh${key ? `?topic_key=${encodeURIComponent(key)}` : ''}`, undefined, token)
export const getFreshnessReport = (token: string, days = 30) => get<FreshnessReport>(`/freshness/report?days=${days}`, token)
export const generateAtoms = (body: { topic_key: string; concept_key: string; level?: string; lang?: string }, token: string) =>
  send<AtomSet>('POST', '/atoms', body, token)
export const listAtoms = (key: string, token: string) =>
  get<{ topic_key: string; atoms: AtomSummary[] }>(`/atoms?topic_key=${encodeURIComponent(key)}`, token)

// ── Phase 6: Track B (reach content) ────────────────────────────────────────

export interface TrackBVariant { text: string; hashtags: string[]; link: string; final: string }
export interface TrackBPack {
  id: string
  status: string
  sensitivity: string
  approvals_needed: number
  brief: { topic: string; angle: string; hook: string; key_facts: { fact: string; source_url: string }[]; call_to_action: string } | null
  variants: Record<string, TrackBVariant> | null
  visual: { url: string; attribution: string | null; license: string | null } | null
  deep_link: string | null
  journey_id: string | null
  cost_cents: number
  dry_run: boolean
  created_at: string
  expires_at: string | null
  decided_at: string | null
  trend_title: string | null
  trend_source: string | null
  trend_url: string | null
  score: Record<string, unknown> | number | null
  approvals: { approver: string; decision: string; platforms: string[] | null; note: string | null; at: string }[]
  receipts: { platform: string; status: string; attempts: number; external_url: string | null; last_error: string | null }[]
}
export interface TrendItem {
  id: string; source: string; title: string; url: string | null; metric: number | null
  published_at: string | null; fetched_at: string; cluster_key: string | null; score: number | null
  score_detail: Record<string, unknown> | null; status: string; drop_reason: string | null
}
export interface PlatformSpec { platform: string; max_chars: number; max_hashtags: number; allows_links: boolean; image_aspect?: string | null; ai_label: string; enabled: boolean }

export const getTrackBPacks = (status: string | null, token: string) =>
  get<{ packs: TrackBPack[] }>(`/track-b/packs${status ? `?status=${encodeURIComponent(status)}` : ''}`, token)
export const decidePack = (id: string, body: { decision: 'approved' | 'rejected'; platforms?: string[]; note?: string }, token: string) =>
  send<Record<string, unknown>>('POST', `/track-b/packs/${encodeURIComponent(id)}/decision`, body, token)
export const publishPack = (id: string, token: string) =>
  send<{ pack_id: string; status: string; receipts: Record<string, { status: string; reason?: string; external_url?: string }> }>('POST', `/track-b/packs/${encodeURIComponent(id)}/publish`, undefined, token)
export const getPublisherStatus = (token: string) =>
  get<{ platforms: Record<string, { action: string; reason: string }> }>('/track-b/publisher', token)
export const getTrends = (token: string) => get<{ trends: TrendItem[] }>('/track-b/trends?limit=100', token)
export const addCalendarEvent = (body: { key: string; title: string; summary: string; date: string }, token: string) =>
  send('POST', '/track-b/calendar', body, token)
export const runTrackB = (token: string) => send<Record<string, unknown>>('POST', '/track-b/run', undefined, token)
export const getPlatformSpecs = (token: string) => get<{ specs: PlatformSpec[] | Record<string, PlatformSpec> }>('/track-b/platform-specs', token)
export const putPlatformSpec = (platform: string, body: Omit<PlatformSpec, 'platform' | 'image_aspect'>, token: string) =>
  send('PUT', `/track-b/platform-specs/${encodeURIComponent(platform)}`, body, token)
