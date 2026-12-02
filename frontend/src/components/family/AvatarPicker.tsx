import clsx from 'clsx'
import { AVATARS, AVATAR_KEYS } from '../../lib/avatars'

// The profile-picture grid shared by AddChildWizard and the edit-profile modal.
export default function AvatarPicker({ value, onChange }: { value: string | null; onChange: (key: string) => void }) {
  return (
    <fieldset>
      <legend className="block text-xs font-medium text-slate-600 dark:text-slate-400 mb-1.5">Profile picture</legend>
      <div className="grid grid-cols-8 gap-1.5">
        {AVATAR_KEYS.map(key => (
          <button
            key={key}
            type="button"
            onClick={() => onChange(key)}
            aria-label={key}
            aria-pressed={value === key}
            className={clsx(
              'aspect-square rounded-xl text-xl flex items-center justify-center transition-all',
              AVATARS[key].bg,
              value === key ? 'ring-2 ring-violet-500 scale-105' : 'opacity-70 hover:opacity-100',
            )}
          >
            {AVATARS[key].emoji}
          </button>
        ))}
      </div>
    </fieldset>
  )
}
