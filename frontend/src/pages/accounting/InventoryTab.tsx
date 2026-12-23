import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import {
  fmtNumber, inventoryDiff, isDecimal, normalizeDecimal, notLoaded, useAccountingWrite, useInventories, useInventory, type InventoryLine,
} from '../../features/accounting/api'
import { LoadState } from './Loaded'

interface Props { canManage: boolean; canPost: boolean; canUnlock: boolean }

/** Инвентаризация (design 4.1): старт блокирует склад, факт по строкам, сличение
 * «учётное − в заявках», излишек — только по решению (И12), снятие блокировки (Р54). */
export default function InventoryTab({ canManage, canPost, canUnlock }: Props) {
  const { t } = useTranslation()
  const list = useInventories()
  const start = useAccountingWrite<object>('post', () => '/inventories', 'accounting.inventory.started')
  if (notLoaded(list)) return <LoadState queries={[list]} />
  const current = (list.data ?? []).find((row) => row.status === 'counting')
  return (
    <div className="flex flex-col gap-4 max-w-5xl">
      {current
        ? <Sheet id={current.id} canManage={canManage} canPost={canPost} canUnlock={canUnlock} />
        : canManage && (
          <div className="flex flex-col gap-2">
            <p className="text-sm text-text-secondary">{t('accounting.inventory.startHint')}</p>
            <Button className="self-start" disabled={start.isPending} onClick={() => start.mutate({})}>
              {t('accounting.inventory.start')}
            </Button>
          </div>
        )}
      <ul className="flex flex-col gap-1 text-sm text-text-primary">
        {(list.data ?? []).filter((row) => row.status !== 'counting').map((row) => (
          <li key={row.id}>
            №{row.id} · {t(`accounting.inventory.status.${row.status}`)} · {row.started_by_name}
            {row.abort_reason && <span className="text-text-muted"> · {row.abort_reason}</span>}
          </li>
        ))}
      </ul>
    </div>
  )
}

interface Decision { decision: '' | 'post' | 'ignore'; price: string }

function Sheet({ id, canManage, canPost, canUnlock }: { id: number } & Props) {
  const { t } = useTranslation()
  const sheet = useInventory(id)
  const [facts, setFacts] = useState<Record<number, string>>({})
  const [decisions, setDecisions] = useState<Record<number, Decision>>({})
  const [abortReason, setAbortReason] = useState<string | null>(null)
  const save = useAccountingWrite<object>('put', () => `/inventories/${id}/facts`, 'accounting.saved')
  const post = useAccountingWrite<object>('post', () => `/inventories/${id}/post`, 'accounting.inventory.posted')
  const abort = useAccountingWrite<object>('post', () => `/inventories/${id}/abort`, 'accounting.inventory.aborted')
  if (notLoaded(sheet) || !sheet.data) return <LoadState queries={[sheet]} />

  const lines = sheet.data.lines
  const factOf = (line: InventoryLine) => facts[line.material_id] ?? (line.qty_fact === null ? '' : String(Number(line.qty_fact)))
  const diffOf = (line: InventoryLine) => {
    const fact = factOf(line)
    if (!isDecimal(fact, 3)) return null
    return inventoryDiff(line, normalizeDecimal(fact))
  }
  const decisionOf = (line: InventoryLine): Decision => decisions[line.material_id] ?? { decision: '', price: '' }
  const setDecision = (materialId: number, patch: Partial<Decision>) =>
    setDecisions((all) => ({ ...all, [materialId]: { ...(all[materialId] ?? { decision: '', price: '' }), ...patch } }))
  const dirty = Object.keys(facts).length > 0
  const factsValid = Object.values(facts).every((value) => value === '' || isDecimal(value, 3))
  const surplus = lines.filter((line) => (diffOf(line) ?? 0) > 1e-9)
  const ready = !dirty && !sheet.isFetching && lines.every((line) => line.qty_fact !== null) && surplus.every((line) => {
    const d = decisionOf(line)
    return d.decision === 'ignore' || (d.decision === 'post' && isDecimal(d.price, 2))
  })

  return (
    <section className="flex flex-col gap-3" data-testid="inventory-sheet">
      <h2 className="font-semibold text-text-primary">
        {t('accounting.inventory.sheet', { id })} · {sheet.data.started_by_name}
      </h2>
      <p className="text-sm text-text-secondary">{t('accounting.inventory.locked')}</p>
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left text-text-secondary">
            <th className="px-2 py-1">{t('accounting.material')}</th>
            <th className="px-2 py-1">{t('accounting.inventory.book')}</th>
            <th className="px-2 py-1">{t('accounting.inventory.inRequests')}</th>
            <th className="px-2 py-1">{t('accounting.inventory.fact')}</th>
            <th className="px-2 py-1">{t('accounting.inventory.diff')}</th>
          </tr>
        </thead>
        <tbody>
          {lines.map((line) => {
            const diff = diffOf(line)
            const d = decisionOf(line)
            return (
              <tr key={line.material_id} className="border-t border-border-default">
                <td className="px-2 py-1 text-text-primary">{line.material_name}, {line.unit}</td>
                <td className="px-2 py-1">{fmtNumber(line.qty_book)}</td>
                <td className="px-2 py-1">{fmtNumber(line.qty_in_requests ?? 0)}</td>
                <td className="px-2 py-1">
                  <Input aria-label={`${t('accounting.inventory.fact')}: ${line.material_name}`} inputMode="decimal"
                    className="w-24" disabled={!canManage} value={factOf(line)}
                    onChange={(e) => setFacts((all) => ({ ...all, [line.material_id]: e.target.value }))} />
                </td>
                <td className={`px-2 py-1 ${diff !== null && diff < 0 ? 'text-red-600' : 'text-text-primary'}`}>
                  {diff === null ? '—' : fmtNumber(diff)}
                  {diff !== null && diff > 1e-9 && canPost && (
                    <span className="ml-2 inline-flex gap-1">
                      <select aria-label={`${t('accounting.inventory.surplus')}: ${line.material_name}`}
                        className="rounded-md border border-border bg-transparent px-1 text-sm" value={d.decision}
                        onChange={(e) => setDecision(line.material_id, { decision: e.target.value as Decision['decision'] })}>
                        <option value="">{t('accounting.inventory.surplus')}</option>
                        <option value="post">{t('accounting.inventory.surplusPost')}</option>
                        <option value="ignore">{t('accounting.inventory.surplusIgnore')}</option>
                      </select>
                      {d.decision === 'post' && (
                        <Input aria-label={`${t('accounting.inventory.price')}: ${line.material_name}`}
                          placeholder={t('accounting.inventory.price')} inputMode="decimal" className="w-24"
                          value={d.price} onChange={(e) => setDecision(line.material_id, { price: e.target.value })} />
                      )}
                    </span>
                  )}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
      <div className="flex flex-wrap gap-2">
        {canManage && (
          <>
            <Button size="sm" variant="outline" disabled={!dirty || !factsValid || save.isPending}
              onClick={() => { const sent = facts; save.mutate({
                facts: Object.entries(sent).map(([materialId, value]) => ({
                  material_id: Number(materialId), qty_fact: value === '' ? null : normalizeDecimal(value) })),
              }, {
                // введённое, пока шёл запрос, остаётся в форме
                onSuccess: () => setFacts((now) => Object.fromEntries(
                  Object.entries(now).filter(([key, value]) => sent[Number(key)] !== value))),
              }) }}>
              {t('accounting.inventory.saveFacts')}
            </Button>
          </>
        )}
        {canPost && (
          // «в заявках» сервер пересчитывает при проведении: новый излишок → 409, ведомость перечитываем
          <Button size="sm" disabled={!ready || post.isPending} onClick={() => post.mutate({
            decisions: surplus.map((line) => {
              const d = decisionOf(line)
              return { material_id: line.material_id, decision: d.decision,
                price: d.decision === 'post' ? normalizeDecimal(d.price) : null }
            }),
          }, { onError: () => { void sheet.refetch() } })}>
            {t('accounting.inventory.post')}
          </Button>
        )}
        {canUnlock && (abortReason === null ? (
          <Button size="sm" variant="outline" onClick={() => setAbortReason('')}>{t('accounting.inventory.abort')}</Button>
        ) : (
          <>
            <Input aria-label={t('accounting.inventory.abortReason')} placeholder={t('accounting.inventory.abortReason')}
              className="w-64" value={abortReason} onChange={(e) => setAbortReason(e.target.value)} />
            <Button size="sm" variant="outline" disabled={abortReason.trim().length < 3 || abort.isPending}
              onClick={() => abort.mutate({ reason: abortReason.trim() })}>
              {t('accounting.confirm')}
            </Button>
          </>
        ))}
      </div>
    </section>
  )
}
