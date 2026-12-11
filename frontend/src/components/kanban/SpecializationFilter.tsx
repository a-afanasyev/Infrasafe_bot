import { useTranslation } from 'react-i18next'
import { cn } from '@/lib/utils'
import { SPECIALIZATIONS } from '@/constants/specializations'
import { SPEC_COLORS, SPEC_EMOJI } from '../../utils/employeeUtils'
import { tSpecialization } from '../../i18n/apiMaps'

interface Props {
  /** Выбранные специализации; пусто — показываются все. */
  selected: readonly string[]
  /** Рабочие заявки по специализациям (без «Принято» и «Отменена»). */
  counts: Record<string, number>
  onChange: (next: string[]) => void
}

const chip = 'rounded-full cursor-pointer text-xs px-3 py-1.5 font-[var(--font-display)] transition-all duration-150 border whitespace-nowrap'
const idle = 'bg-bg-card border-border-default text-text-secondary font-normal'

/** Кнопки-фильтры доски по специализации: можно выбрать несколько. */
export default function SpecializationFilter({ selected, counts, onChange }: Props) {
  const { t } = useTranslation()
  const total = SPECIALIZATIONS.reduce((sum, key) => sum + (counts[key] ?? 0), 0)
  const toggle = (key: string) =>
    onChange(selected.includes(key) ? selected.filter((k) => k !== key) : [...selected, key])

  return (
    <div className="flex gap-1.5 flex-wrap mb-2.5" role="group" aria-label={t('kanban.specFilter.label')}>
      <button
        type="button"
        onClick={() => onChange([])}
        aria-pressed={selected.length === 0}
        className={cn(chip, selected.length === 0 ? 'bg-accent/10 border-accent/30 text-accent font-semibold' : idle)}
      >
        {t('kanban.specFilter.all')} <span className="opacity-70">{total}</span>
      </button>
      {SPECIALIZATIONS.map((key) => {
        const active = selected.includes(key)
        const color = SPEC_COLORS[key] ?? 'var(--text-muted)'
        const count = counts[key] ?? 0
        return (
          <button
            key={key}
            type="button"
            onClick={() => toggle(key)}
            aria-pressed={active}
            className={cn(chip, !active && idle, !active && count === 0 && 'opacity-50')}
            style={active ? {
              background: `color-mix(in srgb, ${color} 13%, transparent)`,
              border: `1px solid color-mix(in srgb, ${color} 33%, transparent)`,
              color,
              fontWeight: 600,
            } : undefined}
          >
            {SPEC_EMOJI[key]} {tSpecialization(key, t).replace(/^\p{Extended_Pictographic}\s*/u, '')}{' '}
            <span className="opacity-70">{count}</span>
          </button>
        )
      })}
    </div>
  )
}
