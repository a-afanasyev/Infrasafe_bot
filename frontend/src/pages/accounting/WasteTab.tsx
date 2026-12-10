import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import LoadingSpinner from '../../components/shared/LoadingSpinner'
import EmptyState from '../../components/shared/EmptyState'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { fetchFileAsDataUrl } from '../../api/fileDataUrl'
import {
  ACCOUNTING_BASE, fmtNumber, isDecimal, normalizeDecimal, useAccountingWrite, useWasteQueue,
  type WasteDecision, type WasteRow,
} from '../../features/accounting/api'

/** Обрезки мастеров (Р29): по фото — списать в отходы (операция `waste`) или отклонить. */
export default function WasteTab() {
  const { t } = useTranslation()
  const queue = useWasteQueue()
  const decide = useAccountingWrite<WasteDecision>('post', (b) => `/waste/${b.line_id}`, 'accounting.wasteDecided')
  if (queue.isLoading) return <LoadingSpinner />
  const rows = queue.data ?? []
  if (!rows.length) return <EmptyState icon="✅" title={t('accounting.wasteEmpty')} />
  return (
    <ul className="flex flex-col gap-3 max-w-4xl">
      {rows.map((row) => (
        <WasteItem key={row.line_id} row={row} busy={decide.isPending && decide.variables?.line_id === row.line_id}
          onDecide={(body) => decide.mutate({ line_id: row.line_id, ...body }, { onError: () => void queue.refetch() })} />
      ))}
    </ul>
  )
}

interface ItemProps {
  row: WasteRow
  busy: boolean
  onDecide: (body: Omit<WasteDecision, 'line_id'>) => void
}

function WasteItem({ row, busy, onDecide }: ItemProps) {
  const { t } = useTranslation()
  const [qty, setQty] = useState(String(Number(row.qty)))
  const [showPhoto, setShowPhoto] = useState(false)
  const photo = useQuery({
    queryKey: ['accounting', 'waste-photo', row.line_id],
    queryFn: () => fetchFileAsDataUrl(`${ACCOUNTING_BASE}/waste/${row.line_id}/photo`).then((f) => f.dataUrl),
    enabled: showPhoto && row.photo_media_id !== null,
    staleTime: 5 * 60_000,
  })
  const qtyOk = isDecimal(qty, 3) && Number(normalizeDecimal(qty)) > 0
  return (
    <li className="rounded-lg border border-border p-3 flex flex-col gap-2" data-testid="waste-item">
      <div className="text-sm text-text-primary">
        <span className="font-medium">{row.name} — {fmtNumber(row.qty)} {row.unit ?? ''}</span>
        <span className="text-text-secondary"> · {t('accounting.request')} {row.request_number}</span>
        {row.address && <span className="text-text-secondary"> · {row.address}</span>}
      </div>
      {showPhoto && photo.data && (
        <img src={photo.data} alt={t('accounting.wastePhoto')} className="max-h-64 w-fit rounded-md border border-border" />
      )}
      <div className="flex flex-wrap gap-2">
        {row.photo_media_id !== null && (
          <Button size="sm" variant="outline" onClick={() => setShowPhoto((v) => !v)}>{t('accounting.wastePhoto')}</Button>
        )}
        <Input aria-label={t('accounting.qty')} inputMode="decimal" className="w-28" value={qty}
          onChange={(e) => setQty(e.target.value)} />
        <Button size="sm" disabled={busy || !qtyOk}
          onClick={() => onDecide({ decision: 'confirm', qty: normalizeDecimal(qty) })}>
          {t('accounting.wasteConfirm')}
        </Button>
        <Button size="sm" variant="outline" disabled={busy} onClick={() => onDecide({ decision: 'reject' })}>
          {t('accounting.wasteReject')}
        </Button>
      </div>
    </li>
  )
}
