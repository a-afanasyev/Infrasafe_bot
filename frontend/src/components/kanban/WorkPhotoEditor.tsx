import { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'
import { BEFORE_ACCEPT } from '../../hooks/useRequestMediaUpload'
import { useWorkPhotoChange } from '../../hooks/useWorkPhotoChange'
import { safeErrorMessage } from '@/utils/errorMessage'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'

/** Коды отказа API удаления/замены фото → ключи текста (photoRules.change.*). */
const REFUSAL_KEYS = new Set([
  'not_allowed', 'photo_not_found', 'invalid_status', 'last_required_photo',
  'photo_published', 'same_photo', 'media_unavailable',
])
const REASON_MIN = 3
const REASON_MAX = 255

interface Props {
  requestNumber: string
  mediaId: number
  onClose: () => void
}

/**
 * Удаление и замена фото работ менеджером (N7): причина обязательна, фото уходит
 * в архив, действие пишется в журнал. В выполненной заявке последнее фото
 * обязательной группы сервер отдаёт только на замену.
 */
export default function WorkPhotoEditor({ requestNumber, mediaId, onClose }: Props) {
  const { t } = useTranslation()
  const fileRef = useRef<HTMLInputElement>(null)
  const [reason, setReason] = useState('')
  const change = useWorkPhotoChange(requestNumber, mediaId)

  const submit = (file: File | null) =>
    change.mutate({ reason: reason.trim(), file }, {
      onSuccess: () => {
        toast.success(t(file === null ? 'photoRules.change.removed' : 'photoRules.change.replaced'))
        onClose()
      },
      onError: (error: unknown) => {
        const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
        toast.error(typeof detail === 'string' && REFUSAL_KEYS.has(detail)
          ? t(`photoRules.change.${detail}`)
          : safeErrorMessage(error, t('photoRules.change.failed')))
      },
    })

  const ready = reason.trim().length >= REASON_MIN && !change.isPending

  return (
    <div className="flex flex-col gap-2 rounded-lg border border-border-default p-2.5" data-testid="work-photo-editor">
      <Textarea
        className="min-h-[60px]"
        placeholder={t('photoRules.change.reasonPlaceholder')}
        value={reason}
        onChange={(e) => setReason(e.target.value)}
        maxLength={REASON_MAX}
        autoFocus
      />
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" disabled={!ready} onClick={() => submit(null)}>
          {t('photoRules.change.remove')}
        </Button>
        <Button size="sm" variant="outline" disabled={!ready} onClick={() => fileRef.current?.click()}>
          {t('photoRules.change.replace')}
        </Button>
        <Button size="sm" variant="ghost" onClick={onClose}>{t('common.cancel')}</Button>
      </div>
      <input
        ref={fileRef}
        type="file"
        accept={BEFORE_ACCEPT}
        className="hidden"
        data-testid="work-photo-replace-input"
        onChange={(e) => {
          const file = e.target.files?.[0]
          e.target.value = ''
          if (file) submit(file)
        }}
      />
    </div>
  )
}
