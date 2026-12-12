import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import LoadingSpinner from '../../components/shared/LoadingSpinner'
import {
  fmtNumber, useAccountingDelete, useFormIssues, useFormReceipts, type DeletableDocument,
} from '../../features/accounting/api'

const cell = 'px-3 py-2 text-sm text-text-primary'
/** Как `DELETABLE_ISSUES` сервиса: недостачу инвентаризации правят инвентаризацией. */
const DELETABLE_ISSUES = ['request', 'object', 'waste']

const monthRange = (month: string) => {
  const [y, m] = month.split('-').map(Number)
  const last = new Date(y, m, 0).getDate()
  return { from: `${month}-01`, to: `${month}-${String(last).padStart(2, '0')}` }
}
const ruDate = (iso: string) => iso.split('-').reverse().join('.')

interface PendingDelete { kind: DeletableDocument; id: number }

interface DeleteCellProps {
  kind: DeletableDocument
  id: number
  pending: PendingDelete | null
  onPending: (value: PendingDelete | null) => void
}

/** «Удалить» → в той же ячейке причина и подтверждение: без причины не удаляется. */
function DeleteCell({ kind, id, pending, onPending }: DeleteCellProps) {
  const { t } = useTranslation()
  const remove = useAccountingDelete()
  const [reason, setReason] = useState('')
  const open = pending?.kind === kind && pending.id === id
  if (!open) {
    return (
      <Button size="sm" variant="outline" onClick={() => { setReason(''); onPending({ kind, id }) }}>
        {t('accounting.delete.button')}
      </Button>
    )
  }
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Input aria-label={t('accounting.delete.reason')} placeholder={t('accounting.delete.reason')} className="w-48"
        value={reason} onChange={(e) => setReason(e.target.value)} />
      <Button size="sm" variant="destructive" aria-label={t('accounting.delete.confirm')}
        disabled={reason.trim().length < 3 || remove.isPending}
        onClick={() => remove.mutate({ kind, id, reason: reason.trim() }, { onSuccess: () => onPending(null) })}>
        {t('accounting.delete.button')}
      </Button>
      <Button size="sm" variant="ghost" onClick={() => onPending(null)}>{t('common.cancel')}</Button>
    </div>
  )
}

/** Документы месяца с удалением (суперадмин, решение владельца 2026-12-12). Сторно не
 *  удаляется — только исходный документ, и то, если сервис разрешит (открытый месяц,
 *  приход не тронут, выдача не сторнирована): отказ приходит понятным текстом. */
export default function DocumentsTab() {
  const { t } = useTranslation()
  const [month, setMonth] = useState(() => new Date().toLocaleDateString('sv-SE').slice(0, 7))
  const [pending, setPending] = useState<PendingDelete | null>(null)
  const { from, to } = monthRange(month)
  const receipts = useFormReceipts(from, to)
  const issues = useFormIssues(from, to)

  return (
    <div className="flex flex-col gap-5">
      <p className="text-sm text-text-secondary">{t('accounting.delete.hint')}</p>
      <label className="flex items-center gap-2 text-sm text-text-secondary">
        {t('accounting.delete.month')}
        <Input type="month" className="w-44" value={month} onChange={(e) => e.target.value && setMonth(e.target.value)} />
      </label>
      {receipts.isLoading || issues.isLoading ? <LoadingSpinner /> : (
        <>
          <section className="flex flex-col gap-2">
            <h2 id="docs-receipts" className="font-semibold text-text-primary">{t('accounting.delete.receipts')}</h2>
            <div className="overflow-x-auto">
              <table aria-labelledby="docs-receipts" className="w-full border border-border rounded-lg">
                <thead><tr className="bg-surface-secondary text-left">
                  {['date', 'number', 'supplier', 'amount', 'action'].map((k) => (
                    <th key={k} className={cell}>{t(`accounting.delete.cols.${k}`)}</th>
                  ))}
                </tr></thead>
                <tbody>
                  {(receipts.data ?? []).length === 0 && (
                    <tr className="border-t border-border"><td className={`${cell} text-text-secondary`} colSpan={5}>
                      {t('accounting.catalogTable.empty')}
                    </td></tr>
                  )}
                  {(receipts.data ?? []).map((r) => (
                    <tr key={r.doc_id} className="border-t border-border">
                      <td className={cell}>{ruDate(r.doc_date)}</td>
                      <td className={cell}>{r.doc_number || '—'}</td>
                      <td className={cell}>{r.supplier || '—'}</td>
                      <td className={cell}>{fmtNumber(r.amount)}</td>
                      <td className={cell}>
                        {r.reversal_of_doc_id === null
                          ? <DeleteCell kind="receipts" id={r.doc_id} pending={pending} onPending={setPending} />
                          : <span className="text-text-secondary">{t('accounting.delete.reversal')}</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
          <section className="flex flex-col gap-2">
            <h2 id="docs-issues" className="font-semibold text-text-primary">{t('accounting.delete.issues')}</h2>
            <div className="overflow-x-auto">
              <table aria-labelledby="docs-issues" className="w-full border border-border rounded-lg">
                <thead><tr className="bg-surface-secondary text-left">
                  {['date', 'material', 'qty', 'request', 'cost', 'action'].map((k) => (
                    <th key={k} className={cell}>{t(`accounting.delete.cols.${k}`)}</th>
                  ))}
                </tr></thead>
                <tbody>
                  {(issues.data ?? []).length === 0 && (
                    <tr className="border-t border-border"><td className={`${cell} text-text-secondary`} colSpan={6}>
                      {t('accounting.catalogTable.empty')}
                    </td></tr>
                  )}
                  {(issues.data ?? []).map((i) => (
                    <tr key={i.id} className="border-t border-border">
                      <td className={cell}>{ruDate(i.op_date)}</td>
                      <td className={cell}>{i.material_name}</td>
                      <td className={cell}>{fmtNumber(i.qty)} {i.unit}</td>
                      <td className={cell}>{i.request_number || i.building_name || i.yard_name || '—'}</td>
                      <td className={cell}>{fmtNumber(i.total_cost)}</td>
                      <td className={cell}>
                        {i.reversal_of_issue_id === null && DELETABLE_ISSUES.includes(i.doc_type)
                          ? <DeleteCell kind="issues" id={i.id} pending={pending} onPending={setPending} />
                          : <span className="text-text-secondary">{t('accounting.delete.reversal')}</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </div>
  )
}
