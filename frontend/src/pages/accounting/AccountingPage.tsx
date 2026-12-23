import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'
import { usePageTitle } from '../../hooks/usePageTitle'
import { useAuthStore } from '../../stores/authStore'
import { hasAction } from '../../authz/actions'
import LoadingSpinner from '../../components/shared/LoadingSpinner'
import EmptyState from '../../components/shared/EmptyState'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import {
  accountingError, fmtNumber, inTwa, isDecimal, normalizeDecimal, notLoaded, uploadAttachment, useAccountingStatus, useAccountingWrite, useCategories, useMaterials,
  manualSku, materialLabel, unitOptions, useAccountingDelete, usePurchases, useStock, useSuppliers, useUnits, type DeletableCatalog,
  type Material,
} from '../../features/accounting/api'
import ConfirmDialog from '../../components/shared/ConfirmDialog'
import UnresolvedTab from './UnresolvedTab'
import WasteTab from './WasteTab'
import ObjectIssueTab from './ObjectIssueTab'
import PurchasesTab from './PurchasesTab'
import InventoryTab from './InventoryTab'
import LedgerTab from './LedgerTab'
import FormsTab from './FormsTab'
import ReportsTab from './ReportsTab'
import DocumentsTab from './DocumentsTab'
import LabelsTab from './LabelsTab'
import { LoadState } from './Loaded'
import CatalogEditDialog, { type CatalogEditTarget } from './CatalogEditDialog'

type Tab = 'stock' | 'catalog' | 'receipt' | 'purchases' | 'inventory' | 'unresolved' | 'object' | 'waste' | 'ledger' | 'forms'
  | 'reports' | 'documents' | 'labels'
/** Группы вкладок: склад отдельно, движения, справочники, отчёты. Подпись группы —
 *  `accounting.tabGroups.<key>`; у «Склада» подписи нет (дублировала бы вкладку). */
const TAB_GROUPS: { key: string; caption: boolean; tabs: Tab[] }[] = [
  { key: 'stock', caption: false, tabs: ['stock'] },
  { key: 'movements', caption: true, tabs: ['receipt', 'purchases', 'object', 'unresolved', 'waste', 'inventory', 'documents'] },
  { key: 'catalogs', caption: true, tabs: ['catalog', 'labels'] },
  { key: 'reports', caption: true, tabs: ['reports', 'ledger', 'forms'] },
]
const fmt = fmtNumber
const cell = 'px-3 py-2 text-sm text-text-primary'
/** Префикс артикула — латиницей по-узбекски (решение владельца 2026-12-12): заглавные A–Z и цифры. */
const skuPrefix = (value: string) => value.toUpperCase().replace(/[^A-Z0-9]/g, '')

/**
 * Учётная панель (минимум этапа 2): склад с суммами, справочник, приход с
 * фото накладной. Вход — `accounting.panel`; кладовщику и бухгалтеру
 * `dashboard.use` не нужен. Кнопки — по действиям, решает сервер.
 */
export default function AccountingPage({ actions: given }: { actions?: string[] } = {}) {
  const { t } = useTranslation()
  usePageTitle(t('accounting.title'))
  const stored = useAuthStore((s) => s.user?.actions)
  const actions = given ?? stored  // в TWA (склад) — из профиля
  const status = useAccountingStatus()
  const canStock = hasAction(actions, 'accounting.stock.read')
  const canCatalog = hasAction(actions, 'accounting.catalog.manage')
  const canReceipt = hasAction(actions, 'accounting.receipts.post')
  const canResolve = hasAction(actions, 'accounting.issues.resolve')
  const canWaste = hasAction(actions, 'accounting.waste.decide')
  const canObject = hasAction(actions, 'accounting.issues.object')
  const canPurchase = hasAction(actions, 'accounting.purchases.manage')
  const canApprove = hasAction(actions, 'accounting.purchases.approve')
  const canInventory = hasAction(actions, 'accounting.inventory.manage')
  const canUnlock = hasAction(actions, 'accounting.inventory.unlock')
  const canPostInventory = hasAction(actions, 'accounting.inventory.post')
  const canReports = hasAction(actions, 'accounting.reports.read')
  // Удаление ошибочных записей: по умолчанию только суперадмин (решение владельца 2026-12-12).
  const canDelete = hasAction(actions, 'accounting.records.delete')
  // Перенос даты прихода: бухгалтер материалов и суперадмин (решение владельца 2026-12-12).
  const canRedate = hasAction(actions, 'accounting.receipts.redate')
  const [tab, setTab] = useState<Tab>(canStock ? 'stock' : 'catalog')

  if (status.isLoading) return <LoadingSpinner />
  if (status.isError || status.data?.service !== 'ok') {
    return <div className="p-6"><EmptyState icon="📦" title={t('accounting.unavailable')} /></div>
  }
  const live = status.data.mode === 'live'
  const tabs: Tab[] = [
    ...(canStock ? ['stock' as const] : []), 'catalog',
    ...(canStock && !inTwa() ? ['labels' as const] : []),  // наклейки печатаются из браузера дашборда
    ...(live ? [
      ...(canReceipt ? ['receipt' as const] : []),
      ...(canStock && (canPurchase || canApprove) ? ['purchases' as const] : []),
      ...(canStock && (canInventory || canUnlock || canPostInventory) ? ['inventory' as const] : []),
      ...(canObject ? ['object' as const] : []),
      ...(canResolve ? ['unresolved' as const] : []), ...(canWaste ? ['waste' as const] : []),
      ...(canReports && !inTwa() ? ['reports' as const] : []),
      ...(canReports && status.data.ledger ? ['ledger' as const] : []),
      ...(canStock && !inTwa() ? ['forms' as const] : []),  // печать — из браузера дашборда
      ...((canDelete || canRedate) && !inTwa() ? ['documents' as const] : []),
    ] : []),
  ]

  return (
    <div className="p-6 flex flex-col gap-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-xl font-semibold text-text-primary">{t('accounting.title')}</h1>
        {!live && <span className="text-sm text-text-secondary">{t('accounting.prepareMode')}</span>}
      </div>
      <div className="flex flex-wrap items-end gap-x-6 gap-y-3">
        {TAB_GROUPS.map((group) => {
          const shown = group.tabs.filter((key) => tabs.includes(key))
          if (!shown.length) return null
          const caption = t(`accounting.tabGroups.${group.key}`)
          return (
            <div key={group.key} className="flex flex-col gap-1">
              {group.caption && <span className="text-xs text-text-secondary">{caption}</span>}
              <div className="flex flex-wrap gap-2" role="tablist" aria-label={caption}>
                {shown.map((key) => (
                  <Button key={key} role="tab" aria-selected={tab === key} size="sm"
                    variant={tab === key ? 'default' : 'outline'} onClick={() => setTab(key)}>
                    {t(`accounting.tabs.${key}`)}
                  </Button>
                ))}
              </div>
            </div>
          )
        })}
      </div>
      {tab === 'stock' && canStock && <StockTab />}
      {tab === 'catalog' && (
        <CatalogTab canEdit={canCatalog} canDelete={canDelete} canPhoto={hasAction(actions, 'accounting.materials.photo')} />
      )}
      {tab === 'receipt' && canReceipt && live && <ReceiptTab />}
      {tab === 'purchases' && canStock && live && <PurchasesTab canManage={canPurchase} canApprove={canApprove} />}
      {tab === 'inventory' && canStock && live && <InventoryTab canManage={canInventory} canPost={canPostInventory} canUnlock={canUnlock} />}
      {tab === 'object' && canObject && live && (
        <ObjectIssueTab canBackdate={hasAction(actions, 'accounting.issues.backdate')} canAttach={canReceipt} />
      )}
      {tab === 'unresolved' && canResolve && live && <UnresolvedTab />}
      {tab === 'waste' && canWaste && live && <WasteTab />}
      {tab === 'ledger' && canReports && live && status.data.ledger && (
        <LedgerTab canEdit={hasAction(actions, 'accounting.periods.close')} />
      )}
      {tab === 'forms' && canStock && live && <FormsTab />}
      {tab === 'reports' && canReports && live && <ReportsTab />}
      {tab === 'documents' && (canDelete || canRedate) && live && <DocumentsTab canDelete={canDelete} canRedate={canRedate} />}
      {tab === 'labels' && canStock && <LabelsTab />}
    </div>
  )
}

function StockTab() {
  const { t } = useTranslation()
  const stock = useStock(true)
  const materials = useMaterials()
  if (notLoaded(stock, materials)) return <LoadState queries={[stock, materials]} />
  const byId = new Map((materials.data ?? []).map((m) => [m.id, m]))
  const rows = stock.data ?? []
  if (!rows.length) return <EmptyState icon="📦" title={t('accounting.stockEmpty')} />
  const total = rows.reduce((sum, row) => sum + Number(row.amount), 0)
  return (
    <table className="w-full border border-border rounded-lg">
      <thead><tr className="bg-surface-secondary text-left">
        <th className={cell}>{t('accounting.sku')}</th>
        <th className={cell}>{t('accounting.material')}</th>
        <th className={cell}>{t('accounting.qty')}</th>
        <th className={cell}>{t('accounting.amount')}</th>
      </tr></thead>
      <tbody>
        {rows.map((row) => {
          const material = byId.get(row.material_id)
          const low = material?.min_stock != null && Number(row.qty) < Number(material.min_stock)
          return (
            <tr key={row.material_id} className="border-t border-border">
              <td className={`${cell} whitespace-nowrap`}>{material?.sku ?? '—'}</td>
              <td className={cell}>{material?.name ?? `#${row.material_id}`}</td>
              <td className={`${cell} ${low ? 'text-red-600 font-medium' : ''}`}>{fmt(row.qty)} {material?.unit}</td>
              <td className={cell}>{fmt(row.amount)}</td>
            </tr>
          )
        })}
        <tr className="border-t border-border font-medium">
          <td className={cell} colSpan={3}>{t('accounting.total')}</td>
          <td className={cell}>{fmt(total)}</td>
        </tr>
      </tbody>
    </table>
  )
}

interface CatalogTableProps {
  labelledBy: string
  headers: string[]
  rows: [number, string[]][]
  /** id скрытых записей (были движения — удаление их скрыло). */
  hidden?: Set<number>
  /** Есть — «Удалить» в столбце действий (право `accounting.records.delete`). */
  onDelete?: (id: number) => void
  /** Есть — «Изменить» в столбце действий (право `accounting.catalog.manage`); скрытую тоже — вернуть в выбор. */
  onEdit?: (id: number) => void
  /** id записей с фото — у них «Фото» (просмотр всем, кто видит справочник). */
  photos?: Set<number>
  onPhoto?: (id: number) => void
}

/** Таблица справочника: заголовки + строки; пусто — одна строка «Нет записей». */
function CatalogTable({ labelledBy, headers, rows, hidden, onDelete, onEdit, photos, onPhoto }: CatalogTableProps) {
  const { t } = useTranslation()
  const actions = Boolean(onDelete || onEdit || (onPhoto && photos?.size))
  const columns = headers.length + (actions ? 1 : 0)
  return (
    <div className="overflow-x-auto">
      <table aria-labelledby={labelledBy} className="w-full border border-border rounded-lg">
        <thead><tr className="bg-surface-secondary text-left">
          {headers.map((h) => <th key={h} className={cell}>{h}</th>)}
          {actions && <th className={cell} />}
        </tr></thead>
        <tbody>
          {rows.length === 0 ? (
            <tr className="border-t border-border">
              <td className={`${cell} text-text-secondary`} colSpan={columns}>{t('accounting.catalogTable.empty')}</td>
            </tr>
          ) : rows.map(([id, cells]) => (
            <tr key={id} className={`border-t border-border ${hidden?.has(id) ? 'opacity-60' : ''}`}>
              {cells.map((value, i) => (
                <td key={i} className={cell}>
                  {value}
                  {i === 0 && hidden?.has(id) && (
                    <span className="ml-2 text-xs text-text-secondary">{t('accounting.delete.hiddenMark')}</span>
                  )}
                </td>
              ))}
              {actions && (
                <td className={cell}>
                  <div className="flex flex-wrap gap-2">
                    {onPhoto && photos?.has(id) && (
                      <Button size="sm" variant="outline" onClick={() => onPhoto(id)}>{t('accounting.photo.button')}</Button>
                    )}
                    {onEdit && (
                      <Button size="sm" variant="outline" onClick={() => onEdit(id)}>{t('accounting.edit.button')}</Button>
                    )}
                    {onDelete && !hidden?.has(id) && (
                      <Button size="sm" variant="outline" onClick={() => onDelete(id)}>{t('accounting.delete.button')}</Button>
                    )}
                  </div>
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function CatalogTab({ canEdit, canDelete, canPhoto }: { canEdit: boolean; canDelete: boolean; canPhoto: boolean }) {
  const { t } = useTranslation()
  const categories = useCategories()
  const materials = useMaterials()
  const suppliers = useSuppliers()
  const units = useUnits()
  const addUnit = useAccountingWrite<{ name: string }>('post', () => '/units', 'accounting.saved')
  const [unit, setUnit] = useState('')
  const addCategory = useAccountingWrite<{ name: string; prefix?: string }>('post', () => '/categories', 'accounting.saved')
  const addMaterial = useAccountingWrite<Partial<Material>>('post', () => '/materials', 'accounting.saved')
  const addSupplier = useAccountingWrite<{ name: string; inn?: string }>('post', () => '/suppliers', 'accounting.saved')
  const [category, setCategory] = useState({ name: '', prefix: '' })
  const [editing, setEditing] = useState<CatalogEditTarget | null>(null)
  /** «Изменить» — только с правом на справочник; строка ищется в загруженном списке. */
  const editor = (kind: CatalogEditTarget['kind'], rows: { id: number }[] | undefined) =>
    canEdit ? (id: number) => {
      const row = rows?.find((r) => r.id === id)
      if (row) setEditing({ kind, row } as CatalogEditTarget)
    } : undefined
  const [material, setMaterial] = useState({ name: '', sku: '', unit: 'шт', category_id: '', is_integer: true })
  const [supplier, setSupplier] = useState('')
  const remove = useAccountingDelete()
  const [toDelete, setToDelete] = useState<{ kind: DeletableCatalog; id: number; name: string } | null>(null)
  const deleter = (kind: DeletableCatalog, rows: { id: number; name: string }[] | undefined) => canDelete
    ? (id: number) => setToDelete({ kind, id, name: rows?.find((r) => r.id === id)?.name ?? '' })
    : undefined

  if (notLoaded(categories, materials, suppliers, units)) return <LoadState queries={[categories, materials, suppliers, units]} />
  const categoryName = new Map((categories.data ?? []).map((c) => [c.id, c.name]))
  const perCategory = new Map<number, number>()
  for (const m of materials.data ?? []) perCategory.set(m.category_id, (perCategory.get(m.category_id) ?? 0) + 1)
  return (
    <div className="grid gap-6 lg:grid-cols-2">
      <section className="flex flex-col gap-3 lg:col-span-2">
        <h2 id="catalog-materials" className="font-semibold text-text-primary">{t('accounting.materials')}</h2>
        <CatalogTable labelledBy="catalog-materials" onDelete={deleter('materials', materials.data)}
          onEdit={editor('materials', materials.data)}
          // с правом на фото «Фото» у каждой позиции (добавить), без него — только у позиций с фото (посмотреть)
          photos={new Set((materials.data ?? []).filter((m) => canPhoto || m.photo_media_id).map((m) => m.id))}
          onPhoto={(id) => {
            const row = materials.data?.find((m) => m.id === id)
            if (row) setEditing({ kind: 'photo', row })
          }}
          hidden={new Set((materials.data ?? []).filter((m) => !m.is_active).map((m) => m.id))}
          headers={[t('accounting.sku'), t('accounting.material'), t('accounting.unit'), t('accounting.category'),
            t('accounting.isInteger'), t('accounting.catalogTable.minStock')]}
          rows={(materials.data ?? []).map((m) => [m.id, [m.sku ?? '—', m.name, m.unit, categoryName.get(m.category_id) ?? '—',
            m.is_integer ? t('accounting.catalogTable.yes') : '—', m.min_stock ? fmt(m.min_stock) : '—']])} />
        {canEdit && (
          <form className="flex flex-wrap gap-2" onSubmit={(e) => {
            e.preventDefault()
            addMaterial.mutate({ ...material, sku: material.sku.trim() || null, category_id: Number(material.category_id) },
              { onSuccess: () => setMaterial((m) => ({ ...m, name: '', sku: '' })) })
          }}>
            <Input aria-label={t('accounting.sku')} placeholder={t('accounting.skuAuto')} className="w-32"
              value={material.sku} onChange={(e) => setMaterial({ ...material, sku: manualSku(e.target.value) })} />
            <Input aria-label={t('accounting.material')} placeholder={t('accounting.material')} className="flex-1 min-w-40"
              value={material.name} onChange={(e) => setMaterial({ ...material, name: e.target.value })} />
            <select aria-label={t('accounting.unit')} className="rounded-md border border-border bg-transparent px-2 text-sm"
              value={material.unit} onChange={(e) => setMaterial({ ...material, unit: e.target.value })}>
              <option value="">{t('accounting.unit')}</option>
              {unitOptions(units.data ?? []).map((u) => <option key={u} value={u}>{u}</option>)}
            </select>
            <select aria-label={t('accounting.category')} className="rounded-md border border-border bg-transparent px-2 text-sm"
              value={material.category_id} onChange={(e) => setMaterial({ ...material, category_id: e.target.value })}>
              <option value="">{t('accounting.category')}</option>
              {(categories.data ?? []).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
            <label className="flex items-center gap-1 text-sm text-text-secondary">
              <input type="checkbox" checked={material.is_integer}
                onChange={(e) => setMaterial({ ...material, is_integer: e.target.checked })} />
              {t('accounting.isInteger')}
            </label>
            <Button size="sm" type="submit"
              disabled={!material.name.trim() || !unitOptions(units.data ?? []).includes(material.unit) || !material.category_id
                || addMaterial.isPending}>
              {t('accounting.add')}
            </Button>
          </form>
        )}
      </section>
      <section className="flex flex-col gap-3">
        <h2 id="catalog-categories" className="font-semibold text-text-primary">{t('accounting.categories')}</h2>
        <CatalogTable labelledBy="catalog-categories" onDelete={deleter('categories', categories.data)}
          onEdit={editor('categories', categories.data)}
          headers={[t('accounting.category'), t('accounting.skuPrefix'), t('accounting.catalogTable.account'),
            t('accounting.catalogTable.materialsCount')]}
          rows={(categories.data ?? []).map((c) => [c.id, [c.name, c.prefix ?? `K${c.id}`, c.account_code || '—',
            String(perCategory.get(c.id) ?? 0)]])} />
        {canEdit && (
          <form className="flex gap-2" onSubmit={(e) => {
            e.preventDefault()
            addCategory.mutate({ name: category.name.trim(), prefix: category.prefix.trim() || undefined },
              { onSuccess: () => setCategory({ name: '', prefix: '' }) })
          }}>
            <Input aria-label={t('accounting.category')} placeholder={t('accounting.category')} value={category.name}
              onChange={(e) => setCategory({ ...category, name: e.target.value })} />
            <Input aria-label={t('accounting.skuPrefix')} placeholder={t('accounting.skuPrefixHint')} className="w-28"
              maxLength={6} value={category.prefix}
              onChange={(e) => setCategory({ ...category, prefix: skuPrefix(e.target.value) })} />
            <Button size="sm" type="submit" disabled={!category.name.trim() || addCategory.isPending}>{t('accounting.add')}</Button>
          </form>
        )}
      </section>
      <section className="flex flex-col gap-3">
        <h2 id="catalog-suppliers" className="font-semibold text-text-primary">{t('accounting.suppliers')}</h2>
        <CatalogTable labelledBy="catalog-suppliers" onDelete={deleter('suppliers', suppliers.data)}
          onEdit={editor('suppliers', suppliers.data)}
          hidden={new Set((suppliers.data ?? []).filter((s) => !s.is_active).map((s) => s.id))}
          headers={[t('accounting.supplier'), t('accounting.catalogTable.inn')]}
          rows={(suppliers.data ?? []).map((s) => [s.id, [s.name, s.inn || '—']])} />
        {canEdit && (
          <form className="flex gap-2" onSubmit={(e) => {
            e.preventDefault()
            addSupplier.mutate({ name: supplier.trim() }, { onSuccess: () => setSupplier('') })
          }}>
            <Input aria-label={t('accounting.supplier')} placeholder={t('accounting.supplier')} value={supplier}
              onChange={(e) => setSupplier(e.target.value)} />
            <Button size="sm" type="submit" disabled={!supplier.trim() || addSupplier.isPending}>{t('accounting.add')}</Button>
          </form>
        )}
      </section>
      <section className="flex flex-col gap-3">
        <h2 id="catalog-units" className="font-semibold text-text-primary">{t('accounting.units')}</h2>
        <CatalogTable labelledBy="catalog-units" onEdit={editor('units', units.data)}
          hidden={new Set((units.data ?? []).filter((u) => !u.is_active).map((u) => u.id))}
          headers={[t('accounting.unit'), t('accounting.edit.nameUz')]}
          rows={(units.data ?? []).map((u) => [u.id, [u.name, u.name_uz || '—']])} />
        {canEdit && (
          <form className="flex gap-2" onSubmit={(e) => {
            e.preventDefault()
            addUnit.mutate({ name: unit.trim() }, { onSuccess: () => setUnit('') })
          }}>
            <Input aria-label={t('accounting.unit')} placeholder={t('accounting.unit')} maxLength={30} value={unit}
              onChange={(e) => setUnit(e.target.value)} />
            <Button size="sm" type="submit" disabled={!unit.trim() || addUnit.isPending}>{t('accounting.add')}</Button>
          </form>
        )}
      </section>
      <CatalogEditDialog target={editing} categories={categories.data ?? []} units={units.data ?? []}
        canPhoto={canPhoto} onClose={() => setEditing(null)} />
      <ConfirmDialog open={toDelete !== null} onOpenChange={(open) => { if (!open) setToDelete(null) }}
        title={t('accounting.delete.catalogTitle')}
        description={t('accounting.delete.catalogText', { name: toDelete?.name ?? '' })}
        confirmLabel={t('accounting.delete.catalogConfirm')} variant="danger" loading={remove.isPending}
        onConfirm={() => { if (toDelete) remove.mutate({ kind: toDelete.kind, id: toDelete.id }) }} />
    </div>
  )
}

interface ReceiptLine { material_id: string; qty: string; amount: string }
const emptyLine = (): ReceiptLine => ({ material_id: '', qty: '', amount: '' })
const today = () => new Date().toLocaleDateString('sv-SE')

function ReceiptTab() {
  const { t } = useTranslation()
  const materials = useMaterials()
  const suppliers = useSuppliers()
  const post = useAccountingWrite<object>('post', () => '/receipts', 'accounting.receiptPosted')
  const purchases = usePurchases('approved')
  const [purchaseId, setPurchaseId] = useState('')
  const [supplierId, setSupplierId] = useState('')
  const [docNumber, setDocNumber] = useState('')
  const [docDate, setDocDate] = useState(today())
  const [mediaIds, setMediaIds] = useState<number[]>([])
  const [uploading, setUploading] = useState(false)
  const [lines, setLines] = useState<ReceiptLine[]>([emptyLine()])

  const setLine = (index: number, patch: Partial<ReceiptLine>) =>
    setLines((all) => all.map((line, i) => (i === index ? { ...line, ...patch } : line)))
  const filled = lines.filter((l) => l.material_id && isDecimal(l.qty, 3) && Number(normalizeDecimal(l.qty)) > 0
    && isDecimal(l.amount, 2))
  const ready = !uploading && filled.length > 0 && filled.length === lines.length && mediaIds.length > 0 && !!docDate

  const upload = async (files: File[]) => {
    setUploading(true)
    const results = await Promise.allSettled(files.map(uploadAttachment))
    const ids = results.flatMap((r) => (r.status === 'fulfilled' ? [r.value] : []))
    setMediaIds((prev) => [...prev, ...ids])
    const failed = results.find((r): r is PromiseRejectedResult => r.status === 'rejected')
    if (failed) toast.error(accountingError(failed.reason, t('accounting.errors.upload'), t))
    setUploading(false)
  }
  const submit = () => post.mutate({
    purchase_id: purchaseId ? Number(purchaseId) : null,
    supplier_id: supplierId ? Number(supplierId) : null, doc_number: docNumber || null, doc_date: docDate,
    attachment_media_ids: mediaIds,
    lines: lines.map((l) => ({
      material_id: Number(l.material_id), qty: normalizeDecimal(l.qty), amount: normalizeDecimal(l.amount),
    })),
  }, {
    onSuccess: () => { setLines([emptyLine()]); setMediaIds([]); setDocNumber(''); setPurchaseId('') },
  })

  if (notLoaded(materials, suppliers)) return <LoadState queries={[materials, suppliers]} />
  return (
    <div className="flex flex-col gap-3 max-w-3xl">
      {purchases.isError && <LoadState queries={[purchases]} />}
      <div className="flex flex-wrap gap-2">
        <select aria-label={t('accounting.purchases.forPurchase')} className="rounded-md border border-border bg-transparent px-2 text-sm"
          value={purchaseId} onChange={(e) => {
            setPurchaseId(e.target.value)
            const chosen = (purchases.data ?? []).find((p) => String(p.id) === e.target.value)
            if (!chosen) return
            setSupplierId(chosen.supplier_id ? String(chosen.supplier_id) : '')
            const rest = chosen.lines.filter((l) => Number(l.qty) > Number(l.qty_received))
            const fixed = (n: number, digits: number) => String(Number(n.toFixed(digits)))
            setLines(rest.length ? rest.map((l) => {
              const qty = Number(fixed(Number(l.qty) - Number(l.qty_received), 3))
              return { material_id: String(l.material_id), qty: String(qty),
                amount: l.price === null ? '' : (Number(l.price) * qty).toFixed(2) }
            }) : [emptyLine()])
          }}>
          <option value="">{t('accounting.purchases.noPurchase')}</option>
          {(purchases.data ?? []).filter((p) => p.status === 'approved').map((p) => (
            <option key={p.id} value={p.id}>№{p.id} {p.supplier_name ?? ''}</option>
          ))}
        </select>
        <select aria-label={t('accounting.supplier')} className="rounded-md border border-border bg-transparent px-2 text-sm"
          value={supplierId} onChange={(e) => setSupplierId(e.target.value)}>
          <option value="">{t('accounting.supplier')}</option>
          {(suppliers.data ?? []).filter((s) => s.is_active).map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
        </select>
        <Input aria-label={t('accounting.docNumber')} placeholder={t('accounting.docNumber')} className="w-40"
          value={docNumber} onChange={(e) => setDocNumber(e.target.value)} />
        <Input aria-label={t('accounting.docDate')} type="date" className="w-44" value={docDate}
          onChange={(e) => setDocDate(e.target.value)} />
      </div>
      {lines.map((line, index) => (
        <div key={index} className="flex gap-2">
          <select aria-label={t('accounting.material')} className="flex-1 rounded-md border border-border bg-transparent px-2 text-sm"
            value={line.material_id} onChange={(e) => setLine(index, { material_id: e.target.value })}>
            <option value="">{t('accounting.material')}</option>
            {(materials.data ?? []).filter((m) => m.is_active).map((m) => (
              <option key={m.id} value={m.id}>{materialLabel(m)} ({m.purchase_unit})</option>
            ))}
          </select>
          <Input aria-label={t('accounting.qty')} placeholder={t('accounting.qty')} inputMode="decimal" className="w-28"
            value={line.qty} onChange={(e) => setLine(index, { qty: e.target.value })} />
          <Input aria-label={t('accounting.amount')} placeholder={t('accounting.amount')} inputMode="decimal" className="w-36"
            value={line.amount} onChange={(e) => setLine(index, { amount: e.target.value })} />
          {lines.length > 1 && (
            <Button size="sm" variant="outline" aria-label={t('accounting.removeLine')}
              onClick={() => setLines((all) => all.filter((_, i) => i !== index))}>✕</Button>
          )}
        </div>
      ))}
      <div className="flex flex-wrap items-center gap-3">
        <Button size="sm" variant="outline" onClick={() => setLines((all) => [...all, emptyLine()])}>
          {t('accounting.addLine')}
        </Button>
        <label className="text-sm text-text-secondary cursor-pointer">
          <input type="file" accept="image/jpeg,image/png" multiple className="hidden" data-testid="receipt-attachment"
            onChange={(e) => {
              const files = Array.from(e.target.files ?? [])
              e.target.value = ''
              if (files.length) void upload(files)
            }} />
          {uploading ? t('accounting.uploading') : t('accounting.attach', { count: mediaIds.length })}
        </label>
      </div>
      <Button className="self-start" disabled={!ready || post.isPending} onClick={submit}>{t('accounting.postReceipt')}</Button>
    </div>
  )
}
