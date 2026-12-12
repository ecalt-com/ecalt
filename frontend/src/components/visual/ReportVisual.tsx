import { useState } from 'react'
import { Flag, Loader2 } from 'lucide-react'
import clsx from 'clsx'
import { reportStepVisual, type ApiError } from '../../lib/api'
import type { VisualReportReason } from '../../lib/types'

const REASONS: { id: VisualReportReason; label: string }[] = [
  { id: 'wrong', label: 'This is wrong' },
  { id: 'confusing', label: 'This is confusing' },
  { id: 'inappropriate', label: "This isn't appropriate" },
  { id: 'broken', label: "It doesn't load" },
  { id: 'other', label: 'Something else' },
]

// EVE QA (blueprint 12.5): a learner can flag any visual. A report takes the
// visual down at once and puts it in the admin review queue. Child profiles
// get the same flow.
export default function ReportVisual({ journeyId, stepId, vloId, getToken, onTakenDown }: {
  journeyId: string
  stepId: string
  vloId: string
  getToken: () => Promise<string | null>
  onTakenDown: () => void
}) {
  const [open, setOpen] = useState(false)
  const [reason, setReason] = useState<VisualReportReason | null>(null)
  const [note, setNote] = useState('')
  const [sending, setSending] = useState(false)
  const [thanks, setThanks] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async () => {
    if (!reason) return
    setSending(true)
    setError(null)
    try {
      const token = await getToken()
      const res = await reportStepVisual(journeyId, stepId, { vloId, reason, note: note.trim() || undefined }, token ?? undefined)
      if (res.status === 'reported') onTakenDown()
      else { setThanks(true); setOpen(false) }
    } catch (err) {
      const status = (err as ApiError)?.status
      setError(status === 429 ? "You've sent a lot of reports. Please try again later."
        : status === 404 ? 'This visual has already changed. Reload the step to see the latest.'
        : "Couldn't send that. Please try again.")
    } finally {
      setSending(false)
    }
  }

  if (thanks) return <p className="mt-1.5 text-[11px] text-slate-400">Thanks for telling us.</p>

  return (
    <div className="mt-1.5">
      {!open ? (
        <button
          type="button"
          onClick={() => setOpen(true)}
          className="inline-flex items-center gap-1 text-[11px] text-slate-400 hover:text-rose-500 transition-colors"
        >
          <Flag size={11} /> Report a problem
        </button>
      ) : (
        <div className="rounded-xl border border-slate-200 dark:border-slate-700/50 bg-white/80 dark:bg-slate-800/40 p-3" role="group" aria-label="Report a problem with this visual">
          <p className="text-xs font-medium text-slate-700 dark:text-slate-200 mb-2">What's the problem?</p>
          <div className="flex flex-wrap gap-1.5">
            {REASONS.map((r) => (
              <button
                key={r.id}
                type="button"
                aria-pressed={reason === r.id}
                onClick={() => setReason(r.id)}
                className={clsx(
                  'text-[11px] px-2.5 py-1 rounded-full border transition-colors',
                  reason === r.id
                    ? 'border-violet-400 bg-violet-50 text-violet-700 dark:border-violet-500/50 dark:bg-violet-500/15 dark:text-violet-200'
                    : 'border-slate-200 text-slate-600 hover:border-slate-300 dark:border-slate-700 dark:text-slate-300',
                )}
              >
                {r.label}
              </button>
            ))}
          </div>
          <textarea
            value={note}
            onChange={(e) => setNote(e.target.value.slice(0, 500))}
            maxLength={500}
            rows={2}
            placeholder="Anything else? (optional)"
            aria-label="More detail (optional)"
            className="mt-2 w-full text-xs rounded-lg border border-slate-200 dark:border-slate-700 bg-transparent px-2.5 py-1.5 text-slate-700 dark:text-slate-200 placeholder:text-slate-400 focus:outline-none focus:border-violet-400"
          />
          {error && <p className="text-[11px] text-rose-500 mt-1">{error}</p>}
          <div className="flex items-center gap-2 mt-2">
            <button
              type="button"
              disabled={!reason || sending}
              onClick={submit}
              className="text-xs px-3 py-1.5 rounded-lg bg-violet-600 text-white disabled:opacity-40 hover:bg-violet-500 inline-flex items-center gap-1.5"
            >
              {sending && <Loader2 size={12} className="animate-spin" />} Send report
            </button>
            <button type="button" onClick={() => { setOpen(false); setReason(null); setError(null) }} className="text-xs text-slate-400 hover:text-slate-600 dark:hover:text-slate-200">
              Cancel
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
