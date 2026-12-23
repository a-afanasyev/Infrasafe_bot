import type { TFunction } from 'i18next'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { toast } from 'sonner'
import {
  accountingError, downloadAccountingFile, fmtNumber, inTwa, notLoaded, useAccountingWrite, useExports, usePeriodBlockers, usePeriods,
  type PeriodBlocker,
} from '../../features/accounting/api'
import { LoadState } from './Loaded'
import { todayInDisplayTz } from '../../utils/timezone'

/** Прошлый месяц `YYYY-MM` — обычный кандидат на закрытие. */
function previousMonth(): string {
  const [y, m] = todayInDisplayTz().split('-').map(Number)
  return m === 1 ? `${y - 1}-12` : `${y}-${String(m - 1).padStart(2, '0')}`
}

/** Закрытие и переоткрытие месяца (4.2): что мешает закрыть (И13, K5), журнал переоткрытий. */
export default function PeriodsView({ canEdit }: { canEdit: boolean }) {
  const { t } = useTranslation()
  const [month, setMonth] = useState(previousMonth())
  const [reason, setReason] = useState('')
  const periods = usePeriods()
  const blockers = usePeriodBlockers(`${month}-01`, Boolean(month))
  const close = useAccountingWrite<{ month: string }>('post', () => '/periods/close', 'accounting.ledger.periods.closed')
  const reopen = useAccountingWrite<{ month: string; reason: string }>(
    'post', () => '/periods/reopen', 'accounting.ledger.periods.reopened')
  const current = (periods.data ?? []).find((p) => p.month.startsWith(month))
  const closed = Boolean(current?.closed_at)
  // переоткрыть можно только последний закрытый месяц
  const laterClosed = (periods.data ?? []).some((p) => p.closed_at && p.month.slice(0, 7) > month)
  const blocking = blockers.data?.blockers ?? []
  const exports = useExports(canEdit)
  const versions = (exports.data ?? []).filter((b) => b.month.startsWith(month))
  const [exporting, setExporting] = useState(false)
  const download = async (format: 'xlsx' | 'json') => {
    setExporting(true)
    try {
      await downloadAccountingFile('post', '/exports', { month: `${month}-01`, format }, `uk-materials-${month}.${format}`)
      void exports.refetch()
    } catch (err) {
      toast.error(accountingError(err, t('accounting.errors.generic'), t))
    } finally {
      setExporting(false)
    }
  }
  if (notLoaded(periods)) return <LoadState queries={[periods]} />
  return (
    <div className="flex flex-col gap-4 max-w-3xl">
      <label className="text-sm">{t('accounting.ledger.periods.month')}
        <Input type="month" className="w-44" value={month} max={todayInDisplayTz().slice(0, 7)}
          onChange={(e) => setMonth(e.target.value)} />
      </label>
      {closed
        ? <p className="text-sm">{t('accounting.ledger.periods.isClosed', { by: current?.closed_by ?? '—' })}</p>
        : notLoaded(blockers) ? <LoadState queries={[blockers]} /> : (
          <ul aria-label={t('accounting.ledger.periods.blockers')} className="flex flex-col gap-1 text-sm">
            {blocking.length
              ? blocking.map((b) => <li key={b.code} className="text-text-primary">⚠️ {blockerText(t, b)}</li>)
              : <li className="text-text-secondary">{t('accounting.ledger.periods.ready')}</li>}
          </ul>
        )}
      {canEdit && !closed && (
        <Button className="self-start" disabled={blocking.length > 0 || notLoaded(blockers) || close.isPending}
          onClick={() => close.mutate({ month: `${month}-01` })}>
          {t('accounting.ledger.periods.close')}
        </Button>
      )}
      {canEdit && closed && !laterClosed && (
        <div className="flex flex-wrap items-end gap-2">
          <Input className="w-80" aria-label={t('accounting.ledger.periods.reason')} placeholder={t('accounting.ledger.periods.reason')}
            maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />
          <Button variant="outline" disabled={reason.trim().length < 3 || reopen.isPending}
            onClick={() => reopen.mutate({ month: `${month}-01`, reason: reason.trim() }, { onSuccess: () => setReason('') })}>
            {t('accounting.ledger.periods.reopen')}
          </Button>
        </div>
      )}
      {canEdit && closed && !inTwa() && (
        <div className="flex flex-col gap-2 rounded-lg border border-border p-3">
          <p className="text-sm text-text-secondary">{t('accounting.ledger.exports.hint')}</p>
          <div className="flex gap-2">
            <Button size="sm" disabled={exporting} onClick={() => void download('xlsx')}>{t('accounting.ledger.exports.xlsx')}</Button>
            <Button size="sm" variant="outline" disabled={exporting} onClick={() => void download('json')}>JSON</Button>
          </div>
          {versions.length > 0 && (
            <ul className="text-sm text-text-secondary">
              {versions.map((b) => (
                <li key={b.version}>{t('accounting.ledger.exports.version', { version: b.version, by: b.created_by, at: b.created_at.slice(0, 10) })}</li>
              ))}
            </ul>
          )}
        </div>
      )}
      {(current?.reopen_log ?? []).length > 0 && (
        <ul className="flex flex-col gap-1 text-sm text-text-secondary">
          {current!.reopen_log.map((row) => (
            <li key={row.at}>{t('accounting.ledger.periods.reopenedBy', { by: row.by, reason: row.reason, at: row.at.slice(0, 10) })}</li>
          ))}
        </ul>
      )}
    </div>
  )
}

function blockerText(t: TFunction, b: PeriodBlocker): string {
  const opts = { count: b.count ?? 0, month: b.month?.slice(0, 7), ledger: fmtNumber(b.ledger ?? '0'), stock: fmtNumber(b.stock ?? '0') }
  return t(`accounting.ledger.periods.blocker.${b.code}`, { ...opts, defaultValue: b.code })
}
