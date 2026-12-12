import { useState, useEffect } from 'react'
import { useTranslation } from 'react-i18next'
import { ImageOff, X as XIcon } from 'lucide-react'
import { useCan } from '../../hooks/useCan'
import { useMediaBlob, useRequestMediaList, type MediaItem } from '../../hooks/useRequestMedia'
import { BEFORE_ACCEPT, useRequestMediaUpload } from '../../hooks/useRequestMediaUpload'
import MediaUploadTile from './MediaUploadTile'
import WorkPhotoEditor from './WorkPhotoEditor'

// Категории фотоотчёта — зеркалят FileCategories media-прокси (SEC-021 whitelist).
const COMPLETION_CATEGORIES = new Set(['completion_photo', 'completion_video', 'completion_document'])
const BEFORE_CATEGORY = 'before_photo'
const MATERIALS_CATEGORY = 'materials_photo'

/**
 * Медиа карточки заявки: фото заявки + фотоотчёт (менеджер может дозагрузить).
 * Раздел скрывается, если медиа нет и грузить некому.
 *
 * Байты грузятся через apiClient и конвертируются в data: URL (CSP запрещает
 * blob: в img-src) — без этого фото к заявке не отображались на канбане вовсе.
 */
export default function RequestMedia({ requestNumber }: { requestNumber: string }) {
  const { t } = useTranslation()
  const [lightboxId, setLightboxId] = useState<number | null>(null)
  // Менеджер прикладывает и фото заявки (проблема пришла по телефону, фото —
  // в мессенджер), и фотоотчёт (та же пара ролей, что и остальные менеджерские
  // мутации заявки; backend-гейт — check_request_access).
  const canUpload = useCan('requests.photos.attach')

  const { data: items = [], isError } = useRequestMediaList(requestNumber)

  const uploadRequest = useRequestMediaUpload({ requestNumber, kind: 'request' })

  const requestItems = items.filter((m) => !COMPLETION_CATEGORIES.has(m.category ?? '')
    && m.category !== BEFORE_CATEGORY && m.category !== MATERIALS_CATEGORY)

  // Сбой media-service — не «фото нет»: прокси отвечает ошибкой, а не [].
  if (items.length === 0 && !canUpload && !isError) return null

  return (
    <div className="flex flex-col gap-3">
      {isError && <div className="text-[12px] text-red">{t('kanban.mediaListError')}</div>}
      {(requestItems.length > 0 || canUpload) && (
        <div>
          <div className="text-[11px] font-bold text-text-muted uppercase tracking-wide font-[family-name:var(--font-display)] mb-2">
            {t('kanban.photos')}
          </div>
          <div className="flex flex-wrap gap-2">
            {requestItems.map((m) => (
              <MediaThumb key={m.id} id={m.id} isVideo={m.file_type === 'video'} onOpen={() => setLightboxId(m.id)} />
            ))}
            {canUpload && (
              <MediaUploadTile
                label={t('kanban.addRequestPhotos')}
                testId="request-upload-input"
                disabled={uploadRequest.isPending}
                onFiles={(files) => uploadRequest.mutate(files)}
              />
            )}
          </div>
        </div>
      )}
      <WorkPhotoGroups requestNumber={requestNumber} items={items} onOpen={setLightboxId} />
      {lightboxId !== null && (
        <MediaLightbox key={lightboxId} id={lightboxId} onClose={() => setLightboxId(null)} />
      )}
    </div>
  )
}

const SECTION_TITLE = 'text-[11px] font-bold text-text-muted uppercase tracking-wide font-[family-name:var(--font-display)] mb-2'

/**
 * Фото работ: «до» и фотоотчёт, с дозагрузкой. Общий блок карточки заявки и
 * модалки перевода в «Выполнена» — менеджер прикладывает фото за мастера ДО
 * смены статуса (правило фото: сервер без них откажет). Фото уходят сразу при
 * выборе, подтверждение перехода их не ждёт и не теряет.
 */
export function WorkPhotoUpload({ requestNumber }: { requestNumber: string }) {
  const { data: items = [] } = useRequestMediaList(requestNumber)
  return <WorkPhotoGroups requestNumber={requestNumber} items={items} />
}

interface WorkPhotoGroupsProps {
  requestNumber: string
  /** Список — пропсом: второй наблюдатель того же запроса внутри карточки
   *  перемонтировался бы при ошибке списка и зацикливал перезапрос. */
  items: MediaItem[]
  onOpen?: (id: number) => void
}

function WorkPhotoGroups({ requestNumber, items, onOpen }: WorkPhotoGroupsProps) {
  const { t } = useTranslation()
  const canUpload = useCan('requests.photos.attach')
  // «До» за мастера — решение менеджера (сервер: management.decide).
  const canUploadBefore = useCan('management.decide')
  const uploadBefore = useRequestMediaUpload({ requestNumber, kind: 'before' })
  const uploadCompletion = useRequestMediaUpload({ requestNumber, kind: 'completion' })
  const uploadMaterials = useRequestMediaUpload({ requestNumber, kind: 'materials' })

  const beforeItems = items.filter((m) => m.category === BEFORE_CATEGORY)
  const completionItems = items.filter((m) => COMPLETION_CATEGORIES.has(m.category ?? ''))
  const materialsItems = items.filter((m) => m.category === MATERIALS_CATEGORY)
  // Удалить/заменить фото работ (N7) — менеджер; фото, а не видео.
  const canManagePhotos = useCan('requests.photos.manage')
  const [editingId, setEditingId] = useState<number | null>(null)
  const thumb = (m: MediaItem) => (
    <div key={m.id} className="relative">
      <MediaThumb
        id={m.id}
        isVideo={m.file_type === 'video'}
        byManager={m.uploaded_by_manager}
        onOpen={() => onOpen?.(m.id)}
      />
      {canManagePhotos && m.file_type !== 'video' && (
        <button
          type="button"
          aria-label={t('photoRules.change.open')}
          title={t('photoRules.change.open')}
          onClick={() => setEditingId(m.id)}
          className="absolute top-0.5 right-0.5 w-5 h-5 rounded-full bg-black/60 text-white flex items-center justify-center"
        >
          <XIcon size={12} />
        </button>
      )}
    </div>
  )

  return (
    <>
      {(beforeItems.length > 0 || canUploadBefore) && (
        <div data-testid="before-photos">
          <div className={SECTION_TITLE}>{t('kanban.beforePhotos')}</div>
          <div className="flex flex-wrap gap-2">
            {beforeItems.map(thumb)}
            {canUploadBefore && (
              <MediaUploadTile
                label={t('photoRules.addBeforePhotos')}
                testId="before-upload-input"
                accept={BEFORE_ACCEPT}
                disabled={uploadBefore.isPending}
                onFiles={(files) => uploadBefore.mutate(files)}
              />
            )}
          </div>
        </div>
      )}
      {(completionItems.length > 0 || canUpload) && (
        <div data-testid="completion-photos">
          <div className={SECTION_TITLE}>{t('kanban.completionPhotos')}</div>
          <div className="flex flex-wrap gap-2">
            {completionItems.map(thumb)}
            {canUpload && (
              <MediaUploadTile
                label={t('kanban.addWorkPhotos')}
                testId="completion-upload-input"
                accept={BEFORE_ACCEPT}
                disabled={uploadCompletion.isPending}
                onFiles={(files) => uploadCompletion.mutate(files)}
              />
            )}
          </div>
        </div>
      )}
      {(materialsItems.length > 0 || canUploadBefore) && (
        <div data-testid="materials-photos">
          <div className={SECTION_TITLE}>{t('kanban.materialsPhotos')}</div>
          <div className="flex flex-wrap gap-2">
            {materialsItems.map(thumb)}
            {canUploadBefore && (
              <MediaUploadTile
                label={t('photoRules.addMaterialsPhotos')}
                testId="materials-upload-input"
                accept={BEFORE_ACCEPT}
                disabled={uploadMaterials.isPending}
                onFiles={(files) => uploadMaterials.mutate(files)}
              />
            )}
          </div>
        </div>
      )}
      {editingId !== null && (
        <WorkPhotoEditor
          key={editingId}
          requestNumber={requestNumber}
          mediaId={editingId}
          onClose={() => setEditingId(null)}
        />
      )}
    </>
  )
}

function MediaThumb({ id, isVideo, byManager, onOpen }: { id: number; isVideo: boolean; byManager?: boolean; onOpen: () => void }) {
  const { t } = useTranslation()
  // FE-11: cache the blob data-URL by media id (shared queryKey with the
  // lightbox) so re-opening the modal or the viewer doesn't re-download.
  const { data: url, isError: errored } = useMediaBlob(id)

  if (errored) {
    return (
      <div className="w-20 h-20 rounded-lg border border-border-default bg-bg-surface flex items-center justify-center text-text-secondary" title={t('kanban.mediaError')}>
        <ImageOff size={18} />
      </div>
    )
  }
  return (
    <button
      type="button"
      onClick={onOpen}
      className="relative w-20 h-20 rounded-lg overflow-hidden border border-border-default bg-bg-surface"
    >
      {url ? (
        isVideo ? (
          <video src={url} className="w-full h-full object-cover" muted />
        ) : (
          <img src={url} alt="" className="w-full h-full object-cover" />
        )
      ) : (
        <div className="w-full h-full animate-pulse bg-bg-surface" />
      )}
      {isVideo && (
        <span className="absolute inset-0 flex items-center justify-center text-white text-lg drop-shadow">▶</span>
      )}
      {byManager && (
        <span
          title={t('photoRules.uploadedByManager')}
          aria-label={t('photoRules.uploadedByManager')}
          className="absolute bottom-0 inset-x-0 bg-black/60 text-white text-[9px] leading-tight py-0.5 text-center"
        >
          {t('photoRules.uploadedByManager')}
        </span>
      )}
    </button>
  )
}

function MediaLightbox({ id, onClose }: { id: number; onClose: () => void }) {
  // FE-11: reuse the cached blob (shared media-blob key) — opening the
  // viewer for a thumb that already loaded is instant, no re-download.
  const { data: url, isError } = useMediaBlob(id)
  const isVideo = url?.startsWith('data:video') ?? false

  useEffect(() => {
    if (isError) onClose()
  }, [isError, onClose])

  return (
    <div
      className="fixed inset-0 z-[60] bg-black/85 flex items-center justify-center p-4"
      onClick={onClose}
    >
      <button
        type="button"
        onClick={onClose}
        className="absolute top-4 right-4 w-9 h-9 rounded-full bg-white/15 text-white flex items-center justify-center"
      >
        <XIcon size={18} />
      </button>
      {url && (
        isVideo ? (
          <video src={url} controls autoPlay className="max-w-full max-h-[85vh] rounded-lg" onClick={(e) => e.stopPropagation()} />
        ) : (
          <img src={url} alt="" className="max-w-full max-h-[85vh] rounded-lg object-contain" onClick={(e) => e.stopPropagation()} />
        )
      )}
    </div>
  )
}
