import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Loader2, Sparkles, Users } from 'lucide-react'

interface Props {
  onChoose: (intent: 'self' | 'parent') => Promise<void>
}

// Asked once after a new adult signs up: are they here to learn themselves, or
// to set up profiles for their children? (backend/plans/family-profiles/netflix-profiles-v2.md)
export default function IntentGate({ onChoose }: Props) {
  const navigate = useNavigate()
  const [busy, setBusy] = useState<'self' | 'parent' | null>(null)

  const choose = async (intent: 'self' | 'parent') => {
    if (busy) return
    setBusy(intent)
    await onChoose(intent)
    // A parent goes straight to adding the first child; the wizard ends on the
    // "Who's learning?" screen (first=1).
    if (intent === 'parent') navigate('/family?add=1&first=1', { replace: true })
  }

  const card = 'group w-full text-left p-4 rounded-2xl border-2 border-slate-200 dark:border-slate-700 bg-white/60 dark:bg-slate-800/40 hover:border-violet-400 dark:hover:border-violet-500 transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-violet-500 disabled:opacity-60'

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/70 backdrop-blur-sm" role="dialog" aria-modal="true" aria-labelledby="intent-title">
      <div className="animate-celebration glass-card rounded-3xl p-6 sm:p-8 max-w-md w-full shadow-2xl">
        <div className="text-center mb-6">
          <div className="text-4xl mb-3">👋</div>
          <h2 id="intent-title" className="text-xl font-bold text-slate-900 dark:text-slate-100 mb-1">Who's learning on ECALT?</h2>
          <p className="text-sm text-slate-500 dark:text-slate-400">You can do both. Your own learning stays separate from your children's.</p>
        </div>

        <div className="space-y-3">
          <button className={card} onClick={() => choose('self')} disabled={!!busy}>
            <span className="flex items-center gap-3">
              <span className="w-10 h-10 shrink-0 rounded-xl bg-violet-100 dark:bg-violet-900/40 flex items-center justify-center">
                {busy === 'self' ? <Loader2 size={18} className="animate-spin text-violet-600" /> : <Sparkles size={18} className="text-violet-600 dark:text-violet-400" />}
              </span>
              <span>
                <span className="block text-sm font-semibold text-slate-900 dark:text-slate-100">I'm learning for myself</span>
                <span className="block text-xs text-slate-500 dark:text-slate-400">Start your own learning journeys.</span>
              </span>
            </span>
          </button>

          <button className={card} onClick={() => choose('parent')} disabled={!!busy}>
            <span className="flex items-center gap-3">
              <span className="w-10 h-10 shrink-0 rounded-xl bg-violet-100 dark:bg-violet-900/40 flex items-center justify-center">
                {busy === 'parent' ? <Loader2 size={18} className="animate-spin text-violet-600" /> : <Users size={18} className="text-violet-600 dark:text-violet-400" />}
              </span>
              <span>
                <span className="block text-sm font-semibold text-slate-900 dark:text-slate-100">I'm a parent creating a child profile</span>
                <span className="block text-xs text-slate-500 dark:text-slate-400">Your child learns safely under your account. No email or password for them.</span>
              </span>
            </span>
          </button>
        </div>
      </div>
    </div>
  )
}
