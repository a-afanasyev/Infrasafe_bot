import { useMutation, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '../api/client'
import { requestMediaQueryKey } from './useRequestMedia'
import { prepareForUpload } from './useRequestMediaUpload'

export interface WorkPhotoChange {
  reason: string
  /** Новое фото — замена; null — удаление. */
  file: File | null
}

/** Удаление/замена фото работ заявки (N7): DELETE / PUT …/photos/{media_id}. */
export function useWorkPhotoChange(requestNumber: string, mediaId: number) {
  const queryClient = useQueryClient()
  const url = `/api/v2/requests/${requestNumber}/photos/${mediaId}`
  return useMutation({
    mutationFn: async ({ reason, file }: WorkPhotoChange): Promise<void> => {
      if (file === null) {
        await apiClient.delete(url, { params: { reason } })
        return
      }
      const form = new FormData()
      form.append('photo', await prepareForUpload(file))
      form.append('reason', reason)
      await apiClient.put(url, form, { headers: { 'Content-Type': 'multipart/form-data' } })
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: requestMediaQueryKey(requestNumber) })
    },
  })
}
