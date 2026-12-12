import { useRef, useState } from 'react'
import { useParams, useNavigate } from 'react-router'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'
import { twaClient } from '../../twaClient'
import { useTelegramSDK } from '../../hooks/useTelegramSDK'
import { notifyError } from '../../utils/errors'
import PhotoUploader from '../../components/PhotoUploader'
import { downscaleImage } from '@/utils/downscaleImage'
import { MAX_REQUEST_TEXT_LENGTH } from '../../../constants'

export default function CompletionReport() {
  const { number } = useParams()
  const { t } = useTranslation()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { haptic } = useTelegramSDK()
  const [report, setReport] = useState('')
  const [photos, setPhotos] = useState<File[]>([])

  // Уже загруженные фото этой попытки: повтор после сбоя не шлёт их второй раз.
  const uploaded = useRef(new Set<File>())

  // Фото — категория completion_photo через общий прокси. Порядок «фото →
  // статус», как у «Готово»: раньше статус менялся первым, и при сбое загрузки
  // заявка оставалась закрытой без фотоотчёта. Теперь сбой любого фото
  // останавливает закрытие; загруженное остаётся в заявке и не дублируется.
  async function uploadPhotos(requestNumber: string): Promise<number[]> {
    const failed: number[] = []
    for (let i = 0; i < photos.length; i++) {
      if (uploaded.current.has(photos[i])) continue
      const form = new FormData()
      // Как при создании заявки: крупное сжать, HEIC/WebP — в JPEG (иначе 413/415).
      form.append('file', await downscaleImage(photos[i]))
      form.append('request_number', requestNumber)
      form.append('category', 'completion_photo')
      try {
        await twaClient.post('/api/v2/media/upload', form, {
          headers: { 'Content-Type': 'multipart/form-data' },
        })
        uploaded.current.add(photos[i])
      } catch {
        failed.push(i + 1)
      }
    }
    return failed
  }

  const completeMutation = useMutation({
    mutationFn: async () => {
      const failures = number && photos.length > 0 ? await uploadPhotos(number) : []
      if (failures.length > 0) return { failures }
      await twaClient.patch(`/api/v2/requests/${number}`, {
        status: 'Выполнена',
        completion_report: report || undefined,
      })
      return { failures }
    },
    onSuccess: ({ failures }) => {
      haptic('notification')
      queryClient.invalidateQueries({ queryKey: ['twa', 'media', number] })
      if (failures.length > 0) {
        // Заявка НЕ закрыта: остаёмся на экране, повтор дошлёт только упавшие.
        toast.error(t('photoRules.photosNotUploaded', { numbers: failures.join(', ') }))
        return
      }
      queryClient.invalidateQueries({ queryKey: ['twa', 'executor-tasks'] })
      queryClient.invalidateQueries({ queryKey: ['twa', 'request', number] })
      navigate('/twa/exec')
    },
    onError: (err: unknown) => {
      haptic('notification')
      notifyError(err, t('twa.exec.report.completeFailed'))
    },
  })

  return (
    <div className="p-4 pb-20 min-h-screen bg-gray-50 dark:bg-gray-950">
      <h1 className="text-lg font-bold text-gray-900 dark:text-gray-100 mb-4">{t('twa.exec.report.title')}</h1>

      <div className="bg-white dark:bg-gray-800 rounded-2xl p-4 border border-gray-100 dark:border-gray-700 mb-4">
        <p className="text-[12px] text-gray-500 mb-2">{t('twa.exec.report.description')}</p>
        <textarea
          value={report}
          onChange={(e) => setReport(e.target.value)}
          maxLength={MAX_REQUEST_TEXT_LENGTH}
          placeholder={t('twa.exec.report.placeholder')}
          className="w-full bg-gray-50 dark:bg-gray-900 border border-gray-200 dark:border-gray-700 rounded-xl p-3 text-[13px] min-h-[100px] resize-none focus:outline-none focus:ring-2 focus:ring-emerald-500"
        />
      </div>

      <div className="bg-white dark:bg-gray-800 rounded-2xl p-4 border border-gray-100 dark:border-gray-700 mb-4">
        <p className="text-[12px] text-gray-500 mb-2">{t('twa.exec.report.photos')}</p>
        {/* Фотоотчёт — только фото: видео уходило как completion_photo. */}
        <PhotoUploader files={photos} onChange={setPhotos} accept="image/*" />
      </div>

      <button
        onClick={() => completeMutation.mutate()}
        disabled={completeMutation.isPending}
        className="w-full bg-emerald-500 text-white py-3 rounded-xl font-semibold disabled:opacity-50"
      >
        {completeMutation.isPending ? t('common.loading') : t('twa.exec.report.submit')}
      </button>
    </div>
  )
}
