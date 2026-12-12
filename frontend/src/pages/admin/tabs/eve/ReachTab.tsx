import { useEffect, useState } from 'react'
import clsx from 'clsx'
import { ExternalLink } from 'lucide-react'
import {
  addCalendarEvent, decidePack, getPlatformSpecs, getPublisherStatus, getTrackBPacks, getTrends, publishPack, putPlatformSpec, runTrackB,
  type PlatformSpec, type TrackBPack,
} from '../../../../lib/eveApi'
import { Badge, Btn, ErrorLine, Loading, Message, ReloadButton, Section, cents, fieldCls, useAction, useLoad, when, type GetToken } from './ui'

const PLATFORMS = ['telegram', 'linkedin', 'facebook'] as const
const STATUSES = [
  { id: 'pending_approval', label: 'Waiting for approval' },
  { id: 'approved', label: 'Approved' },
  { id: 'published', label: 'Published' },
  { id: 'rejected', label: 'Rejected' },
  { id: '', label: 'All' },
]

function Countdown({ iso }: { iso: string | null }) {
  const [now, setNow] = useState(Date.now())
  useEffect(() => { const id = setInterval(() => setNow(Date.now()), 60_000); return () => clearInterval(id) }, [])
  if (!iso) return null
  const ms = new Date(iso).getTime() - now
  if (ms <= 0) return <Badge tone="rose">expired</Badge>
  const h = Math.floor(ms / 3_600_000), m = Math.floor((ms % 3_600_000) / 60_000)
  return <Badge tone={h < 6 ? 'amber' : 'slate'}>expires in {h}h {m}m</Badge>
}

function PackCard({ pack, getToken, onChanged }: { pack: TrackBPack; getToken: GetToken; onChanged: () => void }) {
  const variants = pack.variants ?? {}
  const available = PLATFORMS.filter((p) => variants[p])
  const [platforms, setPlatforms] = useState<string[]>(available)
  const [note, setNote] = useState('')
  const [receipts, setReceipts] = useState<Record<string, { status: string; reason?: string; external_url?: string }> | null>(null)
  const { busy, message, run } = useAction(getToken)
  const approvalsSoFar = pack.approvals.filter((a) => a.decision === 'approved').length
  const sensitive = pack.approvals_needed > 1
  const score = typeof pack.score === 'number' ? pack.score : null
  const scoreDetail = pack.score && typeof pack.score === 'object' ? pack.score as Record<string, unknown> : null

  const decide = async (decision: 'approved' | 'rejected') => {
    if (decision === 'rejected' && !note.trim()) { return run('reject', async () => { throw Object.assign(new Error('Add a note saying why'), { status: 0 }) }) }
    const r = await run(decision, (t) => decidePack(pack.id, { decision, platforms: decision === 'approved' ? platforms : undefined, note: note.trim() || undefined }, t),
      (x) => decision === 'rejected' ? 'Rejected' : `Approved (${String((x as Record<string, unknown>).status ?? 'recorded')})`)
    if (r) onChanged()
  }
  const publish = async () => {
    const r = await run('publish', (t) => publishPack(pack.id, t), (x) => `Publish: ${x.status}`)
    if (r) { setReceipts(r.receipts); onChanged() }
  }

  return (
    <article className="rounded-xl border border-slate-200 dark:border-slate-700/50 p-4 space-y-3" data-testid="pack">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={pack.status === 'published' ? 'green' : pack.status === 'rejected' ? 'rose' : pack.status === 'approved' ? 'sky' : 'amber'}>{pack.status.replace(/_/g, ' ')}</Badge>
        {sensitive && <Badge tone="rose">sensitive: needs {pack.approvals_needed} approvers</Badge>}
        {pack.dry_run && <Badge>practice run</Badge>}
        {pack.status === 'pending_approval' && <Countdown iso={pack.expires_at} />}
        <span className="ml-auto text-[11px] text-slate-400">{cents(pack.cost_cents)} · {when(pack.created_at)}</span>
      </div>
      <div>
        <p className="text-sm font-semibold text-slate-800 dark:text-slate-100">{pack.brief?.topic ?? pack.trend_title}</p>
        <p className="text-[11px] text-slate-400">
          Trend: {pack.trend_url ? <a className="underline hover:text-violet-500" href={pack.trend_url} target="_blank" rel="noreferrer noopener">{pack.trend_title}</a> : pack.trend_title} ({pack.trend_source})
          {score != null && <> · score {score.toFixed(2)}</>}
        </p>
        {scoreDetail && <p className="text-[11px] text-slate-400">{Object.entries(scoreDetail).filter(([, v]) => typeof v === 'number').map(([k, v]) => `${k} ${(v as number).toFixed(2)}`).join(' · ')}</p>}
      </div>
      {pack.brief && (
        <div className="text-xs text-slate-600 dark:text-slate-300 space-y-1">
          <p><b>Angle:</b> {pack.brief.angle}</p>
          <p><b>Hook:</b> {pack.brief.hook}</p>
          <ul className="list-disc list-inside space-y-0.5">{pack.brief.key_facts.map((f, i) => (
            <li key={i}>{f.fact} {f.source_url && <a href={f.source_url} target="_blank" rel="noreferrer noopener" className="text-violet-500 inline-flex items-center gap-0.5">source <ExternalLink size={10} /></a>}</li>
          ))}</ul>
        </div>
      )}
      <div className="grid gap-3 md:grid-cols-3">
        {available.map((p) => (
          <div key={p} className="min-w-0">
            <label className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-slate-500 mb-1">
              {pack.status === 'pending_approval' && (
                <input type="checkbox" checked={platforms.includes(p)} onChange={(e) => setPlatforms((cur) => e.target.checked ? [...cur, p] : cur.filter((x) => x !== p))} aria-label={`Post to ${p}`} />
              )}
              {p} <span className="font-normal normal-case text-slate-400">· {variants[p].final.length} chars</span>
            </label>
            <p className="text-xs whitespace-pre-wrap break-words [overflow-wrap:anywhere] rounded-lg bg-slate-50 dark:bg-slate-900/60 text-slate-700 dark:text-slate-200 p-3 max-h-64 overflow-y-auto">{variants[p].final}</p>
          </div>
        ))}
      </div>
      {pack.visual?.url && (
        <div className="flex items-start gap-3">
          <img src={pack.visual.url} alt={pack.brief?.topic ?? 'Pack image'} className="h-24 rounded-lg bg-white object-cover" loading="lazy" />
          <p className="text-[11px] text-slate-400">{[pack.visual.attribution, pack.visual.license].filter(Boolean).join(' · ')}</p>
        </div>
      )}
      {pack.approvals.length > 0 && (
        <p className="text-[11px] text-slate-500">Decisions: {pack.approvals.map((a) => `${a.decision} by ${a.approver.slice(0, 8)}… ${when(a.at)}${a.note ? ` (“${a.note}”)` : ''}`).join('; ')}
          {sensitive && pack.status === 'pending_approval' && ` · ${approvalsSoFar}/${pack.approvals_needed} approvals`}</p>
      )}
      {(pack.receipts.length > 0 || receipts) && (
        <div className="flex flex-wrap gap-2 text-[11px]">
          {(receipts ? Object.entries(receipts).map(([platform, r]) => ({ platform, status: r.status, external_url: r.external_url ?? null, last_error: r.reason ?? null }))
            : pack.receipts).map((r) => (
            <span key={r.platform} className="px-2 py-0.5 rounded-full bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300" data-testid="receipt">
              {r.platform}: <b>{r.status}</b>{r.external_url && <> · <a className="underline" href={r.external_url} target="_blank" rel="noreferrer noopener">link</a></>}{r.last_error ? ` · ${r.last_error}` : ''}
            </span>
          ))}
        </div>
      )}
      <Message message={message} />
      {pack.status === 'pending_approval' && (
        <div className="flex flex-wrap items-center gap-2">
          <input className={clsx(fieldCls, 'flex-1 min-w-[10rem]')} placeholder="Note (needed to reject)" aria-label="Decision note" value={note} onChange={(e) => setNote(e.target.value)} />
          <Btn tone="ok" busy={busy === 'approved'} disabled={platforms.length === 0} onClick={() => decide('approved')} testId="pack-approve">Approve</Btn>
          <Btn tone="danger" busy={busy === 'rejected' || busy === 'reject'} onClick={() => decide('rejected')} testId="pack-reject">Reject</Btn>
        </div>
      )}
      {pack.status === 'approved' && <Btn busy={busy === 'publish'} onClick={publish} testId="pack-publish">Publish now</Btn>}
    </article>
  )
}

function SpecRow({ spec, getToken, onSaved }: { spec: PlatformSpec; getToken: GetToken; onSaved: () => void }) {
  const [s, setS] = useState(spec)
  const { busy, message, run } = useAction(getToken)
  return (
    <div className="grid gap-2 md:grid-cols-[6rem_6rem_6rem_6rem_1fr_auto] items-end py-2 border-t border-slate-100 dark:border-slate-800 first:border-0">
      <p className="text-xs font-semibold text-slate-700 dark:text-slate-200 capitalize self-center">{spec.platform}</p>
      <label className="text-[11px] text-slate-400">Max chars<input className={fieldCls} type="number" min={100} max={5000} value={s.max_chars} onChange={(e) => setS({ ...s, max_chars: Number(e.target.value) })} /></label>
      <label className="text-[11px] text-slate-400">Hashtags<input className={fieldCls} type="number" min={0} max={10} value={s.max_hashtags} onChange={(e) => setS({ ...s, max_hashtags: Number(e.target.value) })} /></label>
      <label className="text-[11px] text-slate-400 flex items-center gap-1.5 pb-1.5"><input type="checkbox" checked={s.allows_links} onChange={(e) => setS({ ...s, allows_links: e.target.checked })} /> Links</label>
      <label className="text-[11px] text-slate-400">AI label<input className={fieldCls} value={s.ai_label} onChange={(e) => setS({ ...s, ai_label: e.target.value })} /></label>
      <div className="flex items-center gap-2">
        <label className="text-[11px] text-slate-400 flex items-center gap-1"><input type="checkbox" checked={s.enabled} onChange={(e) => setS({ ...s, enabled: e.target.checked })} /> On</label>
        <Btn tone="ghost" busy={busy === 'save'} onClick={async () => {
          const r = await run('save', (t) => putPlatformSpec(spec.platform, { max_chars: s.max_chars, max_hashtags: s.max_hashtags, allows_links: s.allows_links, ai_label: s.ai_label, enabled: s.enabled }, t), 'Saved')
          if (r) onSaved()
        }}>Save</Btn>
      </div>
      {message && <div className="md:col-span-6"><Message message={message} /></div>}
    </div>
  )
}

export function ReachTab({ getToken }: { getToken: GetToken }) {
  const [status, setStatus] = useState('pending_approval')
  const packs = useLoad(getToken, (t) => getTrackBPacks(status || null, t), [status])
  const publisher = useLoad(getToken, getPublisherStatus)
  const trends = useLoad(getToken, getTrends)
  const specs = useLoad(getToken, getPlatformSpecs)
  const { busy, message, run } = useAction(getToken)
  const [cal, setCal] = useState({ key: '', title: '', summary: '', date: '' })
  const [showTrends, setShowTrends] = useState(false)

  const specList: PlatformSpec[] = specs.data
    ? Array.isArray(specs.data.specs) ? specs.data.specs : Object.entries(specs.data.specs).map(([platform, v]) => ({ ...v, platform }))
    : []

  return (
    <div className="space-y-5">
      <Section
        testId="reach-publisher"
        title="Reach content (Track B)"
        subtitle="Trending topics become post packs. A person approves every post; sensitive topics need two. Nothing posts outside production."
        actions={<>
          <Btn busy={busy === 'run'} onClick={async () => {
            const r = await run('run', runTrackB, (x) => {
              const o = x as { skipped?: string; ingested?: unknown; packs?: unknown[]; stopped?: string }
              return o.skipped ?? `Run finished: ${o.packs?.length ?? 0} pack(s) drafted${o.stopped ? ` (${o.stopped})` : ''}`
            })
            if (r) { packs.reload(); trends.reload() }
          }} testId="track-b-run">Run now</Btn>
          <ReloadButton onClick={() => { packs.reload(); publisher.reload() }} loading={packs.loading} />
        </>}
      >
        <Message message={message} />
        <div className="flex flex-wrap gap-2">
          {publisher.data ? Object.entries(publisher.data.platforms).map(([p, g]) => (
            <span key={p} className={clsx('text-[11px] px-2.5 py-1 rounded-lg', g.action === 'post' ? 'bg-emerald-50 text-emerald-700 dark:bg-emerald-500/10 dark:text-emerald-300' : 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300')}>
              <b className="capitalize">{p}</b>: {g.action === 'post' ? 'will post' : `${g.action.replace('_', ' ')} (${g.reason})`}
            </span>
          )) : <ErrorLine error={publisher.error} />}
        </div>
      </Section>

      <Section
        testId="reach-packs"
        title="Packs"
        actions={STATUSES.map((s) => (
          <button key={s.id} type="button" onClick={() => setStatus(s.id)} aria-pressed={status === s.id}
            className={clsx('text-xs px-2.5 py-1 rounded-lg', status === s.id ? 'bg-violet-600 text-white' : 'text-slate-500 hover:text-violet-500')}>{s.label}</button>
        ))}
      >
        {packs.loading && !packs.data ? <Loading /> : <ErrorLine error={packs.error} />}
        {packs.data?.packs.length === 0 && <p className="text-xs text-slate-400 py-6 text-center">No packs here.</p>}
        <div className="space-y-4">{packs.data?.packs.map((p) => <PackCard key={p.id} pack={p} getToken={getToken} onChanged={packs.reload} />)}</div>
      </Section>

      <Section
        title="Trends"
        subtitle="Collected topics, their scores and why any were dropped."
        actions={<button type="button" className="text-xs text-slate-500 hover:text-violet-500" onClick={() => setShowTrends((s) => !s)}>{showTrends ? 'Hide' : `Show (${trends.data?.trends.length ?? 0})`}</button>}
      >
        {showTrends && (trends.loading && !trends.data ? <Loading /> : (
          <div className="overflow-x-auto max-h-96 overflow-y-auto">
            <table className="w-full text-xs">
              <thead><tr className="text-left text-slate-400"><th className="font-medium py-1">Title</th><th className="font-medium">Source</th><th className="font-medium text-right">Score</th><th className="font-medium pl-3">Status</th></tr></thead>
              <tbody>{trends.data?.trends.map((t) => (
                <tr key={t.id} className="border-t border-slate-100 dark:border-slate-800 text-slate-600 dark:text-slate-300">
                  <td className="py-1 pr-3">{t.url ? <a href={t.url} target="_blank" rel="noreferrer noopener" className="hover:underline">{t.title}</a> : t.title}</td>
                  <td>{t.source}</td><td className="text-right tabular-nums">{t.score?.toFixed(2) ?? '–'}</td>
                  <td className="pl-3">{t.status}{t.drop_reason ? <span className="text-slate-400"> · {t.drop_reason}</span> : ''}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        ))}
      </Section>

      <Section title="Calendar" subtitle="Known dates (exam results, anniversaries) the pipeline should consider.">
        <form className="grid gap-2 md:grid-cols-[1fr_1.5fr_2fr_9rem_auto]" onSubmit={async (e) => {
          e.preventDefault()
          const r = await run('cal', (t) => addCalendarEvent({ key: cal.key.trim(), title: cal.title.trim(), summary: cal.summary.trim(), date: cal.date }, t), 'Calendar event added')
          if (r) setCal({ key: '', title: '', summary: '', date: '' })
        }}>
          <input className={fieldCls} aria-label="Event key" placeholder="key, e.g. cbse-results" value={cal.key} onChange={(e) => setCal({ ...cal, key: e.target.value.toLowerCase() })} />
          <input className={fieldCls} aria-label="Event title" placeholder="Title" value={cal.title} onChange={(e) => setCal({ ...cal, title: e.target.value })} />
          <input className={fieldCls} aria-label="Event summary" placeholder="Summary (optional)" value={cal.summary} onChange={(e) => setCal({ ...cal, summary: e.target.value })} />
          <input className={fieldCls} aria-label="Event date" type="date" value={cal.date} onChange={(e) => setCal({ ...cal, date: e.target.value })} />
          <Btn type="submit" tone="ghost" busy={busy === 'cal'} disabled={!/^[a-z0-9][a-z0-9_.-]{1,59}$/.test(cal.key) || cal.title.trim().length < 3 || !cal.date}>Add</Btn>
        </form>
      </Section>

      <Section title="Platform rules" subtitle="Length, hashtags, links and the AI label added to every post.">
        {specs.loading && !specs.data ? <Loading /> : <ErrorLine error={specs.error} />}
        {specList.map((s) => <SpecRow key={s.platform} spec={s} getToken={getToken} onSaved={specs.reload} />)}
      </Section>
    </div>
  )
}
