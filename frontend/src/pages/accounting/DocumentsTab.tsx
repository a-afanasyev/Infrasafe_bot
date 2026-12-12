import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import LoadingSpinner from '../../components/shared/LoadingSpinner'
import {
  fmtNumber, useAccountingDelete, useFormIssues, useFormReceipts, useReceiptRedate, type DeletableDocument,
} from '../../features/accounting/api'
import { todayInDisplayTz } from '../../utils/timezone'

const cell = 'px-3 py-2 text-sm text-text-primary'
/** Как `DELETABLE_ISSUES` сервиса: недостачу инвентаризации правят инвентаризацией. */
const DELETABLE_ISSUES = ['request', 'object', 'waste']

const monthRange = (month: string) => {
  const [y, m] = month.split('-').map(Number)
  const last = new Date(y, m, 0).getDate()
  return { from: `${month}-01`, to: `${month}-${String(last).padStart(2, '0')}` }
}
const ruDate = (iso: string) => iso.split('-').reverse().join('.')

/** Открытый встроенный редактор — один на вкладку: удаление документа или перенос даты прихода. */
interface PendingDelete { kind: DeletableDocument | 'redate'; id: number }

interface DeleteCellProps {
  kind: DeletableDocument
  id: number
  pending: PendingDelete | null
  onPending: (value: PendingDelete | null) => void
}

interface RedateCellProps {
  id: number
  date: string
  pending: PendingDelete | null
  onPending: (value: PendingDelete | null) => void
}

/** «Изменить дату» → дата и причина в той же ячейке. Правила (открытые месяцы, не позже первой
 *  выдачи из прихода) проверяет сервис — отказ приходит понятным текстом. */
function RedateCell({ id, date, pending, onPending }: RedateCellProps) {
  const { t } = useTranslation()
  const redate = useReceiptRedate()
  const [value, setValue] = useState(date)
  const [reason, setReason] = useState('')
  const today = todayInDisplayTz()
  if (!(pending?.kind === 'redate' && pending.id === id)) {
    return (
      <Button size="sm" variant="outline" onClick={() => { setValue(date); setReason(''); onPending({ kind: 'redate', id }) }}>
        {t('accounting.redate.button')}
      </Button>
    )
  }
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Input type="date" aria-label={t('accounting.redate.date')} className="w-40" max={today}
        value={value} onChange={(e) => setValue(e.target.value)} />
      <Input aria-label={t('accounting.redate.reason')} placeholder={t('accounting.redate.reason')} className="w-48"
        value={reason} onChange={(e) => setReason(e.target.value)} />
      <Button size="sm" aria-label={t('accounting.redate.confirm')}
        disabled={!value || value > today || value === date || reason.trim().length < 3 || redate.isPending}
        onClick={() => redate.mutate({ id, doc_date: value, reason: reason.trim() }, { onSuccess: () => onPending(null) })}>
        {t('accounting.redate.save')}
      </Button>
      <Button size="sm" variant="ghost" onClick={() => onPending(null)}>{t('common.cancel')}</Button>
    </div>
  )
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

/** Документы месяца (решения владельца 2026-12-12): удаление — суперадмин (`accounting.records.delete`),
 *  перенос даты прихода — бухгалтер материалов и суперадмин (`accounting.receipts.redate`). Сторно не
 *  удаляется и не переносится; остальные правила проверяет сервис — отказ приходит понятным текстом. */
export default function DocumentsTab({ canDelete, canRedate }: { canDelete: boolean; canRedate: boolean }) {
  const { t } = useTranslation()
  const [month, setMonth] = useState(() => new Date().toLocaleDateString('sv-SE').slice(0, 7))
  const [pending, setPending] = useState<PendingDelete | null>(null)
  const { from, to } = monthRange(month)
  const receipts = useFormReceipts(from, to)
  const issues = useFormIssues(from, to)

  return (
    <div className="flex flex-col gap-5">
      {canDelete && <p className="text-sm text-text-secondary">{t('accounting.delete.hint')}</p>}
      {canRedate && <p className="text-sm text-text-secondary">{t('accounting.redate.hint')}</p>}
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
                        {r.reversal_of_doc_id === null ? (
                          <div className="flex flex-wrap gap-2">
                            {canRedate && <RedateCell id={r.doc_id} date={r.doc_date} pending={pending} onPending={setPending} />}
                            {canDelete && <DeleteCell kind="receipts" id={r.doc_id} pending={pending} onPending={setPending} />}
                          </div>
                        ) : <span className="text-text-secondary">{t('accounting.delete.reversal')}</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
          {canDelete && <section className="flex flex-col gap-2">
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
          </section>}
        </>
      )}
    </div>
  )
}
