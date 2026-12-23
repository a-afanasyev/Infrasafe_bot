import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { useTranslation } from 'react-i18next'
import type { TFunction } from 'i18next'
import { apiClient } from '../../api/client'
import { twaClient } from '../../twa/twaClient'
import { safeErrorMessage } from '../../utils/errorMessage'
import { fetchFileAsDataUrl } from '../../api/fileDataUrl'

/**
 * Учёт материалов («Материалы v2»): прокси /api/v2/accounting. Цены и суммы —
 * только здесь, в учётной панели (R4). Права решает сервер, кнопки — по actions.
 */

export const ACCOUNTING_BASE = '/api/v2/accounting'

/** Панель открыта и в дашборде, и в TWA (склад, 3.4): у каждого свой клиент и токен. */
export const inTwa = () => window.location.pathname.startsWith(`${import.meta.env.BASE_URL.replace(/\/$/, '')}/twa/`)
export const accountingHttp = () => (inTwa() ? twaClient : apiClient)

/** Ввод количества/суммы: запятая → точка; только неотрицательное число без «1e3»/минуса. */
export const normalizeDecimal = (raw: string) => raw.trim().replace(',', '.')
export const isDecimal = (raw: string, scale: number) =>
  new RegExp(`^\\d{1,12}(\\.\\d{1,${scale}})?$`).test(normalizeDecimal(raw))
/** Число для показа; мусор из ответа — прочерк, а не «NaN». */
export const fmtNumber = (value: string | number) => {
  const n = Number(value)
  return Number.isFinite(n) ? n.toLocaleString('ru-RU', { maximumFractionDigits: 3 }) : '—'
}

export interface AccountingStatus {
  mode: 'prepare' | 'live'
  service: 'ok' | 'unavailable'
  ledger?: boolean
  signers?: Signers
}

/** Подписанты печатных форм (`ACCOUNTING_FORM_SIGNERS`): ФИО по должности, комиссия списком. */
export type Signers = Partial<Record<'director' | 'accountant' | 'storekeeper' | 'engineer', string>> & { commission?: string[] }

export interface Category {
  id: number
  name: string
  account_code: string
  /** Префикс артикула позиций («ЭЛ» → «ЭЛ-0001»); null — артикулы «K<id>-…». */
  prefix: string | null
}

export interface Material {
  id: number
  name: string
  name_uz?: string | null
  /** Артикул: префикс категории + номер, выдаёт сервис при создании. */
  sku: string | null
  category_id: number
  unit: string
  purchase_unit: string
  purchase_factor: string
  is_integer: boolean
  min_stock: string | null
  is_active: boolean
  /** Фото «как выглядит на складе»: есть — `GET /materials/{id}/photo`. */
  photo_media_id?: number | null
}

/** Справочник единиц: позиция хранит название строкой, переименование переписывает позиции. */
export interface Unit {
  id: number
  name: string
  name_uz: string | null
  is_active: boolean
}

/** Единицы для выбора: активные + текущие у позиции (скрытая не теряется при сохранении). */
export const unitOptions = (units: Unit[], ...current: string[]): string[] =>
  [...new Set([...units.filter((u) => u.is_active).map((u) => u.name), ...current.filter(Boolean)])]

export interface Supplier {
  id: number
  name: string
  inn: string | null
  contacts?: string | null
  is_active: boolean
}

/** Перенос даты прихода (`accounting.receipts.redate`): документ, партии и проводки — одной датой. */
export function useReceiptRedate() {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ id, doc_date, reason }: { id: number; doc_date: string; reason: string }) =>
      accountingHttp().post(`${ACCOUNTING_BASE}/receipts/${id}/redate`, { doc_date, reason }).then((r) => r.data),
    onSuccess: () => {
      toast.success(t('accounting.redate.done'))
      void queryClient.invalidateQueries({ queryKey: ['accounting'] })
    },
    onError: (err) => toast.error(accountingError(err, t('accounting.errors.generic'), t)),
  })
}

/** Правка записи справочника: PUT только заданных полей (`exclude_unset` в ядре и сервисе). */
export function useCatalogUpdate() {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ kind, id, body }: { kind: DeletableCatalog | 'units'; id: number; body: Record<string, unknown> }) =>
      accountingHttp().put(`${ACCOUNTING_BASE}/${kind}/${id}`, body).then((r) => r.data),
    onSuccess: () => {
      toast.success(t('accounting.saved'))
      void queryClient.invalidateQueries({ queryKey: ['accounting'] })
    },
    onError: (err) => toast.error(accountingError(err, t('accounting.errors.generic'), t)),
  })
}

export interface StockRow {
  material_id: number
  qty: string
  amount: string
}

export interface Issue {
  id: number
  doc_type: string
  op_date: string
  material_id: number
  material_name: string
  unit: string
  qty: string
  total_cost: string
  reversal_of_issue_id: number | null
}

/** Текст отказа: у сервиса учёта `detail = {code, message}` на русском; код ядра
 * (строка) — перевод `accounting.errors.codes.<код>`, если он есть. */
export function accountingError(error: unknown, fallback: string, t?: TFunction): string {
  const detail = (error as { response?: { data?: { detail?: unknown } } } | null)?.response?.data?.detail
  if (detail && typeof detail === 'object' && 'message' in detail && typeof detail.message === 'string') {
    return detail.message
  }
  const code = typeof detail === 'string' ? detail
    : detail && typeof detail === 'object' && 'code' in detail && typeof detail.code === 'string' ? detail.code : null
  const known = code && /^[a-z_]{1,64}$/.test(code) && t ? t(`accounting.errors.codes.${code}`, { defaultValue: '' }) : ''
  return known || safeErrorMessage(error, fallback)
}

export interface LoadedQuery<T = unknown> {
  isLoading: boolean
  isError: boolean
  error: unknown
  data?: T
  refetch: () => unknown
}

/** Данных ещё нет (загрузка или ошибка). Неудачное фоновое обновление экран не сбрасывает. */
export const notLoaded = (...queries: LoadedQuery[]): boolean =>
  queries.some((q) => q.isLoading || (q.isError && q.data === undefined))

/** Ручной артикул: только латиница, цифры и `- . / _`, заглавными — как хранит сервис
 *  (кириллическая «Е» в «ЕL-1» выглядит как латинская и обошла бы уникальность). */
export const manualSku = (value: string): string => value.toUpperCase().replace(/[^A-Z0-9._/-]/g, '')

/** Подпись позиции в списках: «ЭЛ-0001 · Лампа» — в выпадающем списке ищется и по артикулу. */
export const materialLabel = (m: { name: string; sku?: string | null }): string => (m.sku ? `${m.sku} · ${m.name}` : m.name)

const get = <T,>(path: string) => () => accountingHttp().get<T>(`${ACCOUNTING_BASE}${path}`).then((r) => r.data)

export const useAccountingStatus = () =>
  useQuery({ queryKey: ['accounting', 'status'], queryFn: get<AccountingStatus>('/status'), retry: false })
export const useCategories = () => useQuery({ queryKey: ['accounting', 'categories'], queryFn: get<Category[]>('/categories') })
export const useMaterials = () => useQuery({ queryKey: ['accounting', 'materials'], queryFn: get<Material[]>('/materials') })
export const useUnits = () => useQuery({ queryKey: ['accounting', 'units'], queryFn: get<Unit[]>('/units') })
export const useSuppliers = () => useQuery({ queryKey: ['accounting', 'suppliers'], queryFn: get<Supplier[]>('/suppliers') })
export const useStock = (enabled: boolean) =>
  useQuery({ queryKey: ['accounting', 'stock'], queryFn: get<StockRow[]>('/stock'), enabled })
export const useRequestIssues = (requestNumber: string, enabled: boolean) =>
  useQuery({
    queryKey: ['accounting', 'issues', requestNumber],
    queryFn: get<Issue[]>(`/requests/${encodeURIComponent(requestNumber)}/issues`),
    enabled,
    retry: false,
  })

/** POST/PUT в учёт: успех — тост и обновление всего раздела, отказ — текст сервиса. */
export function useAccountingWrite<TBody>(method: 'post' | 'put', path: (body: TBody) => string, okKey: string) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (body: TBody) => accountingHttp()[method](`${ACCOUNTING_BASE}${path(body)}`, body).then((r) => r.data),
    onSuccess: () => {
      toast.success(t(okKey))
      void queryClient.invalidateQueries({ queryKey: ['accounting'] })
    },
    onError: (err) => toast.error(accountingError(err, t('accounting.errors.generic'), t)),
  })
}

export interface UnresolvedRow {
  line_id: string
  request_number: string
  name: string
  qty: string
  executed_at: string | null
  address: string | null
}

export const useUnresolved = (enabled: boolean) =>
  useQuery({ queryKey: ['accounting', 'unresolved'], queryFn: get<UnresolvedRow[]>('/unresolved'), enabled })

export interface ResolveBody {
  line_id: string
  outcome: 'material' | 'old_stock' | 'rejected'
  material_id?: number
  qty?: string
}

export interface WasteRow {
  line_id: string
  request_number: string
  name: string
  unit: string | null
  qty: string
  photo_media_id: number | null
  address: string | null
}

export const useWasteQueue = () =>
  useQuery({ queryKey: ['accounting', 'waste'], queryFn: get<WasteRow[]>('/waste') })

export interface WasteDecision {
  line_id: string
  decision: 'confirm' | 'reject'
  qty?: string
}

export async function uploadAttachment(file: File): Promise<number> {
  const form = new FormData()
  form.append('file', file)
  const { data } = await accountingHttp().post<{ media_id: number }>(`${ACCOUNTING_BASE}/attachments`, form)
  return data.media_id
}

const materialPhotoPath = (id: number) => `${ACCOUNTING_BASE}/materials/${id}/photo`

/** Фото позиции data:-URL'ом (CSP запрещает blob: в img-src); в ключе media_id — новое фото = новый запрос. */
export const useMaterialPhoto = (material: Pick<Material, 'id' | 'photo_media_id'>, enabled = true) =>
  useQuery({
    queryKey: ['accounting', 'material-photo', material.id, material.photo_media_id],
    queryFn: () => fetchFileAsDataUrl(materialPhotoPath(material.id), accountingHttp()).then((f) => f.dataUrl),
    enabled: enabled && Boolean(material.photo_media_id),
    staleTime: Infinity,
  })

/** Загрузить (file) или убрать (null) фото позиции; media_id к позиции привязывает сервер. */
export function useMaterialPhotoChange(id: number) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (file: File | null) => {
      if (!file) return accountingHttp().delete<Material>(materialPhotoPath(id)).then((r) => r.data)
      const form = new FormData()
      form.append('file', file)
      return accountingHttp().post<Material>(materialPhotoPath(id), form).then((r) => r.data)
    },
    onSuccess: () => {
      toast.success(t('accounting.saved'))
      void queryClient.invalidateQueries({ queryKey: ['accounting', 'materials'] })
    },
    onError: (err) => toast.error(accountingError(err, t('accounting.errors.upload'), t)),
  })
}

export interface RequestMaterialLine {
  line_id: string
  kind?: string
  material_id: number | null
  material_name: string
  unit: string | null
  qty: string
  state: string
}

const requestBase = (n: string) => `/api/v2/requests/${encodeURIComponent(n)}`

export const useRequestMaterialLines = (requestNumber: string, enabled: boolean) =>
  useQuery({
    queryKey: ['accounting-request-lines', requestNumber],
    queryFn: () => accountingHttp().get<RequestMaterialLine[]>(`${requestBase(requestNumber)}/materials`).then((r) => r.data),
    enabled,
  })

export const useCostBearer = (requestNumber: string, enabled: boolean) =>
  useQuery({
    queryKey: ['request-cost-bearer', requestNumber],
    queryFn: () =>
      accountingHttp().get<{ cost_bearer: string }>(`${requestBase(requestNumber)}/cost-bearer`).then((r) => r.data),
    enabled,
  })

export function useSetCostBearer(requestNumber: string) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (value: string) => accountingHttp().put(`${requestBase(requestNumber)}/cost-bearer`, { cost_bearer: value }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ['request-cost-bearer', requestNumber] }),
    onError: (err) => toast.error(accountingError(err, t('accounting.errors.generic'), t)),
  })
}

export function useReverseIssue(requestNumber: string, onDone: () => void) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ id, reason }: { id: number; reason: string }) =>
      accountingHttp().post(`${ACCOUNTING_BASE}/issues/${id}/reverse`, { reason }),
    onSuccess: () => {
      onDone()
      toast.success(t('accounting.reversed'))
      void queryClient.invalidateQueries({ queryKey: ['accounting'] })
      void queryClient.invalidateQueries({ queryKey: ['accounting-request-lines', requestNumber] })
    },
    onError: (err) => toast.error(accountingError(err, t('accounting.errors.generic'), t)),
  })
}

export interface PurchaseLineBody {
  material_id: number
  qty: string
  price?: string | null
  source_kind: 'request' | 'deficit' | 'stock_up'
  source_ref?: string | null
}

export interface Purchase {
  id: number
  status: 'draft' | 'pending_approval' | 'approved' | 'closed'
  supplier_id: number | null
  supplier_name: string | null
  total_amount: string
  actor_name: string
  lines: {
    id: number
    material_id: number
    material_name: string
    purchase_unit: string
    qty: string
    qty_received: string
    price: string | null
    source_kind: string
    source_ref: string | null
  }[]
}

export interface PurchaseNeeds {
  deficit: { material_id: number; name: string; unit: string; purchase_factor: string; stock: string;
    min_stock: string; deficit: string }[]
  requests: { line_id: string; request_number: string; material_id: number | null; material_name: string;
    unit: string | null; qty: string; ordered: boolean }[]
}

export const usePurchases = (status?: Purchase['status']) =>
  useQuery({ queryKey: ['accounting', 'purchases', status ?? 'all'],
    queryFn: get<Purchase[]>(status ? `/purchases?status=${status}` : '/purchases') })
export const usePurchaseNeeds = () =>
  useQuery({ queryKey: ['accounting', 'purchase-needs'], queryFn: get<PurchaseNeeds>('/purchases/needs') })

export interface InventoryLine {
  material_id: number
  material_name: string
  unit: string
  is_integer: boolean
  qty_book: string
  qty_in_requests: string | null
  qty_fact: string | null
}

/** Расхождение как у сервера: в заявках больше учёта — на полке ожидается 0, не минус. */
export const inventoryDiff = (line: Pick<InventoryLine, 'qty_book' | 'qty_in_requests'>, fact: string): number =>
  Number(fact) - Math.max(Number(line.qty_book) - Number(line.qty_in_requests ?? 0), 0)

export interface Inventory {
  id: number
  status: 'counting' | 'posted' | 'aborted'
  started_by_name: string
  abort_reason: string | null
  lines: InventoryLine[]
}

export const useInventories = () =>
  useQuery({ queryKey: ['accounting', 'inventories'], queryFn: get<Inventory[]>('/inventories') })
export const useInventory = (id: number) =>
  useQuery({ queryKey: ['accounting', 'inventory', id], queryFn: get<Inventory>(`/inventories/${id}`), enabled: id > 0 })

// --- бухгалтерия (4.1) -------------------------------------------------------

export interface PostingRule { id: number; op_type: string; purpose: string; debit: string; credit: string }

export interface LedgerEntry {
  id: number
  op_date: string
  debit: string
  credit: string
  amount: string
  source_type: string
  material_name: string | null
  request_number: string | null
  building_name: string | null
  yard_name: string | null
  reversal_of: number | null
}

export interface Turnover { opening: string; debit: string; credit: string; closing: string }
export interface LedgerCard extends Turnover { account: string; entries: LedgerEntry[]; truncated: boolean }
export interface LedgerBalance {
  account: string
  rows: (Turnover & { material_id: number | null; material_name: string | null })[]
  total: Turnover
}
export interface LedgerJournal { entries: LedgerEntry[]; has_more: boolean }
export type LedgerView = 'journal' | 'card' | 'balance'
type LedgerResult = { journal: LedgerJournal; card: LedgerCard; balance: LedgerBalance }

export const usePostingRules = () =>
  useQuery({ queryKey: ['accounting', 'posting-rules'], queryFn: get<PostingRule[]>('/posting-rules') })

export function useLedger<V extends LedgerView>(view: V, params: { date_from: string; date_to: string; account: string }) {
  // журнал без счёта — все проводки периода; карточке и ОСВ счёт нужен
  const { account, ...period } = params
  const query = new URLSearchParams(account || view !== 'journal' ? params : period).toString()
  return useQuery({
    queryKey: ['accounting', 'ledger', view, query],
    queryFn: get<LedgerResult[V]>(`/ledger/${view}?${query}`),
    enabled: (/^\d{4,10}$/.test(account) || (view === 'journal' && !account)) && params.date_from <= params.date_to,
    retry: false,
  })
}

// --- закрытие месяца (4.2) ---------------------------------------------------

export interface Period {
  month: string
  closed_at: string | null
  closed_by: string | null
  reopen_log: { at: string; by: string; reason: string }[]
}
export interface PeriodBlocker { code: string; count?: number; month?: string; ledger?: string; stock?: string }

export const usePeriods = () => useQuery({ queryKey: ['accounting', 'periods'], queryFn: get<Period[]>('/periods') })
export const usePeriodBlockers = (month: string, enabled: boolean) =>
  useQuery({
    queryKey: ['accounting', 'period-blockers', month],
    queryFn: get<{ blockers: PeriodBlocker[] }>(`/periods/blockers?month=${encodeURIComponent(month)}`),
    enabled,
    retry: false,
  })

// --- выгрузка и сверка с ЭСФ (4.3) -------------------------------------------

export interface ExportBatch { month: string; version: number; created_by: string; created_at: string }
export interface ReceiptRegisterRow {
  doc_id: number
  doc_date: string
  doc_number: string | null
  supplier: string | null
  supplier_inn: string | null
  amount: string
  reversal_of_doc_id: number | null
}

export const useExports = (enabled: boolean) =>
  useQuery({ queryKey: ['accounting', 'exports'], queryFn: get<ExportBatch[]>('/exports'), enabled })
export const useReceiptRegister = (date_from: string, date_to: string) =>
  useQuery({
    queryKey: ['accounting', 'receipts-register', date_from, date_to],
    queryFn: get<ReceiptRegisterRow[]>(`/reports/receipts?${new URLSearchParams({ date_from, date_to })}`),
    enabled: Boolean(date_from && date_to) && date_from <= date_to,
    retry: false,
  })

/** Файл из учёта (blob): имя — из Content-Disposition, иначе `fallback`. В TWA не работает — только дашборд. */
export async function downloadAccountingFile(method: 'get' | 'post', path: string, body: unknown, fallback: string) {
  const http = accountingHttp()
  let response
  try {
    response = method === 'get'
      ? await http.get<Blob>(`${ACCOUNTING_BASE}${path}`, { responseType: 'blob' })
      : await http.post<Blob>(`${ACCOUNTING_BASE}${path}`, body, { responseType: 'blob' })
  } catch (err) {
    // отказ при responseType blob приходит Blob-ом — разобрать JSON, чтобы accountingError показал причину
    const failed = err as { response?: { data?: unknown } }
    if (failed.response?.data instanceof Blob) {
      try { failed.response.data = JSON.parse(await failed.response.data.text()) } catch { /* не JSON */ }
    }
    throw err
  }
  const disposition = String(response.headers['content-disposition'] ?? '')
  const url = URL.createObjectURL(response.data)
  const a = document.createElement('a')
  a.href = url
  a.download = /filename="([^"]+)"/.exec(disposition)?.[1] ?? fallback
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 30_000)
}

// --- печатные формы (4.4) ------------------------------------------------------

export interface ReceiptForm {
  id: number
  doc_type: string
  doc_date: string
  doc_number: string | null
  supplier: string | null
  supplier_inn: string | null
  reversal_of_doc_id: number | null
  warehouse: string | null
  lines: { material: string; unit: string; qty: string; amount: string }[]
}
export interface FormIssue extends Issue {
  request_number: string | null
  building_name?: string | null
  yard_name?: string | null
  executor_name?: string | null
}

export const useFormIssues = (date_from: string, date_to: string) =>
  useQuery({
    queryKey: ['accounting', 'form-issues', date_from, date_to],
    queryFn: get<FormIssue[]>(`/forms/issues?${new URLSearchParams({ date_from, date_to })}`),
    enabled: Boolean(date_from && date_to) && date_from <= date_to,
    retry: false,
  })

/** Что удаляет суперадмин (`accounting.records.delete`, решение владельца 2026-12-12). */
export type DeletableDocument = 'receipts' | 'issues'
export type DeletableCatalog = 'materials' | 'categories' | 'suppliers'

/** Удалить документ (с причиной) или запись справочника. Справочник с движениями
 *  сервис не удаляет, а скрывает — ответ `{result: 'hidden'}`. */
export function useAccountingDelete() {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (target: { kind: DeletableDocument; id: number; reason: string } | { kind: DeletableCatalog; id: number }) =>
      ('reason' in target
        ? accountingHttp().post(`${ACCOUNTING_BASE}/${target.kind}/${target.id}/delete`, { reason: target.reason })
        : accountingHttp().delete(`${ACCOUNTING_BASE}/${target.kind}/${target.id}`)
      ).then((r) => r.data as { deleted?: boolean; result?: 'deleted' | 'hidden' }),
    onSuccess: (data) => {
      toast.success(t(data.result === 'hidden' ? 'accounting.delete.hidden' : 'accounting.delete.done'))
      void queryClient.invalidateQueries({ queryKey: ['accounting'] })
    },
    onError: (err) => toast.error(accountingError(err, t('accounting.errors.generic'), t)),
  })
}

export const useFormReceipts = (date_from: string, date_to: string) =>
  useQuery({
    queryKey: ['accounting', 'form-receipts', date_from, date_to],
    queryFn: get<ReceiptRegisterRow[]>(`/forms/receipts?${new URLSearchParams({ date_from, date_to })}`),
    enabled: Boolean(date_from && date_to) && date_from <= date_to,
    retry: false,
  })

/** Заявка для учёта — без ФИО и телефона жителя (Р49, 4.5). */
export interface RequestCard {
  request_number: string
  category: string
  status: string
  address: string | null
  description: string
  executor_name: string | null
  created_at: string | null
  executed_at: string | null
  completed_at: string | null
}
export const useRequestCard = (requestNumber: string) =>
  useQuery({
    queryKey: ['accounting', 'request-card', requestNumber],
    queryFn: get<RequestCard>(`/requests/${encodeURIComponent(requestNumber)}`),
    enabled: /^\d{6}-\d{3}$/.test(requestNumber),
    retry: false,
  })

/** Оборотная ведомость (G1, 4.6): по материалу — начало, приход, расход, конец. */
export interface TurnoverRow {
  material_id: number
  material: string
  unit: string
  opening_qty: string
  opening_amount: string
  in_qty: string
  in_amount: string
  out_qty: string
  out_amount: string
  closing_qty: string
  closing_amount: string
}
export type ConsumptionGroup = 'object' | 'executor' | 'category' | 'doc_type'
export interface ConsumptionRow { key: string; amount: string; requests: number }
export interface Signals {
  no_materials: { request_number: string; category: string; executor: string | null; share: number }[]
  above_typical: { request_number: string; category: string; executor: string | null; amount: string; typical: string }[]
  executors: { executor: string; amount: string; waste_amount: string; own_issues: number; no_photo_issues: number }[]
  similar_photos: {
    enabled: boolean
    pairs: { distance: number; a: SimilarPhoto; b: SimilarPhoto }[]
    truncated: boolean
  } | null
}
export interface SimilarPhoto { id: number; request_number: string; category: string; uploaded_at: string | null }
const period = (date_from: string, date_to: string) => Boolean(date_from && date_to) && date_from <= date_to
export const useTurnover = (date_from: string, date_to: string) =>
  useQuery({
    queryKey: ['accounting', 'turnover', date_from, date_to],
    queryFn: get<TurnoverRow[]>(`/reports/turnover?${new URLSearchParams({ date_from, date_to })}`),
    enabled: period(date_from, date_to),
    retry: false,
  })
export const useConsumption = (date_from: string, date_to: string, group: ConsumptionGroup) =>
  useQuery({
    queryKey: ['accounting', 'consumption', date_from, date_to, group],
    queryFn: get<ConsumptionRow[]>(`/reports/consumption?${new URLSearchParams({ date_from, date_to, group })}`),
    enabled: period(date_from, date_to),
    retry: false,
  })
export const useSignals = (date_from: string, date_to: string) =>
  useQuery({
    queryKey: ['accounting', 'signals', date_from, date_to],
    queryFn: get<Signals>(`/reports/signals?${new URLSearchParams({ date_from, date_to })}`),
    enabled: period(date_from, date_to),
    retry: false,
  })
