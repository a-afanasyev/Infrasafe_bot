import { getI18n } from 'react-i18next'

/** Группы фото правила N2 (канон: `photos_required:before,after`). */
export type PhotoGroup = 'before' | 'after' | 'materials'

const PREFIX = 'photos_required:'
const KNOWN: readonly PhotoGroup[] = ['before', 'after', 'materials']

/** Недостающие группы фото из отказа сервера либо null, если отказ не об этом. */
export function missingPhotoGroups(error: unknown): PhotoGroup[] | null {
  const detail = (error as { response?: { data?: { detail?: unknown } } } | null)?.response?.data?.detail
  if (typeof detail !== 'string' || !detail.startsWith(PREFIX)) return null
  const groups = detail.slice(PREFIX.length).split(',')
  return KNOWN.filter((g) => groups.includes(g))
}

/** Отказ контроля повторов: этот файл уже приложен к другой заявке или группе. */
function isDuplicatePhoto(error: unknown): boolean {
  const response = (error as { response?: { status?: unknown; data?: { detail?: unknown } } } | null)?.response
  return response?.status === 409 && response.data?.detail === 'duplicate_photo'
}

/** Понятный текст отказа правил фото (нет обязательных / повтор) на текущем языке либо null. */
export function photosRequiredMessage(error: unknown): string | null {
  const missing = missingPhotoGroups(error)
  const work = missing?.filter((g) => g !== 'materials') ?? []
  const keys = missing
    ? [
        ...(work.length ? [`photoRules.missing.${work.length === 1 ? work[0] : 'both'}`] : []),
        ...(missing.includes('materials') ? ['photoRules.missing.materials'] : []),
      ]
    : isDuplicatePhoto(error) ? ['photoRules.duplicate'] : []
  if (!keys.length) return null
  const i18n = getI18n()
  return keys.map((key) => (i18n?.isInitialized ? i18n.t(key) : key)).join(' ')
}
