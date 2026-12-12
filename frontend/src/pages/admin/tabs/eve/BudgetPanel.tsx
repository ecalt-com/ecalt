import { useState } from 'react'
import { Power, ShieldAlert } from 'lucide-react'
import clsx from 'clsx'
import { getEveBudget, getProvenance, setEveConfig, setKillSwitch, type EveBudget } from '../../../../lib/eveApi'
import { Badge, Btn, CapBar, ErrorLine, Loading, Message, ReloadButton, Section, cents, fieldCls, useAction, useLoad, when, type GetToken } from './ui'

const SWITCHES: { scope: string; label: string; help: string }[] = [
  { scope: 'eve', label: 'Everything', help: 'Stops all EVE spending' },
  { scope: 'track:A', label: 'Track A (lessons)', help: 'Visuals for learners' },
  { scope: 'track:B', label: 'Track B (reach)', help: 'Social post packs' },
  { scope: 'tier:T2', label: 'T2 (generated images)', help: 'The most expensive tier' },
  { scope: 'provider:openai', label: 'OpenAI', help: 'Every call to this provider' },
]

const KNOB_HELP: Record<string, string> = {
  pool_share_pct: 'EVE pool as % of monthly revenue',
  pool_floor_cents: 'Minimum monthly pool (cents)',
  track_b_monthly_cents: 'Track B monthly cap (cents)',
  track_b_max_pool_pct: 'Track B never takes more than this % of the pool',
  t2_share_pct: 'Share of a track’s daily cap T2 may use',
  burst_multiplier: 'A day may spend this × its even share',
  global_ai_alarm_pct: 'All-AI spend / revenue alarm; trips switches automatically',
  usd_inr_rate: 'USD→INR rate for revenue in rupees',
  router_min_fit: 'Router: lowest capability fit accepted (0–1)',
  own_asset_min_similarity: 'Own-image reuse: lowest similarity (0–1)',
  learner_t2_daily_free: 'Generated images per free learner per day',
  learner_t2_daily_paid: 'Generated images per paid learner per day',
}

export function BudgetPanel({ getToken }: { getToken: GetToken }) {
  const { data, loading, error, reload } = useLoad<EveBudget>(getToken, getEveBudget)
  const { busy, message, run } = useAction(getToken)
  const [knobs, setKnobs] = useState<Record<string, string>>({})
  const [reasons, setReasons] = useState<Record<string, string>>({})
  const [assetId, setAssetId] = useState('')
  const [provenance, setProvenance] = useState<Record<string, unknown> | null>(null)

  if (loading && !data) return <Loading />
  if (!data) return <ErrorLine error={error} />

  const switches = new Map(data.kill_switches.map((k) => [k.scope, k]))
  const extraSwitches = data.kill_switches.filter((k) => !SWITCHES.some((s) => s.scope === k.scope))
  const ledgerTotal = (track: string) => data.ledger_today.filter((l) => l.track === track && l.tier === '*').reduce((s, l) => s + l.spent_cents, 0)

  const saveKnob = async (key: string) => {
    const value = Number(knobs[key])
    if (!Number.isFinite(value)) return
    const r = await run(`knob:${key}`, (t) => setEveConfig(key, value, t), `Saved ${key} = ${value}`)
    if (r) { setKnobs((k) => { const n = { ...k }; delete n[key]; return n }); reload() }
  }
  const toggle = async (scope: string, tripped: boolean) => {
    const r = await run(`ks:${scope}`, (t) => setKillSwitch(scope, tripped, reasons[scope]?.trim() || null, t),
      tripped ? `Switched off: ${scope}` : `Switched back on: ${scope}`)
    if (r) reload()
  }

  return (
    <div className="space-y-5">
      <Message message={message} />
      <Section
        testId="eve-budget"
        title="Budget"
        subtitle={<>Governor {data.enabled ? <Badge tone="green">on</Badge> : <Badge tone="amber">off (EVE_COST_GOVERNOR_ENABLED)</Badge>} · {data.day}</>}
        actions={<ReloadButton onClick={reload} loading={loading} />}
      >
        <div className={clsx('rounded-xl px-4 py-3 mb-4 text-xs flex flex-wrap items-center gap-x-6 gap-y-1',
          data.global.breach ? 'bg-rose-50 text-rose-700 dark:bg-rose-500/10 dark:text-rose-300' : 'bg-slate-50 text-slate-600 dark:bg-slate-800/50 dark:text-slate-300')}>
          {data.global.breach && <ShieldAlert size={14} />}
          <span>All AI spend this month: <b>{cents(data.global.spend_cents)}</b></span>
          <span>Revenue: <b>{cents(data.global.revenue_mtd_cents)}</b></span>
          <span>Ratio: <b>{data.global.ratio_pct == null ? '–' : `${data.global.ratio_pct}%`}</b> (alarm at {data.global.alarm_pct}%)</span>
        </div>
        <div className="grid gap-5 md:grid-cols-2">
          {Object.entries(data.tracks).map(([track, t]) => (
            <div key={track} className="space-y-3">
              <p className="text-xs font-semibold text-slate-700 dark:text-slate-200">Track {track} {track === 'A' ? '(lessons)' : '(reach)'}</p>
              <CapBar label="Today" spent={ledgerTotal(track)} cap={t.daily_caps_cents['*'] ?? 0} />
              <CapBar label="This month" spent={t.month_spent_before_today_cents + ledgerTotal(track)} cap={data.monthly_caps_cents[track] ?? 0} />
              {t.daily_caps_cents.T2 != null && (
                <p className="text-[11px] text-slate-400">T2 daily cap {cents(t.daily_caps_cents.T2)}</p>
              )}
            </div>
          ))}
        </div>
        <p className="text-[11px] text-slate-400 mt-3">
          Monthly pool {cents(data.monthly_caps_cents.pool)} from revenue {cents(data.monthly_revenue_cents)}.
          {data.breakers_open.length > 0 && <> Breakers open: {data.breakers_open.join(', ')}.</>}
        </p>
        {data.ledger_today.length > 0 && (
          <table className="w-full text-xs mt-4">
            <thead><tr className="text-left text-slate-400"><th className="font-medium py-1">Track</th><th className="font-medium">Tier</th><th className="font-medium text-right">Spent</th><th className="font-medium text-right">Calls</th></tr></thead>
            <tbody>
              {data.ledger_today.map((l) => (
                <tr key={`${l.track}${l.tier}`} className="border-t border-slate-100 dark:border-slate-800 text-slate-600 dark:text-slate-300">
                  <td className="py-1">{l.track}</td><td>{l.tier}</td><td className="text-right tabular-nums">{cents(l.spent_cents)}</td><td className="text-right tabular-nums">{l.calls}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Section>

      <Section testId="eve-kill-switches" title="Kill switches" subtitle="Switching one off stops that spending at once. Add a reason for the log.">
        <div className="space-y-2">
          {[...SWITCHES, ...extraSwitches.map((k) => ({ scope: k.scope, label: k.scope, help: '' }))].map((s) => {
            const k = switches.get(s.scope)
            const off = !!k?.tripped
            return (
              <div key={s.scope} className="flex flex-wrap items-center gap-3 py-1.5 border-b border-slate-100 dark:border-slate-800 last:border-0">
                <Power size={14} className={off ? 'text-rose-500' : 'text-emerald-500'} />
                <div className="min-w-[10rem]">
                  <p className="text-xs font-medium text-slate-700 dark:text-slate-200">{s.label} <span className="text-slate-400 font-normal">({s.scope})</span></p>
                  <p className="text-[11px] text-slate-400">
                    {off ? (k?.reason === 'global_ai_cap' ? 'Set automatically by the global spend check' : `Off${k?.reason ? `: ${k.reason}` : ''}`) : s.help}
                    {k?.updated_at ? ` · ${when(k.updated_at)}` : ''}
                  </p>
                </div>
                <input
                  className={clsx(fieldCls, 'flex-1 min-w-[8rem] max-w-xs')} placeholder="Reason (optional)" aria-label={`Reason for ${s.scope}`}
                  value={reasons[s.scope] ?? ''} onChange={(e) => setReasons((r) => ({ ...r, [s.scope]: e.target.value }))}
                />
                <Btn tone={off ? 'ok' : 'danger'} busy={busy === `ks:${s.scope}`} onClick={() => toggle(s.scope, !off)} testId={`ks-${s.scope}`}>
                  {off ? 'Switch on' : 'Switch off'}
                </Btn>
              </div>
            )
          })}
        </div>
      </Section>

      <Section testId="eve-knobs" title="Budget settings" subtitle="Changes apply straight away; no release needed.">
        <div className="grid gap-x-6 gap-y-3 md:grid-cols-2">
          {Object.entries(data.config).map(([key, value]) => (
            <label key={key} className="block">
              <span className="text-[11px] font-mono text-slate-500 dark:text-slate-400">{key}</span>
              {KNOB_HELP[key] && <span className="block text-[11px] text-slate-400">{KNOB_HELP[key]}</span>}
              <div className="flex gap-2 mt-1">
                <input
                  className={fieldCls} type="number" step="any" min={0} aria-label={key}
                  value={knobs[key] ?? String(value)} onChange={(e) => setKnobs((k) => ({ ...k, [key]: e.target.value }))}
                />
                <Btn tone="ghost" disabled={knobs[key] === undefined || Number(knobs[key]) === value} busy={busy === `knob:${key}`} onClick={() => saveKnob(key)}>Save</Btn>
              </div>
            </label>
          ))}
        </div>
      </Section>

      <Section title="Asset provenance" subtitle="Licence, model, prompt hash, cost and QA verdict for one visual asset.">
        <form className="flex gap-2" onSubmit={async (e) => {
          e.preventDefault()
          if (!assetId.trim()) return
          setProvenance(null)
          const r = await run('prov', (t) => getProvenance(assetId.trim(), t))
          if (r) setProvenance(r)
        }}>
          <input className={fieldCls} placeholder="Asset id (uuid)" aria-label="Asset id" value={assetId} onChange={(e) => setAssetId(e.target.value)} />
          <Btn type="submit" tone="ghost" busy={busy === 'prov'}>Look up</Btn>
        </form>
        {provenance && (
          <pre className="mt-3 text-[11px] leading-relaxed bg-slate-50 dark:bg-slate-900/60 text-slate-600 dark:text-slate-300 rounded-lg p-3 overflow-x-auto max-h-80">{JSON.stringify(provenance, null, 2)}</pre>
        )}
      </Section>
    </div>
  )
}
