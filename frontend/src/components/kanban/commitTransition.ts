import type { QueryClient } from '@tanstack/react-query'

import { KANBAN_QUERY_PREFIX, type KanbanColumn, type KanbanData, type RequestCard } from '../../hooks/useKanban'
import { patchRequest } from '../../hooks/useRequestMutations'
import { photosRequiredMessage } from '../../utils/photosRequired'
import type { TransitionData } from './TransitionModal'

/** Снимок доски в кэше — ровно то, что кладёт туда `useKanban`. */
export type KanbanBoardData = KanbanData

/** Перенести карточку в целевую колонку локально, до ответа сервера.
 *
 * Вынесено из `KanbanBoard.tsx` (AUD5-APIFE-8): внутри компонента этот код
 * достигался только симуляцией drag&drop, поэтому обе его ошибки — чужой ключ
 * кэша и отсутствие реконсиляции при успехе — тестами не покрывались.
 *
 * Возвращает исходный объект без изменений, если заявки на доске нет: писать
 * в кэш «ничего» безопаснее, чем угадывать.
 */
export function applyOptimisticTransition(
  old: KanbanBoardData | undefined,
  requestNumber: string,
  newStatus: string,
): KanbanBoardData | undefined {
  if (!old) return old
  const card = old.columns
    .flatMap((c: KanbanColumn) => c.requests)
    .find((r: RequestCard) => r.request_number === requestNumber)
  if (!card) return old

  // `...old`: в снимке не только колонки — без него терялись счётчики
  // специализаций, и кнопки над доской до ответа сервера показывали нули.
  return {
    ...old,
    columns: old.columns.map((col) => ({
      ...col,
      requests:
        col.status === newStatus
          ? [...col.requests, { ...card, status: newStatus }]
          : col.requests.filter(r => r.request_number !== requestNumber),
      count:
        col.status === newStatus
          ? col.count + 1
          : col.requests.some(r => r.request_number === requestNumber)
            ? col.count - 1
            : col.count,
    })),
  }
}

interface CommitTransitionArgs {
  queryClient: QueryClient
  /** Ключ, который РЕАЛЬНО читает `useKanban` — берётся из хука, не собирается заново. */
  queryKey: readonly unknown[]
  requestNumber: string
  data: TransitionData
  /**
   * `detail` сервера, если он его прислал. Раньше тело ошибки выбрасывалось
   * целиком, и осмысленные отказы («нет дежурного исполнителя со
   * специализацией X на смене прямо сейчас») превращались в generic-баннер.
   * Такой отказ штатный и частый: кнопку «Дежурный» жмут как раз тогда, когда
   * на смене никого.
   */
  onError: (detail?: string) => void
  /** Карточка из ответа PATCH. Нужна вызывающему, чтобы отметить заявку
   *  прочитанной на той версии, которую он сам же и создал переходом —
   *  `updated_at` бампается любым изменением строки, включая своё. */
  onSuccess?: (card: RequestCard | undefined) => void
}

/** Применить переход: оптимистично локально, затем PATCH, затем сверка с сервером.
 *
 * Инвалидация в `finally`, а не только в `catch` (AUD5-APIFE-8): успешный PATCH
 * тоже меняет состояние на сервере (номера, автоназначения, производные поля), и
 * полагаться на WS как на единственный путь реконсиляции нельзя — он может быть
 * мёртв, что и есть отдельный пункт AUD5-APIFE-7.
 *
 * Инвалидация идёт по ПРЕФИКСУ `['kanban']`, а не по точному ключу: варианты с
 * разными фильтрами показывают ту же заявку и обязаны обновиться тоже.
 */
export async function commitTransition({
  queryClient,
  queryKey,
  requestNumber,
  data,
  onError,
  onSuccess,
}: CommitTransitionArgs): Promise<void> {
  // A9-P3-19: in-flight рефетч доски, начатый до перехода, иначе доезжает
  // после оптимистичной записи и затирает её старым снимком.
  await queryClient.cancelQueries({ queryKey: KANBAN_QUERY_PREFIX })
  queryClient.setQueryData(queryKey, (old: KanbanBoardData | undefined) =>
    applyOptimisticTransition(old, requestNumber, data.status),
  )

  try {
    const card = await patchRequest<RequestCard | undefined>(requestNumber, data)
    onSuccess?.(card)
  } catch (err) {
    const detail = (err as { response?: { data?: { detail?: unknown } } })
      ?.response?.data?.detail
    onError(photosRequiredMessage(err) ?? (typeof detail === 'string' && detail.trim() ? detail : undefined))
  } finally {
    queryClient.invalidateQueries({ queryKey: KANBAN_QUERY_PREFIX })
  }
}
