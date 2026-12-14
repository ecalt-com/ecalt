import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { AlertTriangle, Download, FileSpreadsheet, Loader2, Receipt, RefreshCw } from 'lucide-react'
import clsx from 'clsx'
import {
  adminDownloadTaxDocument, adminDownloadTaxReport, adminTaxBackfill, adminTaxDocuments, formatMinor,
  SUPPLY_LABEL, type AdminTaxDocument, type BackfillResult, type TaxReport,
} from '../../../lib/invoicesApi'
import { useAuth } from '../../../lib/AuthContext'

interface TaxTabProps {
  getToken: () => Promise<string | null>
}

const REPORTS: { kind: TaxReport; label: string; hint: string }[] = [
  { kind: 'register', label: 'Register', hint: 'Every invoice and credit note' },
  { kind: 'b2cs', label: 'GSTR-1 B2C', hint: 'Domestic, by place of supply and rate, net of credit notes' },
  { kind: 'exports', label: 'GSTR-1 Exports', hint: 'Table 6A: exports under LUT / with IGST' },
]

function currentMonth(): string {
  const d = new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
}

export function TaxTab({ getToken }: TaxTabProps) {
  // getToken is stable; depend on the user so the tab loads once the session
  // is restored (before that getToken() returns null).
  const { user } = useAuth()
  const [month, setMonth] = useState(currentMonth)
  const [docs, setDocs] = useState<AdminTaxDocument[]>([])
  const [enabled, setEnabled] = useState<boolean | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [days, setDays] = useState(3)
  const [backfill, setBackfill] = useState<BackfillResult | null>(null)

  // Only the latest request may update the table: switching months quickly
  // must not let an older month's answer overwrite the newer one.
  const latest = useRef(0)

  const load = useCallback(async () => {
    const id = ++latest.current
    setLoading(true)
    setError(null)
    try {
      const token = user ? await getToken() : null
      if (!token) return  // stay on the spinner until signed in
      const res = await adminTaxDocuments(month, token)
      if (id !== latest.current) return
      setEnabled(res.enabled)
      setDocs(res.documents)
    } catch (e) {
      if (id !== latest.current) return
      setError(e instanceof Error ? e.message : 'Could not load documents')
      setDocs([])
    } finally {
      if (id === latest.current && user) setLoading(false)
    }
  }, [getToken, month, user])

  useEffect(() => { load() }, [load])

  // Totals in INR for domestic documents (credit notes subtract).
  const totals = useMemo(() => {
    const t = { gross: 0, taxable: 0, cgst: 0, sgst: 0, igst: 0, invoices: 0, credits: 0 }
    for (const d of docs) {
      const sign = d.doc_type === 'credit_note' ? -1 : 1
      if (d.doc_type === 'credit_note') t.credits++
      else t.invoices++
      if (d.currency !== 'INR') continue
      t.gross += sign * d.gross_minor
      t.taxable += sign * d.taxable_minor
      t.cgst += sign * d.cgst_minor
      t.sgst += sign * d.sgst_minor
      t.igst += sign * d.igst_minor
    }
    return t
  }, [docs])

  const run = async (key: string, fn: (token: string) => Promise<void>) => {
    setBusy(key)
    setError(null)
    try {
      const token = await getToken()
      if (token) await fn(token)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Something went wrong')
    } finally {
      setBusy(null)
    }
  }

  return (
    <div className="space-y-4" data-testid="tax-tab">
      <div className="flex flex-wrap items-center gap-3 justify-between">
        <div className="flex items-center gap-2">
          <Receipt size={14} className="text-violet-500" />
          <h2 className="text-sm font-semibold text-slate-600 dark:text-slate-300">GST invoices &amp; credit notes</h2>
          {enabled === false && (
            <span className="text-xs text-amber-700 bg-amber-50 dark:text-amber-400 dark:bg-amber-400/10 px-2 py-0.5 rounded-full">
              GST invoicing is off
            </span>
          )}
        </div>
        <label className="flex items-center gap-2 text-xs text-slate-500 dark:text-slate-400">
          Month
          <input
            type="month"
            value={month}
            max={currentMonth()}
            onChange={e => e.target.value && setMonth(e.target.value)}
            className="glass-card rounded-lg px-2 py-1 text-xs text-slate-700 dark:text-slate-200 bg-transparent"
            aria-label="Month"
          />
        </label>
      </div>

      {error && (
        <div role="alert" className="flex items-center gap-2 text-xs text-rose-700 dark:text-rose-300 bg-rose-50 dark:bg-rose-500/10 rounded-lg px-3 py-2">
          <AlertTriangle size={13} /> {error}
        </div>
      )}

      {/* Summary + reports */}
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="glass-card rounded-xl p-4 text-xs space-y-1.5">
          <p className="font-semibold text-slate-600 dark:text-slate-300 mb-1">
            {totals.invoices} invoice{totals.invoices === 1 ? '' : 's'}, {totals.credits} credit note{totals.credits === 1 ? '' : 's'}
          </p>
          {([
            ['Domestic total', totals.gross],
            ['Taxable value', totals.taxable],
            ['CGST', totals.cgst],
            ['SGST / UTGST', totals.sgst],
            ['IGST', totals.igst],
          ] as const).map(([label, v]) => (
            <div key={label} className="flex justify-between text-slate-500 dark:text-slate-400">
              <span>{label}</span>
              <span className="tabular-nums text-slate-700 dark:text-slate-200">{formatMinor(v, 'INR')}</span>
            </div>
          ))}
          <p className="text-[11px] text-slate-400 pt-1">Net of credit notes. Exports are in the Exports report.</p>
        </div>

        <div className="glass-card rounded-xl p-4 text-xs space-y-2">
          <p className="font-semibold text-slate-600 dark:text-slate-300">Reports for the CA (CSV)</p>
          {REPORTS.map(r => (
            <button
              key={r.kind}
              onClick={() => run(`report-${r.kind}`, t => adminDownloadTaxReport(r.kind, month, t))}
              disabled={busy !== null}
              className="w-full flex items-center gap-2 px-3 py-2 rounded-lg border border-slate-200 dark:border-slate-700 hover:border-violet-400 dark:hover:border-violet-500 text-left disabled:opacity-50"
            >
              {busy === `report-${r.kind}` ? <Loader2 size={13} className="animate-spin" /> : <FileSpreadsheet size={13} className="text-emerald-500" />}
              <span className="font-medium text-slate-700 dark:text-slate-200">{r.label}</span>
              <span className="text-slate-400 truncate">{r.hint}</span>
            </button>
          ))}
          <div className="flex flex-wrap items-center gap-2 pt-1">
            <span className="text-slate-500 dark:text-slate-400">Issue anything missed in the last</span>
            <input
              type="number" min={1} max={31} value={days}
              onChange={e => setDays(Math.min(31, Math.max(1, Number(e.target.value) || 1)))}
              className="w-14 glass-card rounded-lg px-2 py-1 bg-transparent text-slate-700 dark:text-slate-200"
              aria-label="Backfill days"
            />
            <span className="text-slate-500 dark:text-slate-400">days</span>
            <button
              onClick={() => run('backfill', async t => { setBackfill(await adminTaxBackfill(days, t)); await load() })}
              disabled={busy !== null || enabled === false}
              className="flex items-center gap-1.5 px-3 py-1 rounded-lg bg-violet-600 text-white font-semibold hover:bg-violet-700 disabled:opacity-50"
            >
              {busy === 'backfill' ? <Loader2 size={12} className="animate-spin" /> : <RefreshCw size={12} />} Backfill
            </button>
          </div>
          {backfill && (
            <p className={clsx('text-[11px]', backfill.errors.length ? 'text-rose-600 dark:text-rose-400' : 'text-slate-500 dark:text-slate-400')} data-testid="backfill-result">
              Checked {backfill.razorpay_payments} Razorpay payments, {backfill.razorpay_refunds} refunds,{' '}
              {backfill.stripe_invoices} Stripe invoices, {backfill.stripe_refunds} refunds.
              {backfill.errors.length > 0 && <> Errors: {backfill.errors.join('; ')}</>}
            </p>
          )}
        </div>
      </div>

      {/* Documents */}
      <div className="glass-card rounded-xl overflow-x-auto">
        {loading ? (
          <div className="flex items-center gap-2 text-slate-400 text-xs p-4"><Loader2 size={13} className="animate-spin" /> Loading…</div>
        ) : docs.length === 0 ? (
          <p className="text-xs text-slate-400 p-4">No documents for {month}.</p>
        ) : (
          <table className="w-full text-xs min-w-[760px]">
            <thead>
              <tr className="text-left text-slate-500 dark:text-slate-400 border-b border-slate-200 dark:border-slate-700">
                <th className="px-3 py-2 font-medium">Number</th>
                <th className="px-3 py-2 font-medium">Date</th>
                <th className="px-3 py-2 font-medium">Buyer</th>
                <th className="px-3 py-2 font-medium">Tax</th>
                <th className="px-3 py-2 font-medium text-right">Taxable</th>
                <th className="px-3 py-2 font-medium text-right">Tax</th>
                <th className="px-3 py-2 font-medium text-right">Total</th>
                <th className="px-3 py-2 font-medium">Provider</th>
                <th className="px-3 py-2" />
              </tr>
            </thead>
            <tbody>
              {docs.map(d => {
                const credit = d.doc_type === 'credit_note'
                const tax = d.cgst_minor + d.sgst_minor + d.igst_minor
                return (
                  <tr key={d.id} className="border-b last:border-0 border-slate-100 dark:border-slate-800">
                    <td className="px-3 py-2 font-mono text-slate-700 dark:text-slate-200 whitespace-nowrap">
                      {d.number}
                      {credit && <span className="ml-1.5 text-[10px] font-sans text-amber-700 bg-amber-50 dark:text-amber-400 dark:bg-amber-400/10 px-1.5 py-0.5 rounded-full">credit</span>}
                    </td>
                    <td className="px-3 py-2 text-slate-500 dark:text-slate-400 whitespace-nowrap">
                      {new Date(d.supplied_at).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', timeZone: 'Asia/Kolkata' })}
                    </td>
                    <td className="px-3 py-2 text-slate-600 dark:text-slate-300 max-w-[180px] truncate" title={d.buyer_email ?? d.uid ?? ''}>
                      {d.buyer_name || d.buyer_email || d.uid}
                    </td>
                    <td className="px-3 py-2 text-slate-500 dark:text-slate-400 whitespace-nowrap">
                      {SUPPLY_LABEL[d.supply_type]} · {d.place_of_supply}
                    </td>
                    <td className="px-3 py-2 text-right tabular-nums">{formatMinor(d.taxable_minor, d.currency)}</td>
                    <td className="px-3 py-2 text-right tabular-nums">{formatMinor(tax, d.currency)}</td>
                    <td className={clsx('px-3 py-2 text-right tabular-nums font-semibold', credit ? 'text-amber-600 dark:text-amber-400' : 'text-slate-700 dark:text-slate-200')}>
                      {credit ? '−' : ''}{formatMinor(d.gross_minor, d.currency)}
                    </td>
                    <td className="px-3 py-2 text-slate-500 dark:text-slate-400 font-mono whitespace-nowrap" title={d.provider_refund_id ?? d.provider_payment_id}>
                      {d.provider}
                    </td>
                    <td className="px-3 py-2">
                      <button
                        onClick={() => run(`pdf-${d.id}`, t => adminDownloadTaxDocument(d, t))}
                        disabled={busy !== null}
                        className="p-1 rounded text-slate-500 hover:text-violet-600 dark:hover:text-violet-400 disabled:opacity-50"
                        aria-label={`Download ${d.number} as PDF`}
                      >
                        {busy === `pdf-${d.id}` ? <Loader2 size={13} className="animate-spin" /> : <Download size={13} />}
                      </button>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        )}
      </div>
    </div>
  )
}
