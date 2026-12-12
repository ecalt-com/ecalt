import { getRoutingStats, type RoutingStats } from '../../../../lib/eveApi'
import { ErrorLine, Loading, ReloadButton, Section, useLoad, type GetToken } from './ui'

const TIER_HELP: Record<string, string> = {
  T0: 'Drawn in code / our own images (≈ free)',
  T1: 'Licensed images found by search',
  T2: 'Generated images (most expensive)',
}

export function RoutingPanel({ getToken }: { getToken: GetToken }) {
  const { data, loading, error, reload } = useLoad<RoutingStats>(getToken, (t) => getRoutingStats(t, 30))
  if (loading && !data) return <Loading />
  if (!data) return <ErrorLine error={error} />
  const tiers = ['T0', 'T1', 'T2']
  const max = Math.max(1, ...tiers.map((t) => data.served_by_tier[t] ?? 0))
  const strategies = Object.entries(data.by_strategy).sort((a, b) => b[1] - a[1])

  return (
    <Section
      testId="eve-routing"
      title="Routing (last 30 days)"
      subtitle="The router tries the cheapest suitable visual first. Target: most visuals from T0/T1."
      actions={<ReloadButton onClick={reload} loading={loading} />}
    >
      <div className="flex flex-wrap items-end gap-8">
        <div>
          <p className="text-3xl font-bold text-slate-800 dark:text-slate-100 tabular-nums" data-testid="t0-t1-share">
            {data.t0_t1_share_pct == null ? '–' : `${data.t0_t1_share_pct}%`}
          </p>
          <p className="text-[11px] text-slate-400">of {data.served} served visuals came from T0/T1{data.t0_t1_share_pct == null ? ' (nothing served yet)' : ''}</p>
        </div>
        <div className="flex-1 min-w-[16rem] space-y-2">
          {tiers.map((t) => (
            <div key={t} className="grid grid-cols-[2rem_minmax(0,1fr)_3rem] items-center gap-2 text-xs">
              <span className="font-mono text-slate-500">{t}</span>
              <div className="h-3 rounded bg-slate-100 dark:bg-slate-800" title={TIER_HELP[t]}>
                <div className="h-full rounded bg-violet-500" style={{ width: `${((data.served_by_tier[t] ?? 0) / max) * 100}%` }} />
              </div>
              <span className="tabular-nums text-right text-slate-600 dark:text-slate-300">{data.served_by_tier[t] ?? 0}</span>
            </div>
          ))}
        </div>
      </div>
      <p className="text-[11px] text-slate-400 mt-4 mb-1">{data.plans} plans by strategy</p>
      <div className="flex flex-wrap gap-1.5">
        {strategies.map(([s, n]) => (
          <span key={s} className="text-[11px] px-2 py-0.5 rounded-full bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300">
            {s} <b className="tabular-nums">{n}</b>
          </span>
        ))}
      </div>
    </Section>
  )
}
