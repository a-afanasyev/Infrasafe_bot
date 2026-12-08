import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import i18n from '../i18n'
import { apiErrorCode } from '@/utils/errorMessage'
import { apiClient } from '../api/client'
import { useCan } from './useCan'

/** A12-03: запрос жителя на удаление своих данных (из бота), ждёт решения менеджера. */
export interface DeletionRequest {
  id: number
  user_id: number
  name: string | null
  phone: string | null
  requested_at: string | null
  due_at: string | null
  open_requests: number
}

const EP = '/api/v2/residents/deletion-requests'
const KEY = ['deletion-requests']

export function useDeletionRequests() {
  const allowed = useCan('residents.anonymize')
  return useQuery({
    queryKey: KEY,
    queryFn: () => apiClient.get<DeletionRequest[]>(EP).then(r => r.data),
    enabled: allowed,
    refetchInterval: 60_000,
  })
}

function refusal(error: unknown): string | undefined {
  const code = apiErrorCode(error)
  return code ? i18n.t(`residents.deletion.errors.${code}`, { defaultValue: '' }) || undefined : undefined
}

function useDecision<T>(request: (vars: T) => Promise<unknown>, successKey: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: request,
    onSuccess: () => {
      toast.success(i18n.t(successKey))
      for (const key of [KEY, ['residents'], ['residents-stats']]) {
        queryClient.invalidateQueries({ queryKey: key })
      }
    },
    onError: (error: unknown) => {
      toast.error(i18n.t('residents.deletion.toast.failed'), { description: refusal(error) })
      queryClient.invalidateQueries({ queryKey: KEY })
    },
  })
}

export function useApproveDeletion() {
  return useDecision<number>(id => apiClient.post(`${EP}/${id}/approve`), 'residents.deletion.toast.approved')
}

export function useRejectDeletion() {
  return useDecision<{ id: number; reason: string }>(
    ({ id, reason }) => apiClient.post(`${EP}/${id}/reject`, { reason }),
    'residents.deletion.toast.rejected',
  )
}
