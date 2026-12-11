import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useSearchParams } from 'react-router'
import {
  DndContext,
  DragOverlay,
  type DragEndEvent,
  type DragStartEvent,
  type DragOverEvent,
  closestCenter,
  PointerSensor,
  useSensor,
  useSensors,
} from '@dnd-kit/core'
import { useKanban, type RequestCard as TCard } from '../../hooks/useKanban'
import { useCan } from '../../hooks/useCan'
import KanbanColumn from './KanbanColumn'
import RequestCard from './RequestCard'
import TransitionModal, { type TransitionData } from './TransitionModal'
import SpecializationFilter from './SpecializationFilter'
import { SPECIALIZATIONS } from '@/constants/specializations'
import { commitTransition as doCommitTransition } from './commitTransition'
import { useQueryClient } from '@tanstack/react-query'
import { useSeenRequests } from '../../hooks/useSeenRequests'
import {
  MODAL_STATUSES,
  KANBAN_STATUSES,
  resolveTargetStatus,
  isTransitionAllowed,
  inProgressNeedsExecutorModal,
  needsReturnReasonModal,
} from './transitions'

// Колонки, где отслеживается «непрочитанное». Остальные не подсвечиваем:
// «В работе» меняется постоянно и точка там означала бы только шум.
const UNREAD_TRACKED_STATUSES = new Set(['Уточнение', 'Закуп'])

interface PendingTransition {
  requestNumber: string
  newStatus: string
  /** Возврат в работу: модалка спрашивает причину, а не исполнителя. */
  sourceStatus?: string
  /** Категория заявки — пикер исполнителя покажет только подходящих. */
  category?: string
}

interface Props {
  onCardClick: (requestNumber: string) => void
}

export default function KanbanBoard({ onCardClick }: Props) {
  const { t } = useTranslation()
  // Фильтр по специализации живёт в адресе (`?spec=plumber,electrician`): ссылку
  // можно переслать, а F5 не сбрасывает выбор. Неизвестные значения отбрасываются.
  const [searchParams, setSearchParams] = useSearchParams()
  const selectedSpecs = useMemo(
    () => (searchParams.get('spec') ?? '').split(',').filter((s) => (SPECIALIZATIONS as readonly string[]).includes(s)),
    [searchParams],
  )
  const specParam = selectedSpecs.join(',') || undefined
  const { columns, specializationCounts, isLoading, isError, queryKey } = useKanban({ specialization: specParam })
  const setSelectedSpecs = (next: string[]) => {
    const params = new URLSearchParams(searchParams)
    if (next.length) params.set('spec', next.join(','))
    else params.delete('spec')
    setSearchParams(params, { replace: true })
  }
  const queryClient = useQueryClient()
  const [activeDragStatus, setActiveDragStatus] = useState<string | null>(null)
  const [activeCard, setActiveCard] = useState<TCard | null>(null)
  const [overColumnId, setOverColumnId] = useState<string | null>(null)
  const [overItemId, setOverItemId] = useState<string | null>(null)
  const [pendingTransition, setPendingTransition] = useState<PendingTransition | null>(null)
  const [transitionError, setTransitionError] = useState<string | null>(null)
  const { isUnread, markSeen } = useSeenRequests()

  // Индикаторы считаем один раз на доску: вниз идёт множество номеров, колонки
  // и карточки остаются презентационными. Отслеживаем только те колонки, где
  // менеджеру важно увидеть обновление: ответ жителя на уточнение и новая
  // заявка на закуп.
  const unreadNumbers = useMemo(() => {
    const result = new Set<string>()
    for (const col of columns) {
      if (!UNREAD_TRACKED_STATUSES.has(col.status)) continue
      for (const card of col.requests) {
        if (isUnread(card.request_number, card.updated_at, card.created_at)) {
          result.add(card.request_number)
        }
      }
    }
    return result
  }, [columns, isUnread])

  // Перенос между колонками — решение менеджера; инженер и admin доску только смотрят.
  const canMove = useCan('management.decide')
  const pointer = useSensor(PointerSensor, { activationConstraint: { distance: 20 } })
  const sensors = useSensors(...(canMove ? [pointer] : []))

  const handleDragStart = (event: DragStartEvent) => {
    const requestNumber = String(event.active.id)
    const sourceCol = columns.find(col =>
      col.requests.some(r => r.request_number === requestNumber),
    )
    setActiveDragStatus(sourceCol?.status ?? null)
    const card = sourceCol?.requests.find(r => r.request_number === requestNumber) ?? null
    setActiveCard(card)
  }

  const handleDragOver = (event: DragOverEvent) => {
    const { over } = event
    if (!over) {
      setOverColumnId(null)
      setOverItemId(null)
      return
    }
    const overId = String(over.id)
    const targetStatus = resolveTargetStatus(overId, columns)
    setOverColumnId(targetStatus)
    // If hovering over a specific card (not a column droppable), track it
    setOverItemId(KANBAN_STATUSES.has(overId) ? null : overId)
  }

  const handleDragEnd = (event: DragEndEvent) => {
    const { active, over } = event
    setActiveDragStatus(null)
    setActiveCard(null)
    setOverColumnId(null)
    setOverItemId(null)
    if (!over || active.id === over.id) return

    const requestNumber = String(active.id)
    const newStatus = resolveTargetStatus(String(over.id), columns)
    if (!newStatus) return

    const sourceCol = columns.find(col =>
      col.requests.some(r => r.request_number === requestNumber),
    )
    if (!sourceCol) return
    if (!isTransitionAllowed(sourceCol.status, newStatus)) return

    if (MODAL_STATUSES.has(newStatus)) {
      const card = columns.flatMap(c => c.requests).find(r => r.request_number === requestNumber)
      // 'В работе': модалка выбора исполнителя нужна только при назначении из
      // «Новая» или «Уточнение» без исполнителя (правило — inProgressNeedsExecutorModal).
      // Иначе это resume/return — коммитим напрямую (executor_id там → 422).
      if (newStatus === 'В работе') {
        // Возврат из приёмочных статусов обязан нести причину (ядро иначе даёт
        // 422), а resume из «Закуп»/«Уточнение» — наоборот, причины не примет.
        if (needsReturnReasonModal(sourceCol.status, newStatus)) {
          setPendingTransition({ requestNumber, newStatus, sourceStatus: sourceCol.status })
          return
        }
        if (!inProgressNeedsExecutorModal(sourceCol.status, Boolean(card?.executor_id))) {
          commitTransition(requestNumber, { status: newStatus })
          return
        }
      }
      setPendingTransition({ requestNumber, newStatus, category: card?.category })
    } else {
      commitTransition(requestNumber, { status: newStatus })
    }
  }

  const commitTransition = (requestNumber: string, data: TransitionData) =>
    // Тело вынесено в модуль (AUD5-APIFE-8): внутри компонента оно достигалось
    // только симуляцией drag&drop и потому оставалось непокрытым.
    doCommitTransition({
      queryClient,
      queryKey,
      requestNumber,
      data,
      onError: (detail) => {
        // Текст сервера, если он есть: отказ «нет дежурного на смене» менеджеру
        // надо прочитать, а не угадывать по generic-баннеру.
        setTransitionError(detail ?? t('errors.transitionFailed'))
        setTimeout(() => setTransitionError(null), 6000)
      },
      // `updated_at` бампает onupdate на самой колонке, поэтому собственный
      // drag менеджера в «Уточнение»/«Закуп» иначе сразу зажёг бы точку на
      // карточке, которую он только что туда перетащил.
      onSuccess: (card) => markSeen(requestNumber, card?.updated_at ?? null),
    })

  const handleTransitionConfirm = (data: TransitionData) => {
    if (pendingTransition) {
      commitTransition(pendingTransition.requestNumber, data)
      setPendingTransition(null)
    }
  }

  if (isLoading) {
    return (
      <div className="p-8 text-center text-text-muted font-[family-name:var(--font-body)]">
        {t('common.loading')}
      </div>
    )
  }

  if (isError) {
    return (
      <div className="p-8 text-center text-red-500 font-[family-name:var(--font-body)]">
        {t('common.error')}
      </div>
    )
  }

  return (
    <>
      <SpecializationFilter selected={selectedSpecs} counts={specializationCounts} onChange={setSelectedSpecs} />
      {transitionError && (
        <div className="mb-2 px-3.5 py-2.5 bg-red/10 border border-red/25 text-red text-[13px] rounded-sm font-[family-name:var(--font-body)]">
          {transitionError}
        </div>
      )}
      <DndContext
        sensors={sensors}
        collisionDetection={closestCenter}
        onDragStart={handleDragStart}
        onDragOver={handleDragOver}
        onDragEnd={handleDragEnd}
      >
        {/* Внешний div скроллит всю доску; внутренний min-h-full + items-stretch тянут
            все колонки до высоты самой длинной, чтобы sticky-заголовки (top-0) держались
            даже у пустых/коротких колонок до самого низа прокрутки. */}
        <div className="kanban-hscroll min-h-0 flex-1 overflow-auto pb-2.5">
          <div className="flex min-h-full items-stretch gap-2.5">
            {columns.map((col) => (
              <KanbanColumn
                key={col.status}
                column={col}
                onCardClick={onCardClick}
                activeDragStatus={activeDragStatus}
                overColumnId={overColumnId}
                overItemId={overItemId}
                unreadNumbers={unreadNumbers}
              />
            ))}
          </div>
        </div>

        <DragOverlay dropAnimation={null}>
          {activeCard ? (
            <div className="w-[236px] rotate-[2deg] scale-105 opacity-90">
              <RequestCard card={activeCard} onClick={() => {}} isOverlay />
            </div>
          ) : null}
        </DragOverlay>
      </DndContext>

      {pendingTransition && (
        <TransitionModal
          sourceStatus={pendingTransition.sourceStatus}
          requestNumber={pendingTransition.requestNumber}
          targetStatus={pendingTransition.newStatus}
          category={pendingTransition.category ?? null}
          onConfirm={handleTransitionConfirm}
          onCancel={() => setPendingTransition(null)}
        />
      )}
    </>
  )
}
