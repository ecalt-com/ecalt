import { useState } from 'react'
import clsx from 'clsx'
import { BudgetPanel } from './BudgetPanel'
import { ReviewPanel } from './ReviewPanel'
import { RoutingPanel } from './RoutingPanel'
import { TemplatesPanel } from './TemplatesPanel'
import { FreshnessPanel } from './FreshnessPanel'
import type { GetToken } from './ui'

const SECTIONS = [
  { id: 'budget', label: 'Budget & switches' },
  { id: 'review', label: 'Review queue' },
  { id: 'routing', label: 'Routing' },
  { id: 'templates', label: 'Diagram types' },
  { id: 'freshness', label: 'Freshness & atoms' },
] as const
type SectionId = typeof SECTIONS[number]['id']

// ECALT Visual Engine admin (backend plans/eve-visual-engine, frontend-changes.md Phases 1–5).
export function EveTab({ getToken }: { getToken: GetToken }) {
  const [section, setSection] = useState<SectionId>('budget')
  return (
    <div className="space-y-5" data-testid="eve-tab">
      <nav className="flex flex-wrap gap-1" aria-label="Visual Engine sections">
        {SECTIONS.map((s) => (
          <button
            key={s.id} type="button" onClick={() => setSection(s.id)} aria-current={section === s.id ? 'page' : undefined}
            className={clsx('text-xs px-3 py-1.5 rounded-lg font-medium transition-colors',
              section === s.id ? 'bg-violet-100 text-violet-700 dark:bg-violet-500/15 dark:text-violet-200' : 'text-slate-500 hover:text-violet-500')}
          >
            {s.label}
          </button>
        ))}
      </nav>
      {section === 'budget' && <BudgetPanel getToken={getToken} />}
      {section === 'review' && <ReviewPanel getToken={getToken} />}
      {section === 'routing' && <RoutingPanel getToken={getToken} />}
      {section === 'templates' && <TemplatesPanel getToken={getToken} />}
      {section === 'freshness' && <FreshnessPanel getToken={getToken} />}
    </div>
  )
}
