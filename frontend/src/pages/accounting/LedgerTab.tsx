import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import EmptyState from '../../components/shared/EmptyState'
import LoadingSpinner from '../../components/shared/LoadingSpinner'
import {
  accountingError, downloadAccountingFile, fmtNumber, inTwa, useAccountingWrite, useLedger, usePostingRules, useReceiptRegister,
  type LedgerEntry, type LedgerView, type PostingRule, type Turnover,
} from '../../features/accounting/api'
import { todayInDisplayTz as businessToday } from '../../utils/timezone'
import PeriodsView from './PeriodsView'

const cell = 'px-3 py-2 text-sm border-b border-border'
const num = `${cell} text-right tabular-nums`
type View = LedgerView | 'receipts' | 'rules' | 'periods'

/** Бухгалтерия (4.1): журнал, карточка счёта, ОСВ по материалам, правила проводок. */
export default function LedgerTab({ canEdit }: { canEdit: boolean }) {
  const { t } = useTranslation()
  const today = businessToday()
  const [view, setView] = useState<View>('journal')
  const [params, setParams] = useState({ date_from: `${today.slice(0, 8)}01`, date_to: today, account: '1010' })
  const set = (key: keyof typeof params) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setParams({ ...params, [key]: e.target.value })
  return (
    <div className="flex flex-col gap-4 max-w-6xl">
      <div className="flex flex-wrap gap-2" role="tablist">
        {(['journal', 'card', 'balance', 'receipts', 'rules', 'periods'] as const).map((key) => (
          <Button key={key} role="tab" aria-selected={view === key} size="sm" variant={view === key ? 'secondary' : 'ghost'}
            onClick={() => setView(key)}>
            {t(`accounting.ledger.views.${key}`)}
          </Button>
        ))}
      </div>
      {view !== 'rules' && view !== 'periods' && (
        <div className="flex flex-wrap items-end gap-3">
          <label className="text-sm">{t('accounting.ledger.from')}
            <Input type="date" value={params.date_from} max={params.date_to} onChange={set('date_from')} />
          </label>
          <label className="text-sm">{t('accounting.ledger.to')}
            <Input type="date" value={params.date_to} min={params.date_from} max={today} onChange={set('date_to')} />
          </label>
          <label className="text-sm">{t('accounting.ledger.account')}
            <Input className="w-28" inputMode="numeric" maxLength={10} value={params.account} onChange={set('account')} />
          </label>
        </div>
      )}
      {view === 'journal' && <Journal params={params} />}
      {view === 'card' && <Card params={params} />}
      {view === 'balance' && <Balance params={params} />}
      {view === 'receipts' && <Receipts params={params} />}
      {view === 'rules' && <Rules canEdit={canEdit} />}
      {view === 'periods' && <PeriodsView canEdit={canEdit} />}
    </div>
  )
}

type Params = { date_from: string; date_to: string; account: string }

function Loaded<T>({ query, children }: {
  query: { isLoading: boolean; isError: boolean; error: unknown; data?: T; refetch: () => unknown }
  children: (data: T) => React.ReactNode
}) {
  const { t } = useTranslation()
  if (query.isLoading) return <LoadingSpinner />
  if (query.isError) {
    return (
      <div role="alert" className="flex items-center gap-3 text-sm text-text-secondary">
        {accountingError(query.error, t('accounting.errors.generic'), t)}
        <Button size="sm" variant="outline" onClick={() => void query.refetch()}>{t('twa.retry')}</Button>
      </div>
    )
  }
  return query.data === undefined ? null : <>{children(query.data)}</>
}

function Entries({ entries }: { entries: LedgerEntry[] }) {
  const { t } = useTranslation()
  if (!entries.length) return <EmptyState icon="📒" title={t('accounting.ledger.empty')} />
  return (
    <table className="w-full border border-border rounded-lg">
      <thead><tr className="bg-surface-secondary text-left">
        <th className={cell}>{t('accounting.ledger.date')}</th>
        <th className={cell}>{t('accounting.ledger.debit')}</th>
        <th className={cell}>{t('accounting.ledger.credit')}</th>
        <th className={`${cell} text-right`}>{t('accounting.ledger.amount')}</th>
        <th className={cell}>{t('accounting.material')}</th>
        <th className={cell}>{t('accounting.ledger.source')}</th>
      </tr></thead>
      <tbody>
        {entries.map((e) => (
          <tr key={e.id}>
            <td className={cell}>{e.op_date}</td>
            <td className={cell}>{e.debit}</td>
            <td className={cell}>{e.credit}</td>
            <td className={num}>{fmtNumber(e.amount)}</td>
            <td className={cell}>{e.material_name ?? '—'}</td>
            <td className={cell}>
              {[e.request_number, e.building_name ?? e.yard_name].filter(Boolean).join(' · ') || '—'}
              {e.reversal_of && <span className="text-text-muted"> · {t('accounting.ledger.reversal')}</span>}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function Journal({ params }: { params: Params }) {
  const { t } = useTranslation()
  return (
    <Loaded query={useLedger('journal', params)}>
      {(data) => <>
        <Entries entries={data.entries} />
        {data.has_more && <p className="text-sm text-text-secondary">{t('accounting.ledger.more')}</p>}
      </>}
    </Loaded>
  )
}

function Totals({ value }: { value: Turnover }) {
  const { t } = useTranslation()
  return (
    <dl className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-sm">
      {(['opening', 'debit', 'credit', 'closing'] as const).map((key) => (
        <div key={key} className="rounded-lg border border-border p-3">
          <dt className="text-text-secondary">
            {t(`accounting.ledger.${{ opening: 'opening', debit: 'turnoverDebit', credit: 'turnoverCredit', closing: 'closing' }[key]}`)}
          </dt>
          <dd className="font-semibold tabular-nums">{fmtNumber(value[key])}</dd>
        </div>
      ))}
    </dl>
  )
}

function Card({ params }: { params: Params }) {
  const { t } = useTranslation()
  return (
    <Loaded query={useLedger('card', params)}>
      {(data) => <>
        <Totals value={data} />
        <Entries entries={data.entries} />
        {data.truncated && <p className="text-sm text-text-secondary">{t('accounting.ledger.more')}</p>}
      </>}
    </Loaded>
  )
}

function Balance({ params }: { params: Params }) {
  const { t } = useTranslation()
  const columns = ['opening', 'debit', 'credit', 'closing'] as const
  const head = { opening: 'opening', debit: 'turnoverDebit', credit: 'turnoverCredit', closing: 'closing' }
  return (
    <Loaded query={useLedger('balance', params)}>
      {(data) => data.rows.length ? (
        <table className="w-full border border-border rounded-lg">
          <thead><tr className="bg-surface-secondary text-left">
            <th className={cell}>{t('accounting.material')}</th>
            {columns.map((c) => <th key={c} className={`${cell} text-right`}>{t(`accounting.ledger.${head[c]}`)}</th>)}
          </tr></thead>
          <tbody>
            {data.rows.map((row) => (
              <tr key={row.material_id ?? 0}>
                <td className={cell}>{row.material_name ?? '—'}</td>
                {columns.map((c) => <td key={c} className={num}>{fmtNumber(row[c])}</td>)}
              </tr>
            ))}
            <tr className="font-semibold">
              <td className={cell}>{t('accounting.ledger.total')}</td>
              {columns.map((c) => <td key={c} className={num}>{fmtNumber(data.total[c])}</td>)}
            </tr>
          </tbody>
        </table>
      ) : <EmptyState icon="📒" title={t('accounting.ledger.empty')} />}
    </Loaded>
  )
}

function Rules({ canEdit }: { canEdit: boolean }) {
  const { t } = useTranslation()
  const rules = usePostingRules()
  const [month, setMonth] = useState(businessToday().slice(0, 7))
  const rebuild = useAccountingWrite<{ month: string }>('post', () => '/ledger/rebuild', 'accounting.ledger.rebuilt')
  return (
    <Loaded query={rules}>
      {(data) => (
        <div className="flex flex-col gap-4">
          <table className="w-full max-w-3xl border border-border rounded-lg">
            <thead><tr className="bg-surface-secondary text-left">
              <th className={cell}>{t('accounting.ledger.operation')}</th>
              <th className={cell}>{t('accounting.ledger.debit')}</th>
              <th className={cell}>{t('accounting.ledger.credit')}</th>
              {canEdit && <th className={cell} />}
            </tr></thead>
            <tbody>{data.map((rule) => <RuleRow key={rule.id} rule={rule} canEdit={canEdit} />)}</tbody>
          </table>
          {canEdit && (
            <div className="flex flex-col gap-2">
              <p className="text-sm text-text-secondary">{t('accounting.ledger.rebuildHint')}</p>
              <div className="flex items-end gap-2">
                <Input type="month" className="w-44" value={month} max={businessToday().slice(0, 7)}
                  onChange={(e) => setMonth(e.target.value)} />
                <Button disabled={!month || rebuild.isPending} onClick={() => rebuild.mutate({ month: `${month}-01` })}>
                  {t('accounting.ledger.rebuild')}
                </Button>
              </div>
            </div>
          )}
        </div>
      )}
    </Loaded>
  )
}

function RuleRow({ rule, canEdit }: { rule: PostingRule; canEdit: boolean }) {
  const { t } = useTranslation()
  const [debit, setDebit] = useState(rule.debit)
  const [credit, setCredit] = useState(rule.credit)
  const save = useAccountingWrite<{ debit: string; credit: string }>(
    'put', () => `/posting-rules/${rule.id}`, 'accounting.ledger.saved')
  const valid = /^\d{4,10}$/.test(debit) && /^\d{4,10}$/.test(credit) && debit !== credit
  const dirty = debit !== rule.debit || credit !== rule.credit
  const label = t(`accounting.ledger.ops.${rule.op_type}.${rule.purpose}`, { defaultValue: `${rule.op_type} / ${rule.purpose}` })
  return (
    <tr>
      <td className={cell}>{label}</td>
      {canEdit ? <>
        <td className={cell}><Input aria-label={`${label} ${t('accounting.ledger.debit')}`} className="w-24" inputMode="numeric"
          maxLength={10} value={debit} onChange={(e) => setDebit(e.target.value)} /></td>
        <td className={cell}><Input aria-label={`${label} ${t('accounting.ledger.credit')}`} className="w-24" inputMode="numeric"
          maxLength={10} value={credit} onChange={(e) => setCredit(e.target.value)} /></td>
        <td className={cell}>
          <Button size="sm" disabled={!dirty || !valid || save.isPending} onClick={() => save.mutate({ debit, credit })}>
            {t('accounting.ledger.save')}
          </Button>
        </td>
      </> : <>
        <td className={cell}>{rule.debit}</td>
        <td className={cell}>{rule.credit}</td>
      </>}
    </tr>
  )
}

/** Приходы за период для сверки с ЭСФ на стороне «PROFK Учёт» (сторно — с минусом). */
function Receipts({ params }: { params: Params }) {
  const { t } = useTranslation()
  const query = useReceiptRegister(params.date_from, params.date_to)
  const download = () => downloadAccountingFile(
    'get', `/reports/receipts?${new URLSearchParams({ date_from: params.date_from, date_to: params.date_to, format: 'xlsx' })}`,
    undefined, 'uk-receipts.xlsx').catch((err) => toast.error(accountingError(err, t('accounting.errors.generic'), t)))
  return (
    <Loaded query={query}>
      {(rows) => rows.length ? (
        <div className="flex flex-col gap-3">
          {!inTwa() && (  // в Telegram WebView скачивание blob не работает
            <Button size="sm" variant="outline" className="self-start" onClick={() => void download()}>
              {t('accounting.ledger.exports.xlsx')}
            </Button>
          )}
          <table className="w-full border border-border rounded-lg">
            <thead><tr className="bg-surface-secondary text-left">
              <th className={cell}>{t('accounting.ledger.date')}</th>
              <th className={cell}>{t('accounting.ledger.receipts.number')}</th>
              <th className={cell}>{t('accounting.ledger.receipts.supplier')}</th>
              <th className={cell}>{t('accounting.ledger.receipts.inn')}</th>
              <th className={`${cell} text-right`}>{t('accounting.ledger.amount')}</th>
            </tr></thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.doc_id}>
                  <td className={cell}>{row.doc_date}</td>
                  <td className={cell}>
                    {row.doc_number ?? '—'}
                    {row.reversal_of_doc_id && <span className="text-text-muted"> · {t('accounting.ledger.reversal')}</span>}
                  </td>
                  <td className={cell}>{row.supplier ?? '—'}</td>
                  <td className={cell}>{row.supplier_inn ?? '—'}</td>
                  <td className={num}>{fmtNumber(row.amount)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <EmptyState icon="📒" title={t('accounting.ledger.receipts.empty')} />}
    </Loaded>
  )
}
