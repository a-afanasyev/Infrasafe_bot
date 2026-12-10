import { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'
import { Camera } from 'lucide-react'
import { twaClient } from '../twaClient'
import { notifyError } from '../utils/errors'
import { downscaleImage } from '@/utils/downscaleImage'
import { newIdempotencyKey } from '../simple/queue/policy'

const DOWNSCALE = { maxDimension: 1280, thresholdBytes: 400_000 }
const UPLOAD_TIMEOUT_MS = 60_000

interface Props {
  requestNumber: string
  catalog: { id: number; name: string; unit: string; is_integer: boolean }[]
  onDone: () => void
}

/**
 * «Обрезок» (Р29): материал из справочника, количество и обязательное фото.
 * Остаток не меняется — решает менеджер/бухгалтер. Ключ попытки живёт, пока
 * не изменились материал и количество: повтор после таймаута не заведёт дубль.
 */
export default function WasteForm({ requestNumber, catalog, onDone }: Props) {
  const { t } = useTranslation()
  const inputRef = useRef<HTMLInputElement>(null)
  const attempt = useRef<{ content: string; key: string } | null>(null)
  const [materialId, setMaterialId] = useState('')
  const [qty, setQty] = useState('')
  const [busy, setBusy] = useState(false)
  const value = qty.trim().replace(',', '.')
  const picked = catalog.find((c) => String(c.id) === materialId)
  const ready = !!picked && /^\d{1,6}(\.\d{1,3})?$/.test(value) && Number(value) > 0

  const send = async (file: File) => {
    const content = `${materialId}:${value}`
    if (attempt.current?.content !== content) attempt.current = { content, key: newIdempotencyKey() }
    setBusy(true)
    try {
      const form = new FormData()
      form.append('material_id', materialId)
      form.append('qty', value)
      form.append('idempotency_key', attempt.current.key)
      form.append('photo', await downscaleImage(file, DOWNSCALE))
      await twaClient.post(`/api/v2/requests/${encodeURIComponent(requestNumber)}/materials/waste`, form, {
        timeout: UPLOAD_TIMEOUT_MS,
      })
      attempt.current = null
      setQty('')
      toast.success(t('twa.exec.materials.wasteSent'))
      onDone()
    } catch (err) {
      notifyError(err, t('twa.exec.materials.wasteFailed'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex flex-col gap-2 mt-3 pt-3 border-t border-gray-100 dark:border-gray-700" data-testid="waste-form">
      <p className="text-[12px] text-gray-500 dark:text-gray-400">{t('twa.exec.materials.wasteHint')}</p>
      <select
        aria-label={t('twa.exec.materials.wastePick')}
        className="w-full rounded-xl border border-gray-200 dark:border-gray-600 bg-transparent p-2 text-[13px]"
        value={materialId}
        onChange={(e) => setMaterialId(e.target.value)}
      >
        <option value="">{t('twa.exec.materials.wastePick')}</option>
        {catalog.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
      </select>
      <input
        aria-label={t('twa.exec.materials.wasteQty')}
        placeholder={picked ? `${t('twa.exec.materials.qty')}, ${picked.unit}` : t('twa.exec.materials.qty')}
        inputMode={picked?.is_integer ? 'numeric' : 'decimal'}
        className="w-full rounded-xl border border-gray-200 dark:border-gray-600 bg-transparent p-2 text-[13px]"
        value={qty}
        onChange={(e) => setQty(e.target.value)}
      />
      <input
        ref={inputRef}
        type="file"
        accept="image/*"
        className="hidden"
        data-testid="waste-photo"
        onChange={(e) => {
          const file = e.target.files?.[0]
          e.target.value = ''
          if (file) void send(file)
        }}
      />
      <button
        type="button"
        disabled={!ready || busy}
        onClick={() => inputRef.current?.click()}
        className="w-full py-2 rounded-xl text-[13px] font-semibold border border-amber-500 text-amber-600 flex items-center justify-center gap-2 disabled:opacity-50"
      >
        <Camera size={16} aria-hidden />
        {busy ? t('twa.exec.before.uploading') : t('twa.exec.materials.wasteSend')}
      </button>
    </div>
  )
}
