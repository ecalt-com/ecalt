import { useCallback, useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import { Loader2, RefreshCw } from 'lucide-react'
import clsx from 'clsx'
import { apiErrorCode, type ApiError } from '../../../../lib/api'
import { useAuth } from '../../../../lib/AuthContext'

export type GetToken = () => Promise<string | null>

/** Sub-cent amounts matter here (a freshness run costs ~0.1¢). */
export function cents(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return '–'
  if (Math.abs(v) < 100) return `${v < 1 && v > 0 ? v.toFixed(2) : v.toFixed(v % 1 ? 1 : 0)}¢`
  return `$${(v / 100).toFixed(2)}`
}

export function when(iso: string | null | undefined): string {
  if (!iso) return '–'
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
}

export function errorText(err: unknown): string {
  const e = err as ApiError
  const code = apiErrorCode(err)
  if (e?.status === 403) return 'Admins only.'
  if (code === 'feature_off') return `${e.message} (switch it on in Railway to use this).`
  return e?.message || 'Request failed'
}

/** Load-on-mount with reload, error and token handling. Waits for the
 *  signed-in user: on a fresh page load Firebase restores the session a moment
 *  after the first render, and loading before that would quietly get nothing. */
export function useLoad<T>(getToken: GetToken, fetcher: (token: string) => Promise<T>, deps: unknown[] = []) {
  const { user } = useAuth()
  const uid = user?.uid ?? null
  const [data, setData] = useState<T | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const load = useCallback(async () => {
    if (!uid) return // stays "loading" until the session is back
    setLoading(true)
    setError(null)
    try {
      const token = await getToken()
      if (!token) { setError('Not signed in.'); return }
      setData(await fetcher(token))
    } catch (err) {
      setError(errorText(err))
    } finally {
      setLoading(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [getToken, uid, ...deps])
  useEffect(() => { load() }, [load])
  return { data, setData, loading, error, reload: load }
}

/** Runs an admin action with a busy flag and a message line. */
export function useAction(getToken: GetToken) {
  const [busy, setBusy] = useState<string | null>(null)
  const [message, setMessage] = useState<{ text: string; tone: 'ok' | 'error' } | null>(null)
  const run = useCallback(async <T,>(key: string, fn: (token: string) => Promise<T>, ok?: string | ((r: T) => string)) => {
    setBusy(key)
    setMessage(null)
    try {
      const token = await getToken()
      if (!token) return undefined
      const r = await fn(token)
      if (ok) setMessage({ text: typeof ok === 'function' ? ok(r) : ok, tone: 'ok' })
      return r
    } catch (err) {
      setMessage({ text: errorText(err), tone: 'error' })
      return undefined
    } finally {
      setBusy(null)
    }
  }, [getToken])
  return { busy, message, setMessage, run }
}

export function Section({ title, subtitle, actions, children, testId }: {
  title: string; subtitle?: ReactNode; actions?: ReactNode; children: ReactNode; testId?: string
}) {
  return (
    <section className="glass-card rounded-2xl p-5" data-testid={testId}>
      <div className="flex flex-wrap items-start justify-between gap-3 mb-4">
        <div className="min-w-0">
          <h3 className="text-sm font-semibold text-slate-800 dark:text-slate-100">{title}</h3>
          {subtitle && <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">{subtitle}</p>}
        </div>
        {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
      </div>
      {children}
    </section>
  )
}

export function ReloadButton({ onClick, loading }: { onClick: () => void; loading?: boolean }) {
  return (
    <button type="button" onClick={onClick} className="text-xs text-slate-500 hover:text-violet-500 inline-flex items-center gap-1" aria-label="Reload">
      <RefreshCw size={12} className={loading ? 'animate-spin' : ''} /> Reload
    </button>
  )
}

export function Btn({ children, onClick, busy, disabled, tone = 'primary', type = 'button', testId }: {
  children: ReactNode; onClick?: () => void; busy?: boolean; disabled?: boolean
  tone?: 'primary' | 'ghost' | 'danger' | 'ok'; type?: 'button' | 'submit'; testId?: string
}) {
  return (
    <button
      type={type}
      onClick={onClick}
      disabled={disabled || busy}
      data-testid={testId}
      className={clsx('text-xs px-3 py-1.5 rounded-lg inline-flex items-center gap-1.5 font-medium disabled:opacity-40 transition-colors',
        tone === 'primary' && 'bg-violet-600 text-white hover:bg-violet-500',
        tone === 'ok' && 'bg-emerald-600 text-white hover:bg-emerald-500',
        tone === 'danger' && 'bg-rose-600 text-white hover:bg-rose-500',
        tone === 'ghost' && 'border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:border-violet-300')}
    >
      {busy && <Loader2 size={12} className="animate-spin" />}
      {children}
    </button>
  )
}

export function Message({ message }: { message: { text: string; tone: 'ok' | 'error' } | null }) {
  if (!message) return null
  return (
    <p role="status" className={clsx('text-xs rounded-lg px-3 py-2 mb-3',
      message.tone === 'ok' ? 'text-emerald-700 bg-emerald-50 dark:text-emerald-300 dark:bg-emerald-500/10' : 'text-rose-700 bg-rose-50 dark:text-rose-300 dark:bg-rose-500/10')}>
      {message.text}
    </p>
  )
}

export function Loading() {
  return <div className="flex items-center gap-2 text-xs text-slate-400 py-6 justify-center"><Loader2 size={14} className="animate-spin" /> Loading…</div>
}

export function ErrorLine({ error }: { error: string | null }) {
  return error ? <p className="text-xs text-rose-500 py-2">{error}</p> : null
}

export function Badge({ children, tone = 'slate' }: { children: ReactNode; tone?: 'slate' | 'green' | 'amber' | 'rose' | 'violet' | 'sky' }) {
  const cls = {
    slate: 'text-slate-600 bg-slate-100 dark:text-slate-300 dark:bg-slate-700/50',
    green: 'text-emerald-700 bg-emerald-50 dark:text-emerald-300 dark:bg-emerald-500/10',
    amber: 'text-amber-700 bg-amber-50 dark:text-amber-300 dark:bg-amber-500/10',
    rose: 'text-rose-700 bg-rose-50 dark:text-rose-300 dark:bg-rose-500/10',
    violet: 'text-violet-700 bg-violet-50 dark:text-violet-300 dark:bg-violet-500/10',
    sky: 'text-sky-700 bg-sky-50 dark:text-sky-300 dark:bg-sky-500/10',
  }[tone]
  return <span className={clsx('inline-flex items-center text-[10px] font-semibold uppercase tracking-wide px-2 py-0.5 rounded-full', cls)}>{children}</span>
}

/** Spend against a cap, with marks at 50/80/100%. */
export function CapBar({ spent, cap, label }: { spent: number; cap: number; label: string }) {
  const pct = cap > 0 ? (spent / cap) * 100 : 0
  const tone = pct >= 100 ? 'bg-rose-500' : pct >= 80 ? 'bg-amber-500' : 'bg-violet-500'
  return (
    <div>
      <div className="flex justify-between text-[11px] text-slate-500 dark:text-slate-400 mb-1">
        <span>{label}</span>
        <span className="tabular-nums">{cents(spent)} of {cents(cap)} ({pct.toFixed(pct < 10 ? 1 : 0)}%)</span>
      </div>
      <div className="relative h-2.5 rounded-full bg-slate-100 dark:bg-slate-800 overflow-hidden" role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(Math.min(pct, 100))} aria-label={label}>
        <div className={clsx('h-full rounded-full', tone)} style={{ width: `${Math.min(100, pct)}%` }} />
        {[50, 80].map((m) => <span key={m} className="absolute top-0 bottom-0 w-px bg-slate-400/60" style={{ left: `${m}%` }} />)}
      </div>
    </div>
  )
}

export const fieldCls = 'w-full bg-slate-50 dark:bg-slate-800 text-slate-800 dark:text-slate-200 text-xs px-2.5 py-1.5 rounded-lg outline-none border border-slate-200 dark:border-slate-700 focus:border-violet-400 dark:focus:border-violet-500/50'
