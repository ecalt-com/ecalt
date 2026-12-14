import { useEffect, useState } from 'react'
import { Download, FileText, Loader2, Undo2 } from 'lucide-react'
import { useAuth } from '../lib/AuthContext'
import { useToast } from '../lib/ToastContext'
import { downloadMyInvoice, formatMinor, listMyInvoices, type TaxDocument } from '../lib/invoicesApi'

/** GST invoices and credit notes for the signed-in account holder.
 *  Renders nothing while GST invoicing is off or the call fails. */
export default function InvoicesCard() {
  const { getToken, user } = useAuth()
  const { addToast } = useToast()
  const [docs, setDocs] = useState<TaxDocument[] | null>(null)
  const [enabled, setEnabled] = useState(false)
  const [downloading, setDownloading] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      if (!user) return
      const token = await getToken()
      if (!token) return
      try {
        const res = await listMyInvoices(token)
        if (cancelled) return
        setEnabled(res.enabled)
        setDocs(res.documents)
      } catch {
        if (!cancelled) setEnabled(false)
      }
    })()
    return () => { cancelled = true }
  }, [getToken, user])

  const download = async (doc: TaxDocument) => {
    setDownloading(doc.id)
    try {
      const token = await getToken()
      if (token) await downloadMyInvoice(doc, token)
    } catch {
      addToast('Could not download the invoice. Please try again.', 'error')
    } finally {
      setDownloading(null)
    }
  }

  if (!enabled) return null

  return (
    <div className="glass-card rounded-2xl p-5 mb-5" data-testid="invoices-card">
      <h2 className="text-sm font-semibold text-slate-500 uppercase tracking-wide mb-3">Invoices</h2>
      {docs === null ? (
        <div className="flex items-center gap-2 text-slate-400 text-xs py-2">
          <Loader2 size={13} className="animate-spin" /> Loading…
        </div>
      ) : docs.length === 0 ? (
        <p className="text-xs text-slate-400">No invoices yet. A GST invoice appears here after each payment.</p>
      ) : (
        <ul className="divide-y divide-slate-200/70 dark:divide-slate-700/60">
          {docs.map(doc => {
            const credit = doc.doc_type === 'credit_note'
            return (
              <li key={doc.id} className="flex items-center gap-3 py-2.5 first:pt-0 last:pb-0">
                {credit
                  ? <Undo2 size={15} className="text-amber-500 shrink-0" aria-hidden />
                  : <FileText size={15} className="text-violet-500 shrink-0" aria-hidden />}
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-medium text-slate-800 dark:text-slate-100 truncate">
                    {credit ? 'Credit note ' : 'Invoice '}{doc.number}
                  </p>
                  <p className="text-xs text-slate-500 dark:text-slate-400 truncate">
                    {new Date(doc.issued_at).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })}
                    {' · '}{doc.description}
                  </p>
                </div>
                <span className={`text-sm font-semibold tabular-nums shrink-0 ${credit ? 'text-amber-600 dark:text-amber-400' : 'text-slate-700 dark:text-slate-200'}`}>
                  {credit ? '−' : ''}{formatMinor(doc.gross_minor, doc.currency)}
                </span>
                <button
                  onClick={() => download(doc)}
                  disabled={downloading === doc.id}
                  className="p-1.5 rounded-lg text-slate-500 hover:text-violet-600 hover:bg-violet-50 dark:hover:bg-violet-500/10 dark:hover:text-violet-400 disabled:opacity-50 shrink-0"
                  aria-label={`Download ${credit ? 'credit note' : 'invoice'} ${doc.number} as PDF`}
                >
                  {downloading === doc.id ? <Loader2 size={15} className="animate-spin" /> : <Download size={15} />}
                </button>
              </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}
