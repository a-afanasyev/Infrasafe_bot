import { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import {
  accountingError, isDecimal, materialLabel, normalizeDecimal, notLoaded, uploadAttachment, useAccountingWrite, useMaterials,
} from '../../features/accounting/api'
import { LoadState } from './Loaded'

type ObjectKind = 'building' | 'yard' | 'general'
interface Line { material_id: string; qty: string }
const emptyLine = (): Line => ({ material_id: '', qty: '' })
const today = () => new Date().toLocaleDateString('sv-SE')

/**
 * Списание без заявки (Р22, Р45): дом, двор или общие расходы, причина, фото.
 * Дата раньше сегодняшней и «без фото» — только с `accounting.issues.backdate`.
 * `client_key` — от содержимого формы: повтор того же после таймаута не спишет
 * второй раз, а исправленная форма уходит новым ключом (не `posting_conflict`).
 */
export default function ObjectIssueTab({ canBackdate, canAttach }: { canBackdate: boolean; canAttach: boolean }) {
  const { t } = useTranslation()
  const materials = useMaterials()
  const post = useAccountingWrite<object>('post', () => '/issues/object', 'accounting.objectIssued')
  const [kind, setKind] = useState<ObjectKind>('general')
  const [place, setPlace] = useState('')
  const [reason, setReason] = useState('')
  const [opDate, setOpDate] = useState(today())
  const [noPhotoReason, setNoPhotoReason] = useState('')
  const [mediaIds, setMediaIds] = useState<number[]>([])
  const [uploading, setUploading] = useState(false)
  const [lines, setLines] = useState<Line[]>([emptyLine()])
  const lastSent = useRef<{ body: string; key: string } | null>(null)

  const setLine = (index: number, patch: Partial<Line>) =>
    setLines((all) => all.map((line, i) => (i === index ? { ...line, ...patch } : line)))
  const linesOk = lines.every((l) => l.material_id && isDecimal(l.qty, 3) && Number(normalizeDecimal(l.qty)) > 0)
  const photoOk = mediaIds.length > 0 || (canBackdate && noPhotoReason.trim().length >= 3)
  const ready = !uploading && linesOk && photoOk && reason.trim().length >= 3 && (kind === 'general' || place.trim()) && !!opDate

  const upload = async (files: File[]) => {
    setUploading(true)
    const results = await Promise.allSettled(files.map(uploadAttachment))
    setMediaIds((prev) => [...prev, ...results.flatMap((r) => (r.status === 'fulfilled' ? [r.value] : []))])
    const failed = results.find((r): r is PromiseRejectedResult => r.status === 'rejected')
    if (failed) toast.error(accountingError(failed.reason, t('accounting.errors.upload'), t))
    setUploading(false)
  }
  const submit = () => {
    const body = {
    object_kind: kind, reason: reason.trim(), op_date: opDate,
    building_name: kind === 'building' ? place.trim() : null, yard_name: kind === 'yard' ? place.trim() : null,
    photo_media_ids: mediaIds, no_photo_reason: mediaIds.length ? null : noPhotoReason.trim() || null,
    lines: lines.map((l) => ({ material_id: Number(l.material_id), qty: normalizeDecimal(l.qty) })),
    }
    const json = JSON.stringify(body)
    if (lastSent.current?.body !== json) lastSent.current = { body: json, key: crypto.randomUUID() }
    post.mutate({ ...body, client_key: lastSent.current.key }, {
      onSuccess: () => {
        lastSent.current = null
        setLines([emptyLine()]); setMediaIds([]); setReason(''); setNoPhotoReason('')
      },
    })
  }

  if (notLoaded(materials)) return <LoadState queries={[materials]} />
  return (
    <div className="flex flex-col gap-3 max-w-3xl">
      <div className="flex flex-wrap gap-2">
        <select aria-label={t('accounting.objectKind')} className="rounded-md border border-border bg-transparent px-2 text-sm"
          value={kind} onChange={(e) => setKind(e.target.value as ObjectKind)}>
          {(['general', 'building', 'yard'] as const).map((k) => <option key={k} value={k}>{t(`accounting.objectKinds.${k}`)}</option>)}
        </select>
        {kind !== 'general' && (
          <Input aria-label={t(`accounting.objectKinds.${kind}`)} placeholder={t(`accounting.objectKinds.${kind}`)}
            className="flex-1 min-w-48" maxLength={200} value={place} onChange={(e) => setPlace(e.target.value)} />
        )}
        <Input aria-label={t('accounting.opDate')} type="date" className="w-44" value={opDate} max={today()}
          min={canBackdate ? undefined : today()} onChange={(e) => setOpDate(e.target.value)} />
      </div>
      <Input aria-label={t('accounting.reason')} placeholder={t('accounting.reason')} maxLength={2000} value={reason}
        onChange={(e) => setReason(e.target.value)} />
      {lines.map((line, index) => (
        <div key={index} className="flex gap-2">
          <select aria-label={t('accounting.material')} className="flex-1 rounded-md border border-border bg-transparent px-2 text-sm"
            value={line.material_id} onChange={(e) => setLine(index, { material_id: e.target.value })}>
            <option value="">{t('accounting.material')}</option>
            {(materials.data ?? []).filter((m) => m.is_active).map((m) => (
              <option key={m.id} value={m.id}>{materialLabel(m)} ({m.unit})</option>
            ))}
          </select>
          <Input aria-label={t('accounting.qty')} placeholder={t('accounting.qty')} inputMode="decimal" className="w-28"
            value={line.qty} onChange={(e) => setLine(index, { qty: e.target.value })} />
          {lines.length > 1 && (
            <Button size="sm" variant="outline" aria-label={t('accounting.removeLine')}
              onClick={() => setLines((all) => all.filter((_, i) => i !== index))}>✕</Button>
          )}
        </div>
      ))}
      <div className="flex flex-wrap items-center gap-3">
        <Button size="sm" variant="outline" onClick={() => setLines((all) => [...all, emptyLine()])}>
          {t('accounting.addLine')}
        </Button>
        {canAttach && (
          <label className="text-sm text-text-secondary cursor-pointer underline">
            <input type="file" accept="image/jpeg,image/png" multiple className="hidden" data-testid="object-issue-photo"
              onChange={(e) => {
                const files = Array.from(e.target.files ?? [])
                e.target.value = ''
                if (files.length) void upload(files)
              }} />
            {uploading ? t('accounting.uploading') : t('accounting.attachPhoto', { count: mediaIds.length })}
          </label>
        )}
      </div>
      {canBackdate && !mediaIds.length && (
        <Input aria-label={t('accounting.noPhotoReason')} placeholder={t('accounting.noPhotoReason')} maxLength={2000}
          value={noPhotoReason} onChange={(e) => setNoPhotoReason(e.target.value)} />
      )}
      <Button className="self-start" disabled={!ready || post.isPending} onClick={submit}>{t('accounting.postObjectIssue')}</Button>
    </div>
  )
}
