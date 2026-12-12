import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import LoadingSpinner from '../../components/shared/LoadingSpinner'
import EmptyState from '../../components/shared/EmptyState'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import {
  fmtNumber, isDecimal, normalizeDecimal, useAccountingWrite, useMaterials, useUnresolved,
  materialLabel, type ResolveBody, type UnresolvedRow,
} from '../../features/accounting/api'

/**
 * Очередь «нет в справочнике» (И10): сопоставить с материалом — списание датой
 * выполнения заявки; «из старых запасов» — закрыть без списания; отклонить.
 */
export default function UnresolvedTab() {
  const { t } = useTranslation()
  const queue = useUnresolved(true)
  const materials = useMaterials()
  const resolve = useAccountingWrite<ResolveBody>('post', (b) => `/unresolved/${b.line_id}`, 'accounting.resolved')
  if (queue.isLoading || materials.isLoading) return <LoadingSpinner />
  const rows = queue.data ?? []
  if (!rows.length) return <EmptyState icon="✅" title={t('accounting.unresolvedEmpty')} />
  const active = (materials.data ?? []).filter((m) => m.is_active)
  return (
    <ul className="flex flex-col gap-3 max-w-4xl">
      {rows.map((row) => (
        <UnresolvedItem key={row.line_id} row={row} materials={active}
          busy={resolve.isPending && resolve.variables?.line_id === row.line_id}
          // отказ (например, коллега уже разобрал) — очередь перечитывается
          onResolve={(body) => resolve.mutate({ line_id: row.line_id, ...body }, { onError: () => void queue.refetch() })} />
      ))}
    </ul>
  )
}

interface ItemProps {
  row: UnresolvedRow
  materials: { id: number; name: string; unit: string }[]
  busy: boolean
  onResolve: (body: Omit<ResolveBody, 'line_id'>) => void
}

function UnresolvedItem({ row, materials, busy, onResolve }: ItemProps) {
  const { t } = useTranslation()
  const [materialId, setMaterialId] = useState('')
  const [qty, setQty] = useState(String(Number(row.qty)))
  const qtyOk = isDecimal(qty, 3) && Number(normalizeDecimal(qty)) > 0
  const executed = row.executed_at ? new Date(row.executed_at).toLocaleDateString('ru-RU') : '—'
  return (
    <li className="rounded-lg border border-border p-3 flex flex-col gap-2" data-testid="unresolved-item">
      <div className="text-sm text-text-primary">
        <span className="font-medium">«{row.name}» — {fmtNumber(row.qty)}</span>
        <span className="text-text-secondary"> · {t('accounting.request')} {row.request_number} · {executed}</span>
        {row.address && <span className="text-text-secondary"> · {row.address}</span>}
      </div>
      <div className="flex flex-wrap gap-2">
        <select aria-label={t('accounting.material')} className="flex-1 min-w-48 rounded-md border border-border bg-transparent px-2 text-sm"
          value={materialId} onChange={(e) => setMaterialId(e.target.value)}>
          <option value="">{t('accounting.material')}</option>
          {materials.map((m) => <option key={m.id} value={m.id}>{materialLabel(m)} ({m.unit})</option>)}
        </select>
        <Input aria-label={t('accounting.qty')} inputMode="decimal" className="w-28" value={qty}
          onChange={(e) => setQty(e.target.value)} />
        <Button size="sm" disabled={busy || !materialId || !qtyOk}
          onClick={() => onResolve({ outcome: 'material', material_id: Number(materialId), qty: normalizeDecimal(qty) })}>
          {t('accounting.resolveMaterial')}
        </Button>
        <Button size="sm" variant="outline" disabled={busy} onClick={() => onResolve({ outcome: 'old_stock' })}>
          {t('accounting.resolveOldStock')}
        </Button>
        <Button size="sm" variant="outline" disabled={busy} onClick={() => onResolve({ outcome: 'rejected' })}>
          {t('accounting.resolveReject')}
        </Button>
      </div>
    </li>
  )
}
