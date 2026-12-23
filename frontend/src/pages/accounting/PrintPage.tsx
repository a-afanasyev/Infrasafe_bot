import { Fragment } from 'react'
import { useTranslation } from 'react-i18next'
import { useSearchParams } from 'react-router'
import { useQuery } from '@tanstack/react-query'
import LoadingSpinner from '../../components/shared/LoadingSpinner'
import { Button } from '@/components/ui/button'
import {
  ACCOUNTING_BASE, accountingError, accountingHttp, fmtNumber, inventoryDiff, useAccountingStatus, useInventory, useRequestIssues,
  type FormIssue, type Inventory, type ReceiptForm, type Signers,
} from '../../features/accounting/api'

/**
 * Печатные формы учёта (4.4, K7/Р52): HTML для печати из браузера, ru и uz в одной форме.
 * Номер формы — от номера документа учёта; подписанты — из настроек площадки (`/status`).
 * Открывается в новой вкладке: `?form=receipt&id=…`, `request&rn=…`, `summary|waste&from=…&to=…`,
 * `inventory|compare&id=…`.
 */
export type FormKind = 'receipt' | 'request' | 'summary' | 'waste' | 'inventory' | 'compare'
type Row = (string | number)[]
interface Sheet { number: string; date?: string; meta: [string, string][]; head: string[]; rows: Row[]; total?: string; signers: SignerKey[] }
type SignerKey = 'director' | 'accountant' | 'storekeeper' | 'engineer' | 'commission'

const th = 'border border-black px-2 py-1 text-left text-xs font-semibold'
const td = 'border border-black px-2 py-1 text-xs align-top'
const num = `${td} text-right whitespace-nowrap`

function useBoth() {
  const { i18n } = useTranslation()
  const ru = i18n.getFixedT('ru')
  const uz = i18n.getFixedT('uz')
  return (key: string, opts?: Record<string, unknown>) => {
    const a = ru(`accounting.forms.${key}`, opts)
    const b = uz(`accounting.forms.${key}`, opts)
    return a === b ? a : `${a} / ${b}`
  }
}

const fetchJson = <T,>(path: string) => () => accountingHttp().get<T>(`${ACCOUNTING_BASE}${path}`).then((r) => r.data)
/** Итог в копейках целыми — без накопления ошибки float на тысячах строк. */
const sum = (values: (string | number)[]) =>
  fmtNumber((values.reduce<number>((acc, v) => acc + Math.round(Number(v) * 100), 0) / 100).toFixed(2))
/** Сторно в сервисе хранится положительным со ссылкой на исходное — в акте оно с минусом. */
const sign = (i: FormIssue) => (i.reversal_of_issue_id ? -1 : 1)
const signed = (i: FormIssue) => sign(i) * Number(i.total_cost)
const basis = (i: FormIssue) => i.request_number ?? [i.building_name, i.yard_name].filter(Boolean).join(', ')

export default function PrintPage() {
  const [params] = useSearchParams()
  const form = params.get('form') as FormKind | null
  const id = Number(params.get('id') ?? 0)
  const rn = params.get('rn') ?? ''
  const from = params.get('from') ?? ''
  const to = params.get('to') ?? ''
  const L = useBoth()
  const status = useAccountingStatus()
  const receipt = useQuery({ queryKey: ['accounting', 'form-receipt', id], enabled: form === 'receipt' && id > 0,
    queryFn: fetchJson<ReceiptForm>(`/forms/receipts/${id}`), retry: false })
  const issues = useQuery({ queryKey: ['accounting', 'form-issues', form, from, to],
    enabled: (form === 'summary' || form === 'waste') && Boolean(from && to), retry: false,
    queryFn: fetchJson<FormIssue[]>(`/forms/issues?${new URLSearchParams({ date_from: from, date_to: to,
    })}&${form === 'waste' ? 'doc_type=waste' : 'doc_type=request&doc_type=object'}`) })
  const byRequest = useRequestIssues(rn, form === 'request' && Boolean(rn))
  const inventory = useInventory(form === 'inventory' || form === 'compare' ? id : 0)
  const query = form === 'receipt' ? receipt : form === 'request' ? byRequest
    : form === 'summary' || form === 'waste' ? issues : inventory

  if (!form || query.isLoading || status.isLoading) return <LoadingSpinner />
  if (query.isError || !query.data) {
    return <p className="p-6 text-sm">{accountingError(query.error, L('notFound'))}</p>
  }
  const sheet = build(form, query.data, { id, rn, from, to }, L)
  return <Printed title={L(`title.${form}`)} sheet={sheet} signers={status.data?.signers ?? {}} L={L} />
}

function build(form: FormKind, data: unknown, p: { id: number; rn: string; from: string; to: string },
  L: ReturnType<typeof useBoth>): Sheet {
  const period = `${p.from} — ${p.to}`
  if (form === 'receipt') {
    const r = data as ReceiptForm
    return {
      number: `ПО-${r.id}`, date: r.doc_date,
      meta: [[L('supplier'), r.supplier ? `${r.supplier}${r.supplier_inn ? `, ${L('inn')} ${r.supplier_inn}` : ''}` : '—'],
        [L('invoice'), r.doc_number ?? '—'], [L('warehouse'), r.warehouse ?? '—'],
        ...(r.reversal_of_doc_id ? [[L('reversalOf'), `ПО-${r.reversal_of_doc_id}`] as [string, string]] : [])],
      head: ['№', L('material'), L('unit'), L('qty'), L('amount')],
      rows: r.lines.map((l, i) => [i + 1, l.material, l.unit, fmtNumber(l.qty), fmtNumber(l.amount)]),
      total: sum(r.lines.map((l) => l.amount)), signers: ['storekeeper', 'accountant'],
    }
  }
  if (form === 'request' || form === 'summary' || form === 'waste') {
    const list = data as FormIssue[]
    const first = list[0]
    return {
      number: form === 'request' ? `АС-${p.rn}` : `${form === 'waste' ? 'АО' : 'СА'}-${p.from.replaceAll('-', '')}-${p.to.replaceAll('-', '')}`,
      meta: form === 'request'
        ? [[L('request'), p.rn], [L('address'), first ? basis({ ...first, request_number: null }) || '—' : '—'],
          [L('executor'), first?.executor_name ?? '—']]
        : [[L('period'), period]],
      head: ['№', L('date'), ...(form === 'request' ? [] : [L('basis')]), L('material'), L('unit'), L('qty'), L('amount')],
      rows: list.map((i, n) => [n + 1, i.op_date, ...(form === 'request' ? [] : [basis(i) || '—']),
        i.reversal_of_issue_id ? `${i.material_name} (${L('reversal')})` : i.material_name, i.unit,
        fmtNumber(sign(i) * Number(i.qty)), fmtNumber(signed(i))]),
      total: sum(list.map(signed)), signers: form === 'request' ? ['engineer', 'storekeeper', 'accountant'] : ['director', 'engineer', 'accountant'],
    }
  }
  const inv = data as Inventory
  if (form === 'inventory') {
    return {
      number: `ИНВ-${inv.id}`, meta: [[L('status'), L(`inventoryStatus.${inv.status}`)]],
      head: ['№', L('material'), L('unit'), L('fact')],
      rows: inv.lines.map((l, i) => [i + 1, l.material_name, l.unit, l.qty_fact == null ? '' : fmtNumber(l.qty_fact)]),
      signers: ['commission', 'storekeeper'],
    }
  }
  return {
    number: `СВ-${inv.id}`, meta: [[L('inventory'), `ИНВ-${inv.id}`]],
    head: ['№', L('material'), L('unit'), L('book'), L('inRequests'), L('fact'), L('surplus'), L('shortage')],
    rows: inv.lines.map((l, i) => {
      const diff = l.qty_fact == null ? 0 : inventoryDiff(l, l.qty_fact)
      return [i + 1, l.material_name, l.unit, fmtNumber(l.qty_book), fmtNumber(l.qty_in_requests ?? 0), l.qty_fact == null ? '' : fmtNumber(l.qty_fact),
        diff > 0 ? fmtNumber(diff) : '', diff < 0 ? fmtNumber(-diff) : '']
    }),
    signers: ['commission', 'storekeeper', 'accountant'],
  }
}

function Printed({ title, sheet, signers, L }: { title: string; sheet: Sheet; signers: Signers; L: ReturnType<typeof useBoth> }) {
  const names = (key: SignerKey): string[] => {
    const value = signers[key]
    return key === 'commission' ? (Array.isArray(value) ? value : []) : [typeof value === 'string' ? value : '']
  }
  return (
    <div className="mx-auto max-w-[210mm] bg-white p-8 text-black print:p-0">
      <div className="mb-4 flex justify-end print:hidden">
        <Button size="sm" onClick={() => window.print()}>{L('print')}</Button>
      </div>
      <h1 className="text-center text-base font-bold">{title} № {sheet.number}</h1>
      {sheet.date && <p className="text-center text-sm">{L('date')}: {sheet.date}</p>}
      <dl className="my-4 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
        {sheet.meta.map(([k, v]) => <Fragment key={k}><dt className="font-semibold">{k}</dt><dd>{v}</dd></Fragment>)}
      </dl>
      <table className="w-full border-collapse">
        <thead><tr>{sheet.head.map((h) => <th key={h} className={th}>{h}</th>)}</tr></thead>
        <tbody>
          {sheet.rows.map((row, i) => (
            <tr key={i}>{row.map((c, j) => <td key={j} className={j >= row.length - 2 && typeof c === 'string' && /^-?[\d\s.,]+$/.test(c) ? num : td}>{c}</td>)}</tr>
          ))}
          {sheet.total !== undefined && (
            <tr><td className={`${td} font-semibold`} colSpan={sheet.head.length - 1}>{L('total')}</td><td className={`${num} font-semibold`}>{sheet.total}</td></tr>
          )}
        </tbody>
      </table>
      <div className="mt-8 flex flex-col gap-4 text-sm">
        {sheet.signers.flatMap((key) => {
          const list = names(key)
          return (list.length ? list : ['']).map((name, i) => (
            <div key={`${key}-${i}`} className="grid grid-cols-[1fr_8rem_1fr] items-end gap-3">
              <span>{L(`signer.${key}`)}</span>
              <span className="border-b border-black" />
              <span className="border-b border-black">{name}</span>
            </div>
          ))
        })}
      </div>
    </div>
  )
}
