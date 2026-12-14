import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Button } from '@/components/ui/button'
import { useMaterialPhoto, useMaterialPhotoChange, type Material } from '../../features/accounting/api'

type PhotoRow = Pick<Material, 'id' | 'photo_media_id' | 'name'>

/** Фото позиции «как выглядит на складе» (data: URL — CSP запрещает blob:). */
export function MaterialPhotoImage({ row, small = false }: { row: PhotoRow; small?: boolean }) {
  const { t } = useTranslation()
  const photo = useMaterialPhoto(row)
  if (!row.photo_media_id) return <p className="text-sm text-text-secondary">{t('accounting.photo.none')}</p>
  if (photo.isError) return <p className="text-sm text-text-secondary">{t('accounting.photo.loadFailed')}</p>
  if (!photo.data) return <p className="text-sm text-text-secondary">{t('accounting.photo.loading')}</p>
  return <img src={photo.data} alt={row.name}
    className={`${small ? 'max-h-32' : 'max-h-[60vh]'} w-fit max-w-full rounded-md border border-border`} />
}

/** Загрузка/замена/удаление фото — сразу, отдельно от «Сохранить»: файл к позиции привязывает сервер. */
export function MaterialPhotoEditor({ row }: { row: PhotoRow }) {
  const { t } = useTranslation()
  const change = useMaterialPhotoChange(row.id)
  // в диалоге снимок строки: после загрузки id фото берём из ответа
  const [photoId, setPhotoId] = useState(row.photo_media_id ?? null)
  const apply = (file: File | null) =>
    change.mutate(file, { onSuccess: (saved) => setPhotoId(saved.photo_media_id ?? null) })
  return (
    <div className="flex flex-col gap-2">
      <span className="text-sm text-text-secondary">{t('accounting.photo.title')}</span>
      <MaterialPhotoImage row={{ ...row, photo_media_id: photoId }} small />
      <div className="flex flex-wrap gap-2">
        <label className="cursor-pointer rounded-md border border-border px-3 py-1.5 text-sm text-text-primary">
          <input type="file" accept="image/jpeg,image/png" className="hidden" data-testid="material-photo"
            disabled={change.isPending} onChange={(e) => {
              const file = e.target.files?.[0]
              e.target.value = ''
              if (file) apply(file)
            }} />
          {change.isPending ? t('accounting.uploading') : t(photoId ? 'accounting.photo.replace' : 'accounting.photo.add')}
        </label>
        {photoId && (
          <Button type="button" size="sm" variant="ghost" disabled={change.isPending} onClick={() => apply(null)}>
            {t('accounting.photo.remove')}
          </Button>
        )}
      </div>
    </div>
  )
}
