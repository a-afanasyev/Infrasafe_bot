import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { isAxiosError } from 'axios'
import i18n from '../i18n'
import { apiClient } from '../api/client'
import { safeErrorMessage } from '@/utils/errorMessage'

export type MonitoredGroupKind = 'residents' | 'staff'

export interface MonitoredGroup {
  id: number
  chat_id: number
  title?: string | null
  kind: MonitoredGroupKind
  is_active: boolean
  /** Тег-режим: бот обрабатывает только сообщения с #заявка/#ariza */
  require_tag: boolean
  /** Группа-форум: приём только из этой темы; null — все темы */
  topic_id?: number | null
  created_at?: string | null
  updated_at?: string | null
}

export interface MonitoredGroupListResponse {
  items: MonitoredGroup[]
  total: number
}

export interface MonitoredGroupCreateBody {
  chat_id: number
  title?: string
  kind: MonitoredGroupKind
  require_tag?: boolean
  topic_id?: number
}

export interface MonitoredGroupUpdateBody {
  is_active?: boolean
  title?: string
  kind?: MonitoredGroupKind
  require_tag?: boolean
  /** null снимает привязку к теме */
  topic_id?: number | null
}

/**
 * Номер темы из ввода менеджера: число, ссылка на тему
 * (t.me/c/<группа>/<тема>) или на сообщение из неё
 * (t.me/c/<группа>/<тема>/<сообщение>); вместо c/<группа> бывает имя группы.
 * Пусто → null (все темы); мусор или ссылка из другой группы → undefined.
 * `chatId` — id группы из реестра (−100…): по нему ловится чужая ссылка.
 */
export function parseTopicInput(
  raw: string,
  chatId?: number | string,
): number | null | undefined {
  const value = raw.trim()
  if (value === '') return null
  // (?!c\/) — иначе в t.me/c/<группа>/… буква «c» читается как имя группы
  const link = value.match(/t\.me\/(?:c\/(\d+)|(?!c\/)[A-Za-z0-9_]+)\/(\d+)/)
  const linkChat = link?.[1]
  if (linkChat && chatId !== undefined && String(chatId) !== `-100${linkChat}`) {
    return undefined
  }
  // старый вид ссылки: t.me/c/<группа>/<сообщение>?thread=<тема>
  const fromQuery = value.match(/t\.me\/\S*[?&]thread=(\d+)/)
  const digits = fromQuery?.[1] ?? link?.[2] ?? (/^\d+$/.test(value) ? value : null)
  if (digits === null) return undefined
  const id = Number.parseInt(digits, 10)
  // от 2: тема 1 — «General», у её сообщений номера темы нет
  return id >= 2 && id <= 2_147_483_647 ? id : undefined
}

const QUERY_KEY = ['monitored-groups']

export function useMonitoredGroups() {
  return useQuery<MonitoredGroupListResponse>({
    queryKey: QUERY_KEY,
    queryFn: () => apiClient.get('/api/v2/monitored-groups').then((r) => r.data),
    staleTime: 30_000,
  })
}

export function useCreateMonitoredGroup() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (body: MonitoredGroupCreateBody) =>
      apiClient.post('/api/v2/monitored-groups', body).then((r) => r.data),
    onSuccess: () => {
      toast.success(i18n.t('groups.added'))
      queryClient.invalidateQueries({ queryKey: QUERY_KEY })
    },
    onError: (error: unknown) => {
      // 409 — дубль chat_id: отдельное человеческое сообщение вместо сырого detail
      const duplicate = isAxiosError(error) && error.response?.status === 409
      toast.error(
        i18n.t(duplicate ? 'groups.duplicate' : 'groups.addFailed'),
        duplicate ? undefined : { description: safeErrorMessage(error, 'Error') },
      )
    },
  })
}

export function useUpdateMonitoredGroup() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ id, body }: { id: number; body: MonitoredGroupUpdateBody }) =>
      apiClient.patch(`/api/v2/monitored-groups/${id}`, body).then((r) => r.data),
    onSuccess: () => {
      toast.success(i18n.t('groups.updated'))
      queryClient.invalidateQueries({ queryKey: QUERY_KEY })
    },
    onError: (error: unknown) => {
      toast.error(i18n.t('groups.updateFailed'), {
        description: safeErrorMessage(error, 'Error'),
      })
    },
  })
}

export function useDeleteMonitoredGroup() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (id: number) => apiClient.delete(`/api/v2/monitored-groups/${id}`),
    onSuccess: () => {
      toast.success(i18n.t('groups.deleted'))
      queryClient.invalidateQueries({ queryKey: QUERY_KEY })
    },
    onError: (error: unknown) => {
      toast.error(i18n.t('groups.deleteFailed'), {
        description: safeErrorMessage(error, 'Error'),
      })
    },
  })
}
