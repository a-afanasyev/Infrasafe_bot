import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Input } from '@/components/ui/input'
import { fmtNumber, notLoaded, useConsumption, useTurnover, type ConsumptionGroup } from '../../features/accounting/api'
import { todayInDisplayTz } from '../../utils/timezone'
import { LoadState } from './Loaded'
import SignalsSection from './SignalsSection'

const GROUPS: ConsumptionGroup[] = ['object', 'executor', 'category', 'doc_type']
const cell = 'px-2 py-1 text-right tabular-nums'

/** Отчёты (4.6): оборотная ведомость (G1), расход в разрезах (G2); сигналы H2 (5.2). */
export default function ReportsTab() {
  const { t } = useTranslation()
  const today = todayInDisplayTz()
  const [from, setFrom] = useState(`${today.slice(0, 8)}01`)
  const [to, setTo] = useState(today)
  const [group, setGroup] = useState<ConsumptionGroup>('object')
  const turnover = useTurnover(from, to)
  const consumption = useConsumption(from, to, group)

  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-wrap items-end gap-3">
        <label className="flex flex-col gap-1 text-sm">{t('accounting.ledger.from')}
          <Input type="date" value={from} onChange={(e) => setFrom(e.target.value)} />
        </label>
        <label className="flex flex-col gap-1 text-sm">{t('accounting.ledger.to')}
          <Input type="date" value={to} onChange={(e) => setTo(e.target.value)} />
        </label>
      </div>
      <section className="flex flex-col gap-2 overflow-x-auto">
        <h2 className="font-semibold text-text-primary">{t('accounting.reports.turnover')}</h2>
        {notLoaded(turnover) ? <LoadState queries={[turnover]} /> : (turnover.data ?? []).length === 0
          ? <p className="text-sm text-text-secondary">{t('accounting.reports.empty')}</p>
          : (
            <table className="text-sm text-text-primary">
              <thead className="text-text-secondary">
                <tr>
                  <th className="px-2 py-1 text-left">{t('accounting.material')}</th>
                  {(['opening', 'in', 'out', 'closing'] as const).map((k) => (
                    <th key={k} colSpan={2} className={cell}>{t(`accounting.reports.${k}`)}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {turnover.data!.map((r) => (
                  <tr key={r.material_id} className="border-t border-border">
                    <td className="px-2 py-1">{r.material}, {r.unit}</td>
                    {([[r.opening_qty, r.opening_amount], [r.in_qty, r.in_amount], [r.out_qty, r.out_amount],
                      [r.closing_qty, r.closing_amount]] as const).flatMap(([qty, amount], i) => [
                      <td key={`q${i}`} className={cell}>{fmtNumber(qty)}</td>,
                      <td key={`a${i}`} className={`${cell} text-text-secondary`}>{fmtNumber(amount)}</td>,
                    ])}
                  </tr>
                ))}
              </tbody>
            </table>
          )}
      </section>
      <section className="flex flex-col gap-2">
        <div className="flex flex-wrap items-center gap-3">
          <h2 className="font-semibold text-text-primary">{t('accounting.reports.consumption')}</h2>
          <select aria-label={t('accounting.reports.group')} value={group}
            onChange={(e) => setGroup(e.target.value as ConsumptionGroup)}
            className="rounded-md border border-border bg-bg-card px-2 py-1 text-sm">
            {GROUPS.map((g) => <option key={g} value={g}>{t(`accounting.reports.groups.${g}`)}</option>)}
          </select>
        </div>
        {notLoaded(consumption) ? <LoadState queries={[consumption]} /> : (consumption.data ?? []).length === 0
          ? <p className="text-sm text-text-secondary">{t('accounting.reports.empty')}</p>
          : (
            <table className="max-w-2xl text-sm text-text-primary">
              <thead className="text-text-secondary">
                <tr>
                  <th className="px-2 py-1 text-left">{t(`accounting.reports.groups.${group}`)}</th>
                  <th className={cell}>{t('accounting.amount')}</th>
                  <th className={cell}>{t('accounting.reports.requests')}</th>
                </tr>
              </thead>
              <tbody>
                {consumption.data!.map((r) => (
                  <tr key={r.key} className="border-t border-border">
                    <td className="px-2 py-1">{group === 'doc_type' ? t(`accounting.reports.docTypes.${r.key}`, r.key) : r.key}</td>
                    <td className={cell}>{fmtNumber(r.amount)}</td>
                    <td className={cell}>{r.requests}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
      </section>
      <SignalsSection from={from} to={to} />
    </div>
  )
}
