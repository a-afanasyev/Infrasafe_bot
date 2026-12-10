import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useCan } from '../../hooks/useCan'
import { isAccountingEnabled } from '../../utils/featureFlags'
import {
  fmtNumber, useCostBearer, useRequestIssues, useRequestMaterialLines, useReverseIssue, useSetCostBearer,
} from '../../features/accounting/api'

const BEARERS = ['uk', 'resident', 'contractor_warranty'] as const
const fmt = fmtNumber

/**
 * «Материалы v2» в карточке заявки дашборда: строки мастера без цен — всем,
 * кто видит заявку; себестоимость и сторно — учётным ролям (R4); «за чей
 * счёт» — менеджеру. Пустая заявка без прав на учёт — блока нет.
 */
export default function RequestAccountingBlock({ requestNumber }: { requestNumber: string }) {
  const { t } = useTranslation()
  const enabled = isAccountingEnabled()
  const canCost = useCan('accounting.stock.read') && enabled
  const canReverse = useCan('accounting.issues.reverse')
  const canBearer = useCan('requests.cost_bearer.set') && enabled
  const [reversing, setReversing] = useState<{ id: number; reason: string } | null>(null)

  const lines = useRequestMaterialLines(requestNumber, enabled)
  const bearer = useCostBearer(requestNumber, canBearer)
  const issues = useRequestIssues(requestNumber, canCost)
  const setBearer = useSetCostBearer(requestNumber)
  const reverse = useReverseIssue(requestNumber, () => setReversing(null))

  const items = lines.data ?? []
  const posted = issues.data ?? []
  const reversedIds = new Set(posted.map((i) => i.reversal_of_issue_id).filter((id): id is number => id !== null))
  const live = posted.filter((i) => i.reversal_of_issue_id === null)
  if (!enabled || (!items.length && !live.length && !canBearer)) return null
  const total = live.filter((i) => !reversedIds.has(i.id)).reduce((sum, i) => sum + (Number(i.total_cost) || 0), 0)

  return (
    <div className="flex flex-col gap-1.5" data-testid="request-accounting">
      <span className="font-semibold text-text-primary">{t('accounting.requestBlock')}</span>
      {items.length > 0 && (
        <ul className="flex flex-col gap-0.5">
          {items.map((line) => (
            <li key={line.line_id} className="text-[13px] text-text-primary">
              {line.material_name} — {fmt(line.qty)} {line.unit ?? ''}
              <span className="text-text-muted">
                {' · '}{t(line.kind === 'need' ? 'accounting.lineKind.need' : `accounting.lineState.${line.state}`)}
              </span>
            </li>
          ))}
        </ul>
      )}
      {canCost && live.length > 0 && (
        <ul className="flex flex-col gap-0.5 border-t border-border-default pt-1.5">
          {live.map((issue) => {
            const isReversed = reversedIds.has(issue.id)
            return (
              <li key={issue.id} className={`text-[13px] ${isReversed ? 'line-through text-text-muted' : 'text-text-primary'}`}>
                {issue.material_name} — {fmt(issue.qty)} {issue.unit}
                <span className="text-text-muted"> · {fmt(issue.total_cost)}</span>
                {canReverse && !isReversed && reversing?.id !== issue.id && (
                  <button type="button" className="ml-2 text-xs text-red underline"
                    onClick={() => setReversing({ id: issue.id, reason: '' })}>
                    {t('accounting.reverse')}
                  </button>
                )}
                {reversing?.id === issue.id && (
                  <span className="ml-2 inline-flex gap-1">
                    <input aria-label={t('accounting.reverseReason')} placeholder={t('accounting.reverseReason')}
                      className="rounded border border-border-default bg-transparent px-1 text-xs" maxLength={500}
                      value={reversing.reason} onChange={(e) => setReversing({ ...reversing, reason: e.target.value })} />
                    <button type="button" className="text-xs text-red underline"
                      disabled={reversing.reason.trim().length < 3 || reverse.isPending}
                      onClick={() => reverse.mutate({ id: issue.id, reason: reversing.reason.trim() })}>
                      {t('accounting.confirm')}
                    </button>
                    <button type="button" className="text-xs underline" onClick={() => setReversing(null)}>
                      {t('accounting.cancel')}
                    </button>
                  </span>
                )}
              </li>
            )
          })}
          <li className="text-[13px] font-medium text-text-primary">{t('accounting.total')}: {fmt(String(total))}</li>
        </ul>
      )}
      {canBearer && bearer.data && (
        <label className="flex items-center gap-2 text-[13px] text-text-secondary">
          {t('accounting.costBearer')}
          <select className="rounded-md border border-border-default bg-transparent px-1 text-[13px] text-text-primary"
            value={bearer.data.cost_bearer} disabled={setBearer.isPending}
            onChange={(e) => setBearer.mutate(e.target.value)}>
            {BEARERS.map((key) => <option key={key} value={key}>{t(`accounting.bearer.${key}`)}</option>)}
          </select>
        </label>
      )}
    </div>
  )
}
