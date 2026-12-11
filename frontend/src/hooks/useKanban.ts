import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '../api/client'
import { useWebSocket } from './useWebSocket'
import type { ElevatorStatus } from '../types/elevators'

export interface RequestCard {
  request_number: string
  status: string
  category: string
  /** Специализация по категории (сервер: `get_specialization_for_category`). */
  specialization?: string | null
  urgency: string | null
  source: string | null
  /** От кого заявка: житель, сотрудник или система (мониторинг). */
  author_kind?: 'resident' | 'staff' | 'system' | null
  description: string | null
  address: string | null
  executor_id: number | null
  executor_name: string | null
  notes: string | null
  completion_report: string | null
  /** Причина «решено без выезда» (И4); null — обычное выполнение. */
  no_visit_reason?: string | null
  requested_materials: string | null
  return_reason: string | null
  /** Причина возврата МЕНЕДЖЕРОМ — отдельно от return_reason жителя. */
  manager_return_reason: string | null
  created_at: string
  updated_at: string | null
  manager_confirmed: boolean
  /** Модуль «Лифты» (Ф4a): привязка заявки к лифту — null у обычных заявок.
   *  label локализован сервером по `lang`, status — канон-ключ. */
  elevator_id: number | null
  elevator_label: string | null
  elevator_status: ElevatorStatus | null
}

export interface KanbanColumn {
  status: string
  count: number
  requests: RequestCard[]
}

export interface KanbanData {
  columns: KanbanColumn[]
  /** Рабочие заявки по специализациям: без «Принято» и «Отменена», без учёта фильтра. */
  specialization_counts?: Record<string, number>
}

/** Префикс кэша канбана. Инвалидация по нему накрывает все варианты фильтров. */
export const KANBAN_QUERY_PREFIX = ['kanban'] as const

/** Единственный способ собрать ключ кэша канбана.
 *
 * AUD5-APIFE-8: `KanbanBoard` писал оптимистичное обновление в захардкоженный
 * `['kanban', {}]`, который совпадает с реальным ключом только пока фильтров
 * нет. Фабрика + возврат `queryKey` из хука убирают возможность такого
 * расхождения в принципе — писать и читать больше нечем.
 */
export function kanbanQueryKey(filters: Record<string, string | undefined> = {}) {
  return [...KANBAN_QUERY_PREFIX, filters] as const
}

function fetchKanban(filters: Record<string, string | undefined>): Promise<KanbanData> {
  return apiClient.get('/api/v2/requests/kanban', { params: filters }).then((r) => r.data)
}

/** Снимок доски тем же ключом, что у `useKanban`, но без WS-подписки и
 *  автообновления — для пикеров вне канбана («Сотрудники → Назначить заявку»).
 *  Общий ключ = общий кэш и общая инвалидация по `KANBAN_QUERY_PREFIX`. */
export function useKanbanSnapshot(filters: Record<string, string | undefined> = {}) {
  return useQuery<KanbanData>({
    queryKey: kanbanQueryKey(filters),
    queryFn: () => fetchKanban(filters),
    staleTime: 30_000,
  })
}

export function useKanban(filters: Record<string, string | undefined> = {}) {
  const queryClient = useQueryClient()
  const queryKey = kanbanQueryKey(filters)

  const { data, isLoading, isError } = useQuery<KanbanData>({
    queryKey,
    queryFn: () => fetchKanban(filters),
    staleTime: 30_000,
    // Смена фильтра — новый ключ: держим прежнюю доску до ответа, а не мигаем «Загрузкой».
    placeholderData: keepPreviousData,
    // Страховка к WS: доска обязана показать ответ жителя на уточнение даже
    // если сокет мёртв (AUD5-APIFE-7). Минута — компромисс между свежестью
    // индикаторов и нагрузкой.
    refetchInterval: 60_000,
  })

  useWebSocket('kanban', (event) => {
    if (['request.created', 'request.status_changed', 'request.assigned', 'request.updated'].includes(event.type)) {
      queryClient.invalidateQueries({ queryKey: KANBAN_QUERY_PREFIX })
    }
  })

  return {
    columns: data?.columns ?? [],
    specializationCounts: data?.specialization_counts ?? {},
    isLoading, isError, queryKey,
  }
}
