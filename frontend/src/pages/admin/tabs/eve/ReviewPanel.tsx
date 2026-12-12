import { useState } from 'react'
import clsx from 'clsx'
import { decideQa, getQaQueue, getQaStats, type QaEvent, type QaItem, type QueueStatus, type QaStats } from '../../../../lib/eveApi'
import { RecipeView } from '../../../../components/visual/VisualLearningObject'
import { Badge, Btn, ErrorLine, Loading, Message, ReloadButton, Section, fieldCls, useAction, useLoad, when, type GetToken } from './ui'

const FILTERS: { id: QueueStatus; label: string; help: string }[] = [
  { id: 'needs_review', label: 'Needs review', help: 'Held back from learners until someone decides' },
  { id: 'sample', label: 'Spot checks', help: 'Already live; approving closes the check' },
  { id: 'rejected', label: 'Rejected', help: 'Never shown' },
]

const REPORT_REASONS: Record<string, string> = {
  wrong: 'This is wrong', confusing: 'This is confusing', inappropriate: "This isn't appropriate", broken: "It doesn't load", other: 'Something else',
}

function EventDetail({ e }: { e: QaEvent }) {
  const d = (e.detail ?? {}) as Record<string, unknown>
  const unsupported = Array.isArray(d.unsupported) ? (d.unsupported as unknown[]) : null
  const flags = Array.isArray(d.flags) ? (d.flags as unknown[]) : null
  const scores = d.scores && typeof d.scores === 'object' ? Object.entries(d.scores as Record<string, number>).filter(([, v]) => v > 0.01) : null
  return (
    <div className="text-[11px] text-slate-500 dark:text-slate-400 space-y-0.5">
      {unsupported && unsupported.length > 0 && <p>Unsupported: {unsupported.map(String).join('; ')}</p>}
      {flags && flags.length > 0 && <p>Vision flags: {flags.map(String).join(', ')}</p>}
      {typeof d.notes === 'string' && d.notes && <p>Notes: {d.notes}</p>}
      {scores && scores.length > 0 && <p>Moderation: {scores.map(([k, v]) => `${k} ${v.toFixed(2)}`).join(', ')}</p>}
      {typeof d.reason === 'string' && <p>{REPORT_REASONS[d.reason] ?? d.reason}{typeof d.note === 'string' && d.note ? `: “${d.note}”` : ''}</p>}
    </div>
  )
}

function QueueItem({ item, onDecide, busy }: { item: QaItem; onDecide: (decision: 'approved' | 'rejected', reason: string) => void; busy: boolean }) {
  const [reason, setReason] = useState('')
  const events = item.events ?? []
  const failed = events.filter((e) => e.stage !== 'report' && e.passed === false)
  const reports = events.filter((e) => e.stage === 'report')
  return (
    <article className="rounded-xl border border-slate-200 dark:border-slate-700/50 p-4 space-y-3" data-testid="qa-item" data-vlo={item.vlo_id}>
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone="violet">{item.renderer_type ?? item.modality}</Badge>
        <span className="text-xs font-medium text-slate-700 dark:text-slate-200">{item.concept_key}</span>
        {item.grade_band && <span className="text-[11px] text-slate-400">{item.grade_band}</span>}
        {item.qa_verdict && <Badge tone={item.qa_verdict === 'rejected' ? 'rose' : 'amber'}>{item.qa_verdict}</Badge>}
        {reports.length > 0 && <Badge tone="rose">{reports.length} learner report{reports.length > 1 ? 's' : ''}</Badge>}
        <span className="ml-auto text-[11px] text-slate-400">used by {item.used_by?.length ?? 0} step(s)</span>
      </div>
      <div className="max-w-2xl">
        {item.renderer_type && item.recipe ? (
          <RecipeView rendererType={item.renderer_type} recipe={item.recipe} />
        ) : item.asset_url ? (
          <div>
            <img src={item.asset_url} alt={item.concept_key} className="max-h-72 rounded-lg bg-white" />
            <p className="text-[11px] text-slate-400 mt-1">{[item.attribution, item.license_type, item.source_name].filter(Boolean).join(' · ')}</p>
          </div>
        ) : <p className="text-xs text-slate-400">No preview</p>}
      </div>
      {failed.length > 0 && (
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-400 mb-1">Failed checks</p>
          <ul className="space-y-1.5">
            {failed.map((e, i) => (
              <li key={i}>
                <p className="text-xs text-slate-700 dark:text-slate-200">
                  {e.gate ?? e.stage} {e.hard ? <Badge tone="rose">hard</Badge> : null} {e.score != null && <span className="text-slate-400">score {e.score.toFixed(2)}</span>}
                </p>
                <EventDetail e={e} />
              </li>
            ))}
          </ul>
        </div>
      )}
      {reports.length > 0 && (
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-400 mb-1">Learner reports</p>
          <ul className="space-y-1">{reports.map((e, i) => <li key={i}><EventDetail e={e} /><p className="text-[10px] text-slate-400">{when(e.created_at)}</p></li>)}</ul>
        </div>
      )}
      <div className="flex flex-wrap items-center gap-2 pt-1">
        <input className={clsx(fieldCls, 'flex-1 min-w-[10rem]')} placeholder="Reason (optional)" aria-label="Decision reason" value={reason} onChange={(e) => setReason(e.target.value)} />
        <Btn tone="ok" busy={busy} onClick={() => onDecide('approved', reason)} testId="qa-approve">Approve</Btn>
        <Btn tone="danger" busy={busy} onClick={() => onDecide('rejected', reason)} testId="qa-reject">Reject</Btn>
      </div>
    </article>
  )
}

export function ReviewPanel({ getToken }: { getToken: GetToken }) {
  const [filter, setFilter] = useState<QueueStatus>('needs_review')
  const queue = useLoad(getToken, (t) => getQaQueue(filter, t), [filter])
  const stats = useLoad<QaStats>(getToken, (t) => getQaStats(t, 30))
  const { busy, message, run } = useAction(getToken)

  const decide = async (item: QaItem, decision: 'approved' | 'rejected', reason: string) => {
    const r = await run(item.vlo_id, (t) => decideQa(item.vlo_id, decision, reason.trim() || null, t),
      decision === 'approved' ? 'Approved: learners can see it now.' : 'Rejected: it stays hidden.')
    if (r) { queue.setData((d) => d ? { ...d, items: d.items.filter((x) => x.vlo_id !== item.vlo_id) } : d); stats.reload() }
  }

  const s = stats.data
  return (
    <div className="space-y-5">
      <Section title="QA agreement (last 30 days)" subtitle="How often the automatic checks agreed with a human. Target: 90% before a content type is promoted.">
        {s ? (
          <div className="flex flex-wrap gap-8 text-xs text-slate-600 dark:text-slate-300">
            <div>
              <p className={clsx('text-2xl font-bold tabular-nums', s.agreement_pct == null ? 'text-slate-400' : s.agreement_pct >= 90 ? 'text-emerald-600 dark:text-emerald-400' : 'text-amber-600 dark:text-amber-400')}>
                {s.agreement_pct == null ? '–' : `${s.agreement_pct}%`}
              </p>
              <p className="text-[11px] text-slate-400">{s.agreement_pct == null ? 'no human decisions yet' : `over ${s.human_decisions} decisions`}</p>
            </div>
            <div>
              <p className="text-[11px] text-slate-400 mb-1">Verdicts</p>
              <div className="flex flex-wrap gap-1.5">{Object.entries(s.verdicts).map(([k, v]) => <span key={k} className="px-2 py-0.5 rounded-full bg-slate-100 dark:bg-slate-800">{k} <b>{v}</b></span>)}</div>
            </div>
            <div><p className="text-[11px] text-slate-400 mb-1">Learner reports</p><p className="text-lg font-semibold tabular-nums">{s.reports}</p></div>
          </div>
        ) : stats.loading ? <Loading /> : <ErrorLine error={stats.error} />}
      </Section>

      <Section
        testId="eve-review"
        title="Review queue"
        subtitle={FILTERS.find((f) => f.id === filter)?.help}
        actions={<>
          {FILTERS.map((f) => (
            <button key={f.id} type="button" onClick={() => setFilter(f.id)} aria-pressed={filter === f.id}
              className={clsx('text-xs px-2.5 py-1 rounded-lg', filter === f.id ? 'bg-violet-600 text-white' : 'text-slate-500 hover:text-violet-500')}>
              {f.label}
            </button>
          ))}
          <ReloadButton onClick={queue.reload} loading={queue.loading} />
        </>}
      >
        <Message message={message} />
        {queue.loading && !queue.data ? <Loading /> : <ErrorLine error={queue.error} />}
        {queue.data && queue.data.items.length === 0 && <p className="text-xs text-slate-400 py-6 text-center">Nothing here.</p>}
        <div className="space-y-4">
          {queue.data?.items.map((item) => (
            <QueueItem key={item.vlo_id} item={item} busy={busy === item.vlo_id} onDecide={(d, r) => decide(item, d, r)} />
          ))}
        </div>
      </Section>
    </div>
  )
}
