import { useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { Camera, Trash2 } from 'lucide-react'
import { toast } from 'sonner'
import { twaClient } from '../twaClient'
import { notifyError } from '../utils/errors'
import WasteForm from './WasteForm'
import { downscaleImage } from '@/utils/downscaleImage'
import { detailOf, newIdempotencyKey } from '../simple/queue/policy'

const DOWNSCALE = { maxDimension: 1280, thresholdBytes: 400_000 }
const UPLOAD_TIMEOUT_MS = 60_000

export interface MaterialLine {
  line_id: string
  kind?: string
  material_id: number | null
  material_name: string
  unit: string | null
  qty: string
  state: string
}

interface CatalogItem {
  id: number
  name: string
  unit: string
  is_integer: boolean
  free_qty: string
}

interface Props {
  requestNumber: string
  status: string
  canEdit: boolean
  /** Житель: только итог (списано и «нет в справочнике»), без черновика мастера. */
  finalOnly?: boolean
  /** `need` — потребность для «Закупа» (D1): форма только в «Закупе», без фото и обрезков. */
  kind?: 'used' | 'need'
}

const EDITABLE = new Set(['В работе', 'Закуп'])
const OTHER = 'other'
const FINAL_STATES = new Set(['posted', 'unresolved', 'old_stock'])

/** Число без хвостовых нулей: «2.500» → «2.5». */
const fmtQty = (qty: string) => String(Number(qty))

/**
 * «Материалы» заявки мастера («Материалы v2», Р25): черновик расхода. На
 * «Готово» черновик проводится в учёте сам; цен мастер не видит (R4).
 * Справочник отвечает 404, когда учёт выключен, — тогда блок редактирования
 * не показываем, а уже записанные строки (если есть) остаются видны.
 */
export default function MaterialsCard({ requestNumber, status, canEdit, finalOnly = false, kind = 'used' }: Props) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const base = `/api/v2/requests/${encodeURIComponent(requestNumber)}/materials`
  const [materialId, setMaterialId] = useState('')
  const [name, setName] = useState('')
  const [qty, setQty] = useState('')

  const lines = useQuery<MaterialLine[]>({
    queryKey: ['twa', 'materials', requestNumber],
    queryFn: () => twaClient.get(base).then((r) => r.data),
  })
  const need = kind === 'need'
  const editable = canEdit && (need ? status === 'Закуп' : EDITABLE.has(status))
  const catalog = useQuery<CatalogItem[]>({
    queryKey: ['twa', 'materials-catalog', requestNumber],
    queryFn: () =>
      twaClient.get('/api/v2/accounting/catalog', { params: { request_number: requestNumber } }).then((r) => r.data),
    enabled: editable,
    retry: false,
  })

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ['twa', 'materials', requestNumber] })
    void queryClient.invalidateQueries({ queryKey: ['twa', 'materials-catalog', requestNumber] })
  }
  const add = useMutation({
    mutationFn: () =>
      twaClient.post(base, {
        ...(materialId === OTHER ? { name: name.trim() } : { material_id: Number(materialId) }),
        qty: qty.trim().replace(',', '.'),
        kind,
      }),
    onSuccess: () => {
      setQty('')
      setName('')
      refresh()
    },
    onError: (err) => notifyError(err, t('twa.exec.materials.addFailed')),
  })
  const photoInput = useRef<HTMLInputElement>(null)
  const photo = useMutation({
    // Фото материалов (N2): обязательно для «Готово», если материалы внесены. Ключ — на файл.
    mutationFn: async (file: File) => {
      const form = new FormData()
      form.append('photo', await downscaleImage(file, DOWNSCALE))
      form.append('idempotency_key', newIdempotencyKey())
      return twaClient.post(`/api/v2/requests/${encodeURIComponent(requestNumber)}/materials-photo`, form,
        { timeout: UPLOAD_TIMEOUT_MS })
    },
    onSuccess: () => {
      toast.success(t('twa.exec.materials.photoSent'))
      void queryClient.invalidateQueries({ queryKey: ['twa', 'media', requestNumber] })
    },
    onError: (err) => notifyError(err, t(detailOf(err) === 'materials_photo_limit'
      ? 'twa.exec.materials.photoLimit' : 'twa.exec.materials.photoFailed')),
  })
  const remove = useMutation({
    mutationFn: (lineId: string) => twaClient.delete(`${base}/${lineId}`),
    onSuccess: refresh,
    onError: (err) => notifyError(err, t('twa.exec.materials.removeFailed')),
  })

  const items = (lines.data ?? []).filter((line) => (line.kind === 'need') === need
    && (!finalOnly || FINAL_STATES.has(line.state)))
  const showForm = editable && catalog.isSuccess
  if (items.length === 0 && !showForm) return null
  const picked = catalog.data?.find((c) => String(c.id) === materialId)
  const value = qty.trim().replace(',', '.')
  const ready = /^\d{1,6}(\.\d{1,3})?$/.test(value) && Number(value) > 0 && (materialId === OTHER ? name.trim().length >= 2 : !!picked)

  return (
    <div className="bg-white dark:bg-gray-800 rounded-2xl p-4 border border-gray-100 dark:border-gray-700 mb-3">
      <p className="font-semibold text-[12px] text-gray-900 dark:text-gray-100 mb-2">
        {t(need ? 'twa.exec.materials.needTitle' : 'twa.exec.materials.title')}
      </p>
      {items.length > 0 && (
        <ul className="space-y-1 mb-2" data-testid="materials-lines">
          {items.map((line) => (
            <li key={line.line_id} className="flex items-center justify-between gap-2 text-[13px]">
              <span className="text-gray-700 dark:text-gray-300 min-w-0">
                {line.material_name} — {fmtQty(line.qty)} {line.unit ?? ''}
                {line.material_id === null && (
                  <span className="ml-1 text-[11px] text-amber-600">({t('twa.exec.materials.notInCatalog')})</span>
                )}
                {line.state === 'posted' && (
                  <span className="ml-1 text-[11px] text-emerald-600">({t('twa.exec.materials.posted')})</span>
                )}
                {line.kind === 'waste' && (
                  <span className="ml-1 text-[11px] text-amber-600">({t(`twa.exec.materials.wasteState.${line.state}`)})</span>
                )}
              </span>
              {showForm && line.state === 'draft' && (
                <button
                  type="button"
                  aria-label={t('twa.exec.materials.remove')}
                  className="text-gray-400 p-1"
                  disabled={remove.isPending}
                  onClick={() => remove.mutate(line.line_id)}
                >
                  <Trash2 size={16} />
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {showForm && (
        <div className="flex flex-col gap-2">
          <select
            aria-label={t('twa.exec.materials.pick')}
            className="w-full rounded-xl border border-gray-200 dark:border-gray-600 bg-transparent p-2 text-[13px]"
            value={materialId}
            onChange={(e) => setMaterialId(e.target.value)}
          >
            <option value="">{t('twa.exec.materials.pick')}</option>
            {catalog.data?.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name} ({t('twa.exec.materials.free', { qty: fmtQty(c.free_qty), unit: c.unit })})
              </option>
            ))}
            <option value={OTHER}>{t('twa.exec.materials.notInCatalog')}</option>
          </select>
          {materialId === OTHER && (
            <input
              aria-label={t('twa.exec.materials.name')}
              placeholder={t('twa.exec.materials.name')}
              maxLength={300}
              className="w-full rounded-xl border border-gray-200 dark:border-gray-600 bg-transparent p-2 text-[13px]"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          )}
          <div className="flex gap-2">
            <input
              aria-label={t('twa.exec.materials.qty')}
              placeholder={picked ? `${t('twa.exec.materials.qty')}, ${picked.unit}` : t('twa.exec.materials.qty')}
              inputMode={picked?.is_integer ? 'numeric' : 'decimal'}
              className="flex-1 rounded-xl border border-gray-200 dark:border-gray-600 bg-transparent p-2 text-[13px]"
              value={qty}
              onChange={(e) => setQty(e.target.value)}
            />
            <button
              type="button"
              className="rounded-xl bg-emerald-500 text-white px-4 text-[13px] disabled:opacity-50"
              disabled={!ready || add.isPending}
              onClick={() => add.mutate()}
            >
              {t('twa.exec.materials.add')}
            </button>
          </div>
          <p className="text-[11px] text-gray-400">{t(need ? 'twa.exec.materials.needHint' : 'twa.exec.materials.hint')}</p>
        </div>
      )}
      {!need && editable && items.some((line) => line.kind !== 'waste' && line.state === 'draft') && (
        <>
          <input
            ref={photoInput}
            type="file"
            accept="image/*"
            className="hidden"
            data-testid="materials-photo"
            onChange={(e) => {
              const file = e.target.files?.[0]
              e.target.value = ''
              if (file) photo.mutate(file)
            }}
          />
          <button
            type="button"
            disabled={photo.isPending}
            onClick={() => photoInput.current?.click()}
            className="w-full mt-3 py-2 rounded-xl text-[13px] font-semibold border border-sky-500 text-sky-600 flex items-center justify-center gap-2 disabled:opacity-50"
          >
            <Camera size={16} aria-hidden />
            {photo.isPending ? t('twa.exec.before.uploading') : t('twa.exec.materials.photo')}
          </button>
        </>
      )}
      {!need && showForm && catalog.data && catalog.data.length > 0 && (
        <WasteForm requestNumber={requestNumber} catalog={catalog.data} onDone={refresh} />
      )}
    </div>
  )
}
