import { useState } from 'react'
import clsx from 'clsx'
import { ChevronDown, ChevronRight } from 'lucide-react'
import {
  addFreshnessSource, generateAtoms, getFreshnessFacts, getFreshnessReport, getFreshnessTopics, listAtoms, runFreshness,
  upsertFreshnessTopic, type AtomSet, type AtomSummary, type FreshnessFact, type FreshnessReport, type FreshnessRunResult, type FreshnessTopic,
} from '../../../../lib/eveApi'
import { Badge, Btn, ErrorLine, Loading, Message, ReloadButton, Section, cents, fieldCls, useAction, useLoad, when, type GetToken } from './ui'

const KEY_RE = /^[a-z0-9][a-z0-9_.-]{1,59}$/

function AtomView({ set }: { set: AtomSet }) {
  const p = set.payload
  return (
    <div className="space-y-3 text-xs" data-testid="atom-set">
      <p className="text-[11px] text-slate-400">{set.concept_key} · {set.level} · {set.cached ? 'cached (free)' : `new, ${cents(set.cost_cents)}`}</p>
      <div>
        <p className="font-semibold text-slate-700 dark:text-slate-200 mb-1">Analogies</p>
        <ul className="space-y-1">{p.analogies.map((a, i) => <li key={i} className="text-slate-600 dark:text-slate-300">{a.text} <span className="text-slate-400">→ {a.maps_to}</span></li>)}</ul>
      </div>
      <div>
        <p className="font-semibold text-slate-700 dark:text-slate-200 mb-1">Misconceptions</p>
        <ul className="space-y-1">{p.misconceptions.map((m, i) => (
          <li key={i}><span className="line-through decoration-rose-400/70 text-slate-500">{m.belief}</span> <span className="text-emerald-700 dark:text-emerald-300">{m.correction}</span></li>
        ))}</ul>
      </div>
      <div>
        <p className="font-semibold text-slate-700 dark:text-slate-200 mb-1">Questions</p>
        <ol className="space-y-2 list-decimal list-inside">{p.questions.map((q, i) => (
          <li key={i} className="text-slate-700 dark:text-slate-200">{q.question}
            <ul className="ml-5 mt-0.5 space-y-0.5">{q.options.map((o, j) => (
              <li key={j} className={clsx(j === q.answer_index ? 'text-emerald-700 dark:text-emerald-300 font-medium' : 'text-slate-500')}>{j === q.answer_index ? '✓ ' : '· '}{o}</li>
            ))}</ul>
            <p className="ml-5 text-[11px] text-slate-400">{q.explanation}</p>
          </li>
        ))}</ol>
      </div>
    </div>
  )
}

function TopicRow({ topic, getToken, onChanged }: { topic: FreshnessTopic; getToken: GetToken; onChanged: () => void }) {
  const [open, setOpen] = useState(false)
  const [facts, setFacts] = useState<FreshnessFact[] | null>(null)
  const [atoms, setAtoms] = useState<AtomSummary[] | null>(null)
  const [atomSet, setAtomSet] = useState<AtomSet | null>(null)
  const [runResult, setRunResult] = useState<FreshnessRunResult | null>(null)
  const [source, setSource] = useState<{ kind: 'wikipedia' | 'rss'; ref: string }>({ kind: 'wikipedia', ref: '' })
  const [concept, setConcept] = useState('')
  const { busy, message, run } = useAction(getToken)

  const expand = async () => {
    const next = !open
    setOpen(next)
    if (next) {
      const f = await run('facts', (t) => getFreshnessFacts(topic.topic_key, t))
      if (f) setFacts(f.facts)
      if (topic.atoms_pilot) { const a = await run('atoms', (t) => listAtoms(topic.topic_key, t)); if (a) setAtoms(a.atoms) }
    }
  }
  const refresh = async () => {
    const r = await run('run', (t) => runFreshness(topic.topic_key, t), (x) => x.skipped ? x.skipped : `Checked ${x.sources} source(s): ${x.changed} changed, ${x.unchanged} unchanged, ${x.unreachable} unreachable · ${x.vlos_invalidated} visual(s) taken down · ${cents(x.cost_cents)}`)
    if (r) { setRunResult(r); const f = await run('facts', (t) => getFreshnessFacts(topic.topic_key, t)); if (f) setFacts(f.facts); onChanged() }
  }

  return (
    <>
      <tr className="border-t border-slate-100 dark:border-slate-800 text-slate-600 dark:text-slate-300 align-top" data-testid={`topic-${topic.topic_key}`}>
        <td className="py-2">
          <button type="button" onClick={expand} className="inline-flex items-center gap-1 font-mono text-slate-700 dark:text-slate-200" aria-expanded={open}>
            {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}{topic.topic_key}
          </button>
        </td>
        <td>{topic.title}</td>
        <td>{topic.enabled ? <Badge tone="green">on</Badge> : <Badge>off</Badge>} {topic.atoms_pilot && <Badge tone="violet">atoms</Badge>}</td>
        <td className="tabular-nums text-right">{topic.facts}</td>
        <td className="tabular-nums text-right">{topic.dependants}</td>
        <td className="text-[11px]">{topic.sources.map((s) => <div key={s.id}>{s.kind}: {s.ref} <span className="text-slate-400">· changed {when(s.last_changed_at)}</span></div>)}</td>
      </tr>
      {open && (
        <tr><td colSpan={6} className="pb-4">
          <div className="rounded-xl bg-slate-50 dark:bg-slate-900/50 p-4 space-y-4">
            <Message message={message} />
            <div className="flex flex-wrap gap-2 items-center">
              <Btn busy={busy === 'run'} onClick={refresh} testId="run-freshness">Run now</Btn>
              <Btn tone="ghost" busy={busy === 'toggle'} onClick={async () => {
                const r = await run('toggle', (t) => upsertFreshnessTopic(topic.topic_key, { title: topic.title, enabled: topic.enabled, atoms_pilot: !topic.atoms_pilot }, t), 'Saved')
                if (r) onChanged()
              }}>{topic.atoms_pilot ? 'Remove from atoms pilot' : 'Add to atoms pilot'}</Btn>
              <Btn tone="ghost" busy={busy === 'enable'} onClick={async () => {
                const r = await run('enable', (t) => upsertFreshnessTopic(topic.topic_key, { title: topic.title, enabled: !topic.enabled, atoms_pilot: topic.atoms_pilot }, t), 'Saved')
                if (r) onChanged()
              }}>{topic.enabled ? 'Pause topic' : 'Enable topic'}</Btn>
            </div>
            {runResult?.results.some((r) => r.changes?.length) && (
              <div>
                <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-400 mb-1">Changes</p>
                <ul className="text-xs space-y-1">{runResult.results.flatMap((r) => r.changes ?? []).map((c) => (
                  <li key={c.key}><span className="font-mono text-slate-500">{c.key}</span>: <span className="line-through text-slate-400">{c.old}</span> → <b className="text-slate-700 dark:text-slate-200">{c.new}</b></li>
                ))}</ul>
              </div>
            )}
            <form className="flex flex-wrap gap-2" onSubmit={async (e) => {
              e.preventDefault()
              if (!source.ref.trim()) return
              const r = await run('src', (t) => addFreshnessSource(topic.topic_key, { kind: source.kind, ref: source.ref.trim() }, t), 'Source added')
              if (r) { setSource({ ...source, ref: '' }); onChanged() }
            }}>
              <select className={clsx(fieldCls, 'w-32')} value={source.kind} aria-label="Source kind" onChange={(e) => setSource({ ...source, kind: e.target.value as 'wikipedia' | 'rss' })}>
                <option value="wikipedia">Wikipedia</option><option value="rss">RSS (https)</option>
              </select>
              <input className={clsx(fieldCls, 'flex-1 min-w-[12rem]')} aria-label="Source" placeholder={source.kind === 'wikipedia' ? 'Page title, e.g. Mount Everest' : 'https://…/feed.xml'} value={source.ref} onChange={(e) => setSource({ ...source, ref: e.target.value })} />
              <Btn type="submit" tone="ghost" busy={busy === 'src'}>Add source</Btn>
            </form>
            <div>
              <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-400 mb-1">Facts</p>
              {busy === 'facts' && !facts ? <Loading /> : facts && facts.length === 0 ? <p className="text-xs text-slate-400">None yet: run the check.</p> : (
                <table className="w-full text-xs" data-testid="facts">
                  <tbody>{facts?.map((f) => (
                    <tr key={f.fact_key} className="border-t border-slate-200/60 dark:border-slate-800">
                      <td className="py-1 pr-3 font-mono text-[11px] text-slate-500 align-top">{f.fact_key}</td>
                      <td className="pr-3 text-slate-600 dark:text-slate-300">{f.statement}</td>
                      <td className="pr-3 font-medium text-slate-700 dark:text-slate-200 whitespace-nowrap">{f.value}</td>
                      <td className="text-right">{f.epoch > 1 ? <Badge tone="amber">changed ×{f.epoch - 1}</Badge> : null}</td>
                    </tr>
                  ))}</tbody>
                </table>
              )}
            </div>
            {topic.atoms_pilot && (
              <div className="space-y-2">
                <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">Teaching material (atoms)</p>
                <form className="flex flex-wrap gap-2" onSubmit={async (e) => {
                  e.preventDefault()
                  if (!concept.trim()) return
                  const r = await run('gen', (t) => generateAtoms({ topic_key: topic.topic_key, concept_key: concept.trim() }, t))
                  if (r) { setAtomSet(r); const a = await run('atoms', (t) => listAtoms(topic.topic_key, t)); if (a) setAtoms(a.atoms) }
                }}>
                  <input className={clsx(fieldCls, 'flex-1 min-w-[12rem]')} aria-label="Concept" placeholder="Concept, e.g. why-jupiter-has-stripes" value={concept} onChange={(e) => setConcept(e.target.value)} />
                  <Btn type="submit" busy={busy === 'gen'} testId="generate-atoms">Generate</Btn>
                </form>
                {atoms && atoms.length > 0 && (
                  <div className="flex flex-wrap gap-1.5">{atoms.map((a) => (
                    <button key={a.atom_key} type="button" className="text-[11px] px-2 py-0.5 rounded-full bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 hover:border-violet-400"
                      onClick={async () => { const r = await run('open', (t) => generateAtoms({ topic_key: topic.topic_key, concept_key: a.concept_key, level: a.level, lang: a.lang }, t)); if (r) setAtomSet(r) }}>
                      {a.concept_key} · {a.level} · {cents(a.cost_cents)}
                    </button>
                  ))}</div>
                )}
                {atomSet && <AtomView set={atomSet} />}
              </div>
            )}
          </div>
        </td></tr>
      )}
    </>
  )
}

export function FreshnessPanel({ getToken }: { getToken: GetToken }) {
  const topics = useLoad(getToken, getFreshnessTopics)
  const report = useLoad<FreshnessReport>(getToken, (t) => getFreshnessReport(t, 30))
  const { busy, message, run } = useAction(getToken)
  const [form, setForm] = useState({ key: '', title: '', wiki: '' })
  const keyOk = KEY_RE.test(form.key)
  const reloadAll = () => { topics.reload(); report.reload() }

  return (
    <div className="space-y-5">
      <Section
        testId="eve-freshness"
        title="Freshness: topics"
        subtitle="Each night EVE re-reads these sources. When a fact changes, only the visuals showing it are taken down and rebuilt."
        actions={<>
          <Btn tone="ghost" busy={busy === 'all'} onClick={async () => { const r = await run('all', (t) => runFreshness(null, t), (x) => x.skipped ?? `Checked ${x.sources} source(s), ${x.changed} changed · ${cents(x.cost_cents)}`); if (r) reloadAll() }}>Run all now</Btn>
          <ReloadButton onClick={reloadAll} loading={topics.loading} />
        </>}
      >
        <Message message={message} />
        <form className="grid gap-2 md:grid-cols-[1fr_1.5fr_1.5fr_auto] mb-4" onSubmit={async (e) => {
          e.preventDefault()
          if (!keyOk || form.title.trim().length < 2) return
          const r = await run('add', async (t) => {
            await upsertFreshnessTopic(form.key, { title: form.title.trim(), enabled: true, atoms_pilot: false }, t)
            if (form.wiki.trim()) await addFreshnessSource(form.key, { kind: 'wikipedia', ref: form.wiki.trim() }, t)
            return true
          }, `Added ${form.key}`)
          if (r) { setForm({ key: '', title: '', wiki: '' }); topics.reload() }
        }}>
          <input className={clsx(fieldCls, form.key && !keyOk && 'border-rose-400')} aria-label="Topic key" placeholder="key, e.g. jupiter" value={form.key} onChange={(e) => setForm({ ...form, key: e.target.value.toLowerCase() })} />
          <input className={fieldCls} aria-label="Topic title" placeholder="Title" value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} />
          <input className={fieldCls} aria-label="Wikipedia page (optional)" placeholder="Wikipedia page (optional)" value={form.wiki} onChange={(e) => setForm({ ...form, wiki: e.target.value })} />
          <Btn type="submit" busy={busy === 'add'} disabled={!keyOk || form.title.trim().length < 2}>Add topic</Btn>
        </form>
        {topics.loading && !topics.data ? <Loading /> : <ErrorLine error={topics.error} />}
        {topics.data && (topics.data.topics.length === 0 ? <p className="text-xs text-slate-400 py-4 text-center">No topics yet.</p> : (
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead><tr className="text-left text-slate-400"><th className="font-medium py-1">Key</th><th className="font-medium">Title</th><th className="font-medium">Status</th><th className="font-medium text-right">Facts</th><th className="font-medium text-right">Visuals</th><th className="font-medium pl-3">Sources</th></tr></thead>
              <tbody>{topics.data.topics.map((t) => <TopicRow key={t.topic_key} topic={t} getToken={getToken} onChanged={reloadAll} />)}</tbody>
            </table>
          </div>
        ))}
      </Section>

      <Section title="Freshness report (last 30 days)" subtitle="Per topic per day. Atoms average cost is compared with the estimate (amber above 1.5×).">
        {report.loading && !report.data ? <Loading /> : <ErrorLine error={report.error} />}
        {report.data && (
          <div className="space-y-4">
            {report.data.rows.length === 0 ? <p className="text-xs text-slate-400">No runs yet.</p> : (
              <div className="overflow-x-auto"><table className="w-full text-xs" data-testid="freshness-report">
                <thead><tr className="text-left text-slate-400"><th className="font-medium py-1">Topic</th><th className="font-medium">Day</th><th className="font-medium text-right">Sources changed</th><th className="font-medium text-right">Facts changed / added</th><th className="font-medium text-right">Visuals taken down</th><th className="font-medium text-right">Atoms</th><th className="font-medium text-right">Cost</th></tr></thead>
                <tbody>{report.data.rows.map((r) => (
                  <tr key={`${r.topic_key}${r.run_date}`} className="border-t border-slate-100 dark:border-slate-800 text-slate-600 dark:text-slate-300">
                    <td className="py-1 font-mono">{r.topic_key}</td><td>{r.run_date}</td>
                    <td className="text-right tabular-nums">{r.sources_changed}/{r.sources_checked}</td>
                    <td className="text-right tabular-nums">{r.facts_changed} / {r.facts_added}</td>
                    <td className="text-right tabular-nums">{r.vlos_invalidated}</td><td className="text-right tabular-nums">{r.atoms_generated}</td>
                    <td className="text-right tabular-nums">{cents(r.cost_cents)}</td>
                  </tr>
                ))}</tbody>
              </table></div>
            )}
            {report.data.atoms.topics.length > 0 && (
              <div className="flex flex-wrap gap-2 text-xs">
                {report.data.atoms.topics.map((a) => (
                  <span key={a.topic_key} className={clsx('px-2.5 py-1 rounded-lg', (a.ratio_to_estimate ?? 0) > 1.5 ? 'bg-amber-50 text-amber-700 dark:bg-amber-500/10 dark:text-amber-300' : 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300')}>
                    {a.topic_key}: {a.sets} sets, avg {cents(a.avg_cents)} vs {cents(a.estimate_cents)} est ({a.ratio_to_estimate ?? '–'}×)
                  </span>
                ))}
              </div>
            )}
          </div>
        )}
      </Section>
    </div>
  )
}
