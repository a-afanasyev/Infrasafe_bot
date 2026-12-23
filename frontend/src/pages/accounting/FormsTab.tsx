import { Fragment, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Input } from '@/components/ui/input'
import { fmtNumber, notLoaded, useFormReceipts, useInventories, useRequestCard } from '../../features/accounting/api'
import { todayInDisplayTz } from '../../utils/timezone'
import { LoadState } from './Loaded'
import type { FormKind } from './PrintPage'

const link = 'text-sm text-accent underline'

/** Ссылка на печатную форму — новой вкладкой, без меню дашборда. */
function PrintLink({ form, params, children }: { form: FormKind; params: Record<string, string>; children: React.ReactNode }) {
  const base = import.meta.env.BASE_URL.replace(/\/$/, '')
  const href = `${base}/dashboard/accounting/print?${new URLSearchParams({ form, ...params })}`
  return <a className={link} href={href} target="_blank" rel="noopener">{children}</a>
}

/** Печатные формы (4.4): выбрать документ — форма откроется для печати из браузера. */
export default function FormsTab() {
  const { t } = useTranslation()
  const today = todayInDisplayTz()
  const [from, setFrom] = useState(`${today.slice(0, 8)}01`)
  const [to, setTo] = useState(today)
  const [rn, setRn] = useState('')
  const receipts = useFormReceipts(from, to)
  const inventories = useInventories()
  const period = { from, to }
  const request = rn.trim()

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
      <section className="flex flex-col gap-2">
        <h2 className="font-semibold text-text-primary">{t('accounting.forms.acts')}</h2>
        <div className="flex flex-wrap gap-4">
          <PrintLink form="summary" params={period}>{t('accounting.forms.title.summary')}</PrintLink>
          <PrintLink form="waste" params={period}>{t('accounting.forms.title.waste')}</PrintLink>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <Input className="w-40" aria-label={t('accounting.forms.request')} placeholder="261210-001" value={rn}
            maxLength={20} onChange={(e) => setRn(e.target.value)} />
          {request && <PrintLink form="request" params={{ rn: request }}>{t('accounting.forms.title.request')}</PrintLink>}
        </div>
        <RequestCardView requestNumber={request} />
      </section>
      <section className="flex flex-col gap-2">
        <h2 className="font-semibold text-text-primary">{t('accounting.forms.title.receipt')}</h2>
        {notLoaded(receipts) ? <LoadState queries={[receipts]} />
          : (receipts.data ?? []).length === 0 && <p className="text-sm text-text-secondary">{t('accounting.ledger.receipts.empty')}</p>}
        <ul className="flex flex-col gap-1">
          {(receipts.data ?? []).map((r) => (
            <li key={r.doc_id} className="text-sm text-text-primary">
              <PrintLink form="receipt" params={{ id: String(r.doc_id) }}>ПО-{r.doc_id}</PrintLink>
              {' '}· {r.doc_date} · {r.supplier ?? '—'} · {r.doc_number ?? '—'} · {fmtNumber(r.amount)}
            </li>
          ))}
        </ul>
      </section>
      <section className="flex flex-col gap-2">
        <h2 className="font-semibold text-text-primary">{t('accounting.forms.inventories')}</h2>
        {notLoaded(inventories) && <LoadState queries={[inventories]} />}
        <ul className="flex flex-col gap-1">
          {(inventories.data ?? []).filter((i) => i.status !== 'aborted').map((i) => (
            <li key={i.id} className="flex flex-wrap gap-4 text-sm text-text-primary">
              <span>ИНВ-{i.id}</span>
              <PrintLink form="inventory" params={{ id: String(i.id) }}>{t('accounting.forms.title.inventory')}</PrintLink>
              {i.status === 'posted' && (
                <PrintLink form="compare" params={{ id: String(i.id) }}>{t('accounting.forms.title.compare')}</PrintLink>
              )}
            </li>
          ))}
        </ul>
      </section>
    </div>
  )
}

/** Заявка как основание списания: что, где, кто и когда — жителя в карточке нет (Р49). */
function RequestCardView({ requestNumber }: { requestNumber: string }) {
  const { t } = useTranslation()
  const card = useRequestCard(requestNumber)
  if (card.isError) return <p className="text-sm text-text-secondary">{t('accounting.forms.notFound')}</p>
  if (!card.data) return null
  const c = card.data
  const rows: [string, string | null][] = [
    [t('accounting.forms.category'), c.category], [t('accounting.forms.status'), c.status],
    [t('accounting.forms.address'), c.address], [t('accounting.forms.executor'), c.executor_name],
    [t('accounting.forms.executedAt'), c.executed_at?.slice(0, 10) ?? null],
    [t('accounting.forms.description'), c.description],
  ]
  return (
    <dl aria-label={t('accounting.forms.request')} className="grid max-w-2xl grid-cols-[auto_1fr] gap-x-3 gap-y-1 rounded-lg border border-border p-3 text-sm">
      {rows.map(([k, v]) => <Fragment key={k}><dt className="text-text-secondary">{k}</dt><dd className="text-text-primary whitespace-pre-wrap">{v || '—'}</dd></Fragment>)}
    </dl>
  )
}
