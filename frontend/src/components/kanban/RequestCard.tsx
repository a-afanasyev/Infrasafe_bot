import { useRef } from 'react'
import { useTranslation } from 'react-i18next'
import { usePersonName } from '../../hooks/usePersonName'
import { useSortable } from '@dnd-kit/sortable'
import { CSS } from '@dnd-kit/utilities'
import type { RequestCard as TCard } from '../../hooks/useKanban'
import { tUrgency, tCategory, tSpecialization } from '../../i18n/apiMaps'
import { SPEC_COLORS, SPEC_EMOJI } from '../../utils/employeeUtils'
import { cn } from '@/lib/utils'
import { useCan } from '../../hooks/useCan'
import { isElevatorsEnabled } from '../../utils/featureFlags'
import { ElevatorStatusDot } from '../elevators/ElevatorStatusBadge'
import { getUrgencyStyle, type UrgencyStyle } from './urgencyStyle'

const SOURCE_ICON: Record<string, string> = {
  bot: '🤖', twa: '📱', web: '🌐', call_center: '📞', inspector: '🚶', infrasafe: '⚡',
}

import { FROZEN_STATUSES } from '../../constants'

interface Props {
  card: TCard
  onClick: () => void
  isOverlay?: boolean
  /** Заявка изменилась с тех пор, как менеджер её открывал. Считается снаружи
   *  (useSeenRequests) — карточка остаётся презентационной. */
  unread?: boolean
}

export default function RequestCard({ card, onClick, isOverlay, unread }: Props) {
  const urgency = getUrgencyStyle(card.urgency)
  const pointerStart = useRef<{ x: number; y: number } | null>(null)
  // Перенос между колонками — решение менеджера; инженер доску только смотрит.
  const canMove = useCan('management.decide')
  const frozen = FROZEN_STATUSES.has(card.status)

  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({
    id: card.request_number,
    disabled: frozen || !canMove ? { draggable: true, droppable: true } : false,
  })

  // Overlay card (floating under cursor)
  if (isOverlay) {
    return (
      <div className="bg-bg-card border border-accent/30 rounded-[10px] px-3 py-2.5 shadow-[0_12px_40px_rgba(0,0,0,0.3),0_0_0_1px_rgba(var(--accent-rgb),0.15)]">
        <CardContent card={card} urgency={urgency} unread={unread} />
      </div>
    )
  }

  return (
    <div
      ref={setNodeRef}
      style={{
        transform: CSS.Transform.toString(transform),
        transition,
      }}
      className={cn(
        'bg-bg-card border border-border-default rounded-[10px] px-3 py-2.5 mb-1.5 select-none',
        isDragging && 'opacity-0 h-0 !mb-0 !py-0 !px-0 overflow-hidden border-0',
        frozen ? 'opacity-65 cursor-default' : 'cursor-pointer',
      )}
      {...attributes}
      {...listeners}
      onPointerDown={(e) => {
        pointerStart.current = { x: e.clientX, y: e.clientY }
        listeners?.onPointerDown?.(e as never)
      }}
      onPointerUp={(e) => {
        if (pointerStart.current) {
          const dx = e.clientX - pointerStart.current.x
          const dy = e.clientY - pointerStart.current.y
          if (Math.abs(dx) < 5 && Math.abs(dy) < 5) onClick()
          pointerStart.current = null
        }
      }}
    >
      <CardContent card={card} urgency={urgency} unread={unread} />
    </div>
  )
}

function CardContent({ card, urgency, unread }: { card: TCard; urgency: UrgencyStyle | null; unread?: boolean }) {
  const { t } = useTranslation()
  const { name: personName } = usePersonName()
  // Бейдж «новый ответ» — только для уточнения: там непрочитанное означает
  // конкретное событие (житель ответил). В «Закупе» смысл индикатора другой
  // («новая заявка на закуп»), и достаточно точки.
  const showUnreadReply = Boolean(unread) && card.status === 'Уточнение'
  // Бейдж лифта — только при включённом модуле: без флага карточка выглядит
  // как раньше, даже если бэкенд уже отдаёт elevator_label.
  const elevatorLabel = isElevatorsEnabled() ? card.elevator_label : null
  return (
    <>
      {/* Header row */}
      <div className="flex justify-between items-center mb-[5px]">
        <span className="flex items-center gap-1.5">
          {/* Точка — в header-строке, а не на рамке карточки: `cn` это twMerge,
              и новый border-* перебил бы border-0 у перетаскиваемой карточки. */}
          {unread && (
            <span
              data-testid="unread-dot"
              aria-label={t('kanban.unread')}
              className="inline-block w-1.5 h-1.5 rounded-full bg-red shrink-0"
            />
          )}
          <span className="font-[family-name:var(--font-mono)] text-[12px] font-semibold text-text-primary tracking-wide">
            {card.request_number}
          </span>
        </span>
        <span className="flex items-center gap-1 text-[11px] opacity-80">
          {card.author_kind && (
            <span className={cn('font-medium', card.author_kind === 'staff' ? 'text-accent' : 'text-text-muted')}>
              {t(`kanban.authorKind.${card.author_kind}`)}
            </span>
          )}
          {SOURCE_ICON[card.source ?? ''] ?? ''}
        </span>
      </div>

      {/* Category + метка специализации: значок в кружке цвета специализации.
          Название специализации почти всегда совпадает с категорией, поэтому текстом
          не дублируем — оно в подсказке («Интернет/ТВ» → ⚡ Электрика). */}
      <div className="flex items-center gap-1.5 font-[family-name:var(--font-display)] font-bold text-[13px] text-text-primary mb-[3px]">
        {card.specialization && (
          <span
            data-testid="spec-badge"
            role="img"
            title={tSpecialization(card.specialization, t)}
            aria-label={tSpecialization(card.specialization, t)}
            className="inline-flex items-center justify-center w-5 h-5 rounded-full text-[11px] shrink-0"
            style={{ background: `color-mix(in srgb, ${SPEC_COLORS[card.specialization] ?? 'var(--text-muted)'} 18%, transparent)` }}
          >
            {SPEC_EMOJI[card.specialization] ?? '•'}
          </span>
        )}
        <span className="min-w-0">{tCategory(card.category, t)}</span>
      </div>

      {/* Description */}
      <div className={cn(
        'text-xs text-text-secondary leading-[1.45] line-clamp-2',
        card.executor_name ? 'mb-[5px]' : 'mb-0'
      )}>
        {card.description}
      </div>

      {/* Executor */}
      {card.executor_name && (
        <div className="text-[11px] text-text-muted mb-[5px] flex items-center gap-1">
          <span>👤</span>
          <span className="overflow-hidden text-ellipsis whitespace-nowrap">
            {personName(card.executor_name)}
          </span>
        </div>
      )}

      {/* Badges. Условие обязано учитывать бейдж «новый ответ» — иначе он
          проглатывался бы у карточки без срочности и без подтверждения. И
          именно его, а не голый `unread`: у непрочитанной карточки в «Закупе»
          бейджа нет, и контейнер остался бы пустым (лишний отступ). */}
      {(card.urgency || card.manager_confirmed || showUnreadReply || elevatorLabel) && (
        <div className="flex gap-1 flex-wrap mt-1">
          {elevatorLabel && (
            <span
              data-testid="elevator-badge"
              className="inline-flex items-center gap-1 min-w-0 max-w-full text-[10px] font-bold px-2 py-0.5 rounded-full bg-bg-surface text-text-secondary font-[family-name:var(--font-display)]"
            >
              <ElevatorStatusDot status={card.elevator_status} />
              <span className="overflow-hidden text-ellipsis whitespace-nowrap">🛗 {elevatorLabel}</span>
            </span>
          )}
          {showUnreadReply && (
            <span className="text-[10px] font-bold px-2 py-0.5 rounded-full bg-amber/12 text-[#d97706] font-[family-name:var(--font-display)]">
              💬 {t('kanban.unreadReply')}
            </span>
          )}
          {urgency && (
            <span className={cn(
              'text-[10px] font-bold px-2 py-0.5 rounded-full font-[family-name:var(--font-display)]',
              urgency.bg, urgency.text
            )}>
              {tUrgency(card.urgency!, t)}
            </span>
          )}
          {card.manager_confirmed && (
            <span className="text-[10px] font-bold px-2 py-0.5 rounded-full bg-blue/12 text-blue font-[family-name:var(--font-display)]">
              ✓ {t('kanban.confirmed')}
            </span>
          )}
        </div>
      )}
    </>
  )
}
