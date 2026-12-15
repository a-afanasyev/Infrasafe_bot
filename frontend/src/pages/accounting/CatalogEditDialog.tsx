import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import {
  isDecimal, manualSku, normalizeDecimal, unitOptions, useCatalogUpdate, type Category, type Material, type Supplier, type Unit,
} from '../../features/accounting/api'
import { MaterialPhotoEditor, MaterialPhotoImage } from './MaterialPhoto'

export type CatalogEditTarget =
  | { kind: 'materials'; row: Material }
  | { kind: 'categories'; row: Category }
  | { kind: 'suppliers'; row: Supplier }
  | { kind: 'units'; row: Unit }
  /** Только просмотр фото — для ролей без права на справочник (кладовщик). */
  | { kind: 'photo'; row: Material }

const field = 'flex flex-col gap-1 text-sm text-text-secondary'
const select = 'rounded-md border border-border bg-transparent px-2 py-2 text-sm text-text-primary'
/** Как в схемах API: префикс — латиница/цифры до 6; ручной артикул — латиница, цифры, `- . / _`. */
const PREFIX = /^[A-Z0-9]{0,6}$/
const SKU = /^[A-Za-z0-9._/-]{0,100}$/
const INN = /^\d{9,14}$/
const ACCOUNT = /^\d{4}$/

interface Props {
  target: CatalogEditTarget | null
  categories: Category[]
  units: Unit[]
  /** Право `accounting.materials.photo`: в диалоге фото — загрузка/замена, без него — только просмотр. */
  canPhoto?: boolean
  onClose: () => void
}

/** Правка записи справочника (право `accounting.catalog.manage`). Отказы сервиса — тостом
 *  (например, единицу позиции с движениями менять нельзя). */
export default function CatalogEditDialog({ target, categories, units, canPhoto = false, onClose }: Props) {
  const { t } = useTranslation()
  return (
    <Dialog open={target !== null} onOpenChange={(open) => { if (!open) onClose() }}>
      <DialogContent className="max-w-md max-h-[85vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{target ? t(`accounting.edit.title.${target.kind}`) : ''}</DialogTitle>
          <DialogDescription>{target ? t(`accounting.edit.hint.${target.kind}`) : ''}</DialogDescription>
        </DialogHeader>
        {/* key — форма заново заполняется при смене записи */}
        {target?.kind === 'materials' && (
          <MaterialForm key={target.row.id} row={target.row} categories={categories} units={units} onDone={onClose} />
        )}
        {target?.kind === 'units' && <UnitForm key={target.row.id} row={target.row} onDone={onClose} />}
        {target?.kind === 'photo' && (canPhoto
          ? <MaterialPhotoEditor key={target.row.id} row={target.row} />
          : <MaterialPhotoImage row={target.row} />)}
        {target?.kind === 'categories' && <CategoryForm key={target.row.id} row={target.row} onDone={onClose} />}
        {target?.kind === 'suppliers' && <SupplierForm key={target.row.id} row={target.row} onDone={onClose} />}
      </DialogContent>
    </Dialog>
  )
}

function Actions({ disabled, onCancel }: { disabled: boolean; onCancel: () => void }) {
  const { t } = useTranslation()
  return (
    <div className="flex justify-end gap-2 pt-2">
      <Button type="button" variant="ghost" onClick={onCancel}>{t('common.cancel')}</Button>
      <Button type="submit" disabled={disabled}>{t('accounting.edit.save')}</Button>
    </div>
  )
}

function MaterialForm({ row, categories, units, onDone }: {
  row: Material; categories: Category[]; units: Unit[]; onDone: () => void
}) {
  const { t } = useTranslation()
  const update = useCatalogUpdate()
  const [form, setForm] = useState({
    sku: row.sku ?? '', name: row.name, name_uz: row.name_uz ?? '', unit: row.unit, purchase_unit: row.purchase_unit,
    purchase_factor: String(Number(row.purchase_factor)), category_id: String(row.category_id),
    is_integer: row.is_integer, min_stock: row.min_stock ?? '', is_active: row.is_active,
  })
  const minStock = form.min_stock.trim()
  const factor = form.purchase_factor.trim()
  const valid = form.name.trim() && form.unit && form.purchase_unit && form.category_id && SKU.test(form.sku.trim())
    && isDecimal(factor, 3) && Number(normalizeDecimal(factor)) > 0
    && (!minStock || isDecimal(minStock, 3))  // целое ли у штучного — проверит сервис
  const options = unitOptions(units, row.unit, row.purchase_unit)
  const unitSelect = (key: 'unit' | 'purchase_unit') => (
    <select className={select} value={form[key]} onChange={(e) => setForm({ ...form, [key]: e.target.value })}>
      {options.map((u) => <option key={u} value={u}>{u}</option>)}
    </select>
  )
  return (
    <form className="flex flex-col gap-3" onSubmit={(e) => {
      e.preventDefault()
      update.mutate({ kind: 'materials', id: row.id, body: {
        name: form.name.trim(), name_uz: form.name_uz.trim() || null, category_id: Number(form.category_id),
        unit: form.unit, purchase_unit: form.purchase_unit, purchase_factor: normalizeDecimal(factor),
        // пусто — артикул не меняется (сервис не стирает выданный)
        sku: form.sku.trim() || null, is_integer: form.is_integer,
        min_stock: minStock ? normalizeDecimal(minStock) : null, is_active: form.is_active,
      } }, { onSuccess: onDone })
    }}>
      <MaterialPhotoEditor row={row} />
      <label className={field}>{t('accounting.sku')}
        <Input maxLength={100} value={form.sku} onChange={(e) => setForm({ ...form, sku: manualSku(e.target.value) })} />
      </label>
      <label className={field}>{t('accounting.material')}
        <Input maxLength={300} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
      </label>
      <label className={field}>{t('accounting.edit.nameUz')}
        <Input maxLength={300} value={form.name_uz} onChange={(e) => setForm({ ...form, name_uz: e.target.value })} />
      </label>
      <div className="grid grid-cols-2 gap-3">
        <label className={field}>{t('accounting.unit')}{unitSelect('unit')}</label>
        <label className={field}>{t('accounting.catalogTable.minStock')}
          <Input inputMode="decimal" value={form.min_stock} onChange={(e) => setForm({ ...form, min_stock: e.target.value })} />
        </label>
        <label className={field}>{t('accounting.edit.purchaseUnit')}{unitSelect('purchase_unit')}</label>
        <label className={field}>{t('accounting.edit.purchaseFactor', { unit: form.unit })}
          <Input inputMode="decimal" value={form.purchase_factor}
            onChange={(e) => setForm({ ...form, purchase_factor: e.target.value })} />
        </label>
      </div>
      <label className={field}>{t('accounting.category')}
        <select className={select} value={form.category_id} onChange={(e) => setForm({ ...form, category_id: e.target.value })}>
          {categories.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </select>
      </label>
      <label className="flex items-center gap-2 text-sm text-text-primary">
        <input type="checkbox" checked={form.is_integer} onChange={(e) => setForm({ ...form, is_integer: e.target.checked })} />
        {t('accounting.isInteger')}
      </label>
      <label className="flex items-center gap-2 text-sm text-text-primary">
        <input type="checkbox" checked={form.is_active} onChange={(e) => setForm({ ...form, is_active: e.target.checked })} />
        {t('accounting.edit.active')}
      </label>
      <Actions disabled={!valid || update.isPending} onCancel={onDone} />
    </form>
  )
}

function UnitForm({ row, onDone }: { row: Unit; onDone: () => void }) {
  const { t } = useTranslation()
  const update = useCatalogUpdate()
  const [form, setForm] = useState({ name: row.name, name_uz: row.name_uz ?? '', is_active: row.is_active })
  return (
    <form className="flex flex-col gap-3" onSubmit={(e) => {
      e.preventDefault()
      update.mutate({ kind: 'units', id: row.id, body: {
        name: form.name.trim(), name_uz: form.name_uz.trim() || null, is_active: form.is_active,
      } }, { onSuccess: onDone })
    }}>
      <div className="grid grid-cols-2 gap-3">
        <label className={field}>{t('accounting.unit')}
          <Input maxLength={30} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
        </label>
        <label className={field}>{t('accounting.edit.nameUz')}
          <Input maxLength={30} value={form.name_uz} onChange={(e) => setForm({ ...form, name_uz: e.target.value })} />
        </label>
      </div>
      <label className="flex items-center gap-2 text-sm text-text-primary">
        <input type="checkbox" checked={form.is_active} onChange={(e) => setForm({ ...form, is_active: e.target.checked })} />
        {t('accounting.edit.active')}
      </label>
      <Actions disabled={!form.name.trim() || update.isPending} onCancel={onDone} />
    </form>
  )
}

function CategoryForm({ row, onDone }: { row: Category; onDone: () => void }) {
  const { t } = useTranslation()
  const update = useCatalogUpdate()
  const [form, setForm] = useState({ name: row.name, prefix: row.prefix ?? '', account_code: row.account_code })
  const valid = form.name.trim() && PREFIX.test(form.prefix) && ACCOUNT.test(form.account_code)
  return (
    <form className="flex flex-col gap-3" onSubmit={(e) => {
      e.preventDefault()
      update.mutate({ kind: 'categories', id: row.id, body: {
        name: form.name.trim(), prefix: form.prefix, account_code: form.account_code,
      } }, { onSuccess: onDone })
    }}>
      <label className={field}>{t('accounting.category')}
        <Input maxLength={200} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
      </label>
      <div className="grid grid-cols-2 gap-3">
        <label className={field}>{t('accounting.skuPrefix')}
          <Input maxLength={6} placeholder={`K${row.id}`} value={form.prefix}
            onChange={(e) => setForm({ ...form, prefix: e.target.value.toUpperCase().replace(/[^A-Z0-9]/g, '') })} />
        </label>
        <label className={field}>{t('accounting.catalogTable.account')}
          <Input inputMode="numeric" maxLength={4} value={form.account_code}
            onChange={(e) => setForm({ ...form, account_code: e.target.value.replace(/\D/g, '') })} />
        </label>
      </div>
      <Actions disabled={!valid || update.isPending} onCancel={onDone} />
    </form>
  )
}

function SupplierForm({ row, onDone }: { row: Supplier; onDone: () => void }) {
  const { t } = useTranslation()
  const update = useCatalogUpdate()
  const [form, setForm] = useState({ name: row.name, inn: row.inn ?? '', contacts: row.contacts ?? '', is_active: row.is_active })
  const inn = form.inn.trim()
  const valid = form.name.trim() && (!inn || INN.test(inn))
  return (
    <form className="flex flex-col gap-3" onSubmit={(e) => {
      e.preventDefault()
      update.mutate({ kind: 'suppliers', id: row.id, body: {
        name: form.name.trim(), inn: inn || null, contacts: form.contacts.trim() || null, is_active: form.is_active,
      } }, { onSuccess: onDone })
    }}>
      <label className={field}>{t('accounting.supplier')}
        <Input maxLength={200} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
      </label>
      <label className={field}>{t('accounting.catalogTable.inn')}
        <Input inputMode="numeric" maxLength={14} value={form.inn}
          onChange={(e) => setForm({ ...form, inn: e.target.value.replace(/\D/g, '') })} />
      </label>
      <label className={field}>{t('accounting.edit.contacts')}
        <Input maxLength={2000} value={form.contacts} onChange={(e) => setForm({ ...form, contacts: e.target.value })} />
      </label>
      <label className="flex items-center gap-2 text-sm text-text-primary">
        <input type="checkbox" checked={form.is_active} onChange={(e) => setForm({ ...form, is_active: e.target.checked })} />
        {t('accounting.edit.active')}
      </label>
      <Actions disabled={!valid || update.isPending} onCancel={onDone} />
    </form>
  )
}
