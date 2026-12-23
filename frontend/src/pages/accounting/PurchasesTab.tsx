import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import EmptyState from '../../components/shared/EmptyState'
import {
  ACCOUNTING_BASE, accountingHttp, inTwa, accountingError, fmtNumber, isDecimal, normalizeDecimal, notLoaded, useAccountingWrite, useMaterials,
  materialLabel, usePurchaseNeeds, usePurchases, useSuppliers, type Purchase, type PurchaseLineBody,
} from '../../features/accounting/api'
import { LoadState } from './Loaded'

/** Количество в единицах закупки: учётные / коэффициент, вверх до 0.001; штучные — целыми
 * единицами закупки (иначе `qty × factor` не целое и сервис откажет). */
const toPurchaseQty = (qty: string | number, factor: string | number, isInteger: boolean) => {
  const raw = Number(qty) / Number(factor || 1)
  const step = isInteger ? 1 : 1000
  return String(Math.ceil(Number((raw * step).toFixed(6))) / step)
}

interface Props { canManage: boolean; canApprove: boolean }

/** Закупки (3.2): сводная потребность → черновик → утверждение (Р31) → приход по закупке. */
export default function PurchasesTab({ canManage, canApprove }: Props) {
  const { t } = useTranslation()
  const purchases = usePurchases()
  const create = useAccountingWrite<{ lines: PurchaseLineBody[] }>('post', () => '/purchases', 'accounting.saved')
  if (notLoaded(purchases)) return <LoadState queries={[purchases]} />
  return (
    <div className="flex flex-col gap-5 max-w-4xl">
      {canManage && <NeedsBlock onCreate={(lines) => create.mutate({ lines })} busy={create.isPending} />}
      <h2 className="font-semibold text-text-primary">{t('accounting.purchases.list')}</h2>
      {(purchases.data ?? []).length === 0
        ? <EmptyState icon="🛒" title={t('accounting.purchases.empty')} />
        : (purchases.data ?? []).map((p) => (
          // ключ по состоянию: после возврата/чужой правки черновик берёт свежие строки
          <PurchaseCard key={`${p.id}:${p.status}:${p.total_amount}:${p.lines.length}`} purchase={p} canManage={canManage} canApprove={canApprove} />
        ))}
    </div>
  )
}

function NeedsBlock({ onCreate, busy }: { onCreate: (lines: PurchaseLineBody[]) => void; busy: boolean }) {
  const { t } = useTranslation()
  const needs = usePurchaseNeeds()
  const materials = useMaterials()
  const [picked, setPicked] = useState<Set<string>>(new Set())
  if (notLoaded(needs, materials)) return <LoadState queries={[needs, materials]} />
  const material = (id: number | null) => materials.data?.find((m) => m.id === id)
  const toggle = (key: string) => setPicked((prev) => {
    const next = new Set(prev)
    if (next.has(key)) next.delete(key)
    else next.add(key)
    return next
  })
  const deficit = needs.data?.deficit ?? []
  const requests = needs.data?.requests ?? []
  const build = (): PurchaseLineBody[] => [
    ...deficit.filter((d) => picked.has(`d${d.material_id}`)).map((d) => ({
      material_id: d.material_id, qty: toPurchaseQty(d.deficit, d.purchase_factor, !!material(d.material_id)?.is_integer),
      source_kind: 'deficit' as const,
    })),
    ...requests.filter((r) => r.material_id !== null && picked.has(r.line_id)).map((r) => ({
      material_id: r.material_id as number,
      qty: toPurchaseQty(r.qty, material(r.material_id)?.purchase_factor ?? '1', !!material(r.material_id)?.is_integer),
      source_kind: 'request' as const, source_ref: r.request_number,
    })),
  ]
  const check = (key: string, disabled = false) => (
    <input type="checkbox" aria-label={key} disabled={disabled} checked={picked.has(key)} onChange={() => toggle(key)} />
  )
  return (
    <section className="flex flex-col gap-2" data-testid="purchase-needs">
      <h2 className="font-semibold text-text-primary">{t('accounting.purchases.needs')}</h2>
      {deficit.length === 0 && requests.length === 0 && (
        <p className="text-sm text-text-secondary">{t('accounting.purchases.noNeeds')}</p>
      )}
      {deficit.map((d) => (
        <label key={`d${d.material_id}`} className="flex gap-2 text-sm text-text-primary">
          {check(`d${d.material_id}`)}
          {d.name} — {t('accounting.purchases.deficitLine', {
            qty: fmtNumber(d.deficit), unit: d.unit, stock: fmtNumber(d.stock), min: fmtNumber(d.min_stock) })}
        </label>
      ))}
      {requests.map((r) => (
        <label key={r.line_id} className="flex gap-2 text-sm text-text-primary">
          {check(r.line_id, r.material_id === null)}
          {r.request_number}: {r.material_name} — {fmtNumber(r.qty)} {r.unit ?? ''}
          {r.material_id === null && <span className="text-text-muted">· {t('accounting.purchases.notInCatalog')}</span>}
          {r.ordered && <span className="text-text-muted">· {t('accounting.purchases.ordered')}</span>}
        </label>
      ))}
      <div className="flex gap-2">
        <Button size="sm" disabled={busy || build().length === 0}
          onClick={() => { onCreate(build()); setPicked(new Set()) }}>
          {t('accounting.purchases.create')}
        </Button>
        <Button size="sm" variant="outline" disabled={busy}
          onClick={() => {
            const first = materials.data?.find((m) => m.is_active)
            if (first) onCreate([{ material_id: first.id, qty: '1', source_kind: 'stock_up' }])
          }}>
          {t('accounting.purchases.stockUp')}
        </Button>
      </div>
    </section>
  )
}

interface DraftLine { material_id: string; qty: string; price: string; source_kind: PurchaseLineBody['source_kind']; source_ref: string | null }

function PurchaseCard({ purchase, canManage, canApprove }: { purchase: Purchase; canManage: boolean; canApprove: boolean }) {
  const { t } = useTranslation()
  const materials = useMaterials()
  const suppliers = useSuppliers()
  const draft = purchase.status === 'draft' && canManage
  const [supplierId, setSupplierId] = useState(purchase.supplier_id ? String(purchase.supplier_id) : '')
  const [lines, setLines] = useState<DraftLine[]>(purchase.lines.map((l) => ({
    material_id: String(l.material_id), qty: String(Number(l.qty)), price: l.price === null ? '' : String(Number(l.price)),
    source_kind: l.source_kind as DraftLine['source_kind'], source_ref: l.source_ref,
  })))
  const [returning, setReturning] = useState<string | null>(null)
  const save = useAccountingWrite<object>('put', () => `/purchases/${purchase.id}`, 'accounting.saved')
  const act = useAccountingWrite<{ action: string; reason?: string }>(
    'post', (b) => `/purchases/${purchase.id}/${b.action}`, 'accounting.saved')
  const setLine = (index: number, patch: Partial<DraftLine>) =>
    setLines((all) => all.map((line, i) => (i === index ? { ...line, ...patch } : line)))
  const valid = lines.length > 0 && lines.every((l) => l.material_id && isDecimal(l.qty, 3) && Number(normalizeDecimal(l.qty)) > 0
    && (!l.price || isDecimal(l.price, 2)))
  const body = () => ({
    supplier_id: supplierId ? Number(supplierId) : null,
    lines: lines.map((l) => ({
      material_id: Number(l.material_id), qty: normalizeDecimal(l.qty), price: l.price ? normalizeDecimal(l.price) : null,
      source_kind: l.source_kind, source_ref: l.source_ref,
    })),
  })
  // На утверждение уходит то, что на экране: сначала сохранить (A15-13). Не сохранилось — не отправлять.
  const submit = async () => {
    try {
      await save.mutateAsync(body())
    } catch {
      return  // отказ уже показан
    }
    act.mutate({ action: 'submit' })
  }
  const exportCsv = async () => {
    try {
      const { data } = await accountingHttp().get<Blob>(`${ACCOUNTING_BASE}/purchases/${purchase.id}/export.csv`,
        { responseType: 'blob' })
      const url = URL.createObjectURL(data)
      const a = document.createElement('a')
      a.href = url
      a.download = `purchase-${purchase.id}.csv`
      a.click()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (err) {
      toast.error(accountingError(err, t('accounting.errors.generic'), t))
    }
  }

  if (draft && notLoaded(materials, suppliers)) return <LoadState queries={[materials, suppliers]} />
  return (
    <article className="flex flex-col gap-2 rounded-md border border-border-default p-3" data-testid={`purchase-${purchase.id}`}>
      <div className="flex flex-wrap items-center gap-2 text-sm text-text-primary">
        <span className="font-semibold">№{purchase.id}</span>
        <span>{t(`accounting.purchases.status.${purchase.status}`)}</span>
        <span className="text-text-muted">· {purchase.supplier_name ?? '—'} · {fmtNumber(purchase.total_amount)}</span>
        <span className="text-text-muted">· {purchase.actor_name}</span>
      </div>
      {draft ? (
        <>
          <select aria-label={t('accounting.supplier')} className="self-start rounded-md border border-border bg-transparent px-2 text-sm"
            value={supplierId} onChange={(e) => setSupplierId(e.target.value)}>
            <option value="">{t('accounting.supplier')}</option>
            {(suppliers.data ?? []).filter((s) => s.is_active).map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </select>
          {lines.map((line, index) => (
            <div key={index} className="flex gap-2">
              <select aria-label={t('accounting.material')} className="flex-1 rounded-md border border-border bg-transparent px-2 text-sm"
                value={line.material_id} onChange={(e) => setLine(index, { material_id: e.target.value })}>
                {(materials.data ?? []).filter((m) => m.is_active || String(m.id) === line.material_id).map((m) => (
                  <option key={m.id} value={m.id}>{materialLabel(m)} ({m.purchase_unit})</option>
                ))}
              </select>
              <Input aria-label={t('accounting.qty')} inputMode="decimal" className="w-24" value={line.qty}
                onChange={(e) => setLine(index, { qty: e.target.value })} />
              <Input aria-label={t('accounting.purchases.price')} placeholder={t('accounting.purchases.price')}
                inputMode="decimal" className="w-32" value={line.price} onChange={(e) => setLine(index, { price: e.target.value })} />
              <span className="self-center text-xs text-text-muted">{line.source_ref ?? t(`accounting.purchases.source.${line.source_kind}`)}</span>
              {lines.length > 1 && (
                <Button size="sm" variant="outline" aria-label={t('accounting.removeLine')}
                  onClick={() => setLines((all) => all.filter((_, i) => i !== index))}>✕</Button>
              )}
            </div>
          ))}
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" onClick={() => setLines((all) => [...all, {
              material_id: all[0]?.material_id ?? '', qty: '1', price: '', source_kind: 'stock_up', source_ref: null }])}>
              {t('accounting.addLine')}
            </Button>
            <Button size="sm" variant="outline" disabled={!valid || save.isPending} onClick={() => save.mutate(body())}>
              {t('accounting.purchases.save')}
            </Button>
            <Button size="sm" disabled={!valid || save.isPending || act.isPending} onClick={submit}>
              {t('accounting.purchases.submit')}
            </Button>
          </div>
        </>
      ) : (
        <ul className="flex flex-col gap-0.5">
          {purchase.lines.map((l) => (
            <li key={l.id} className="text-[13px] text-text-primary">
              {l.material_name} — {fmtNumber(l.qty)} {l.purchase_unit}
              {l.price !== null && <> × {fmtNumber(l.price)}</>}
              <span className="text-text-muted"> · {t('accounting.purchases.received', { qty: fmtNumber(l.qty_received) })}
                {' · '}{l.source_ref ?? t(`accounting.purchases.source.${l.source_kind}`)}</span>
            </li>
          ))}
        </ul>
      )}
      <div className="flex flex-wrap gap-2">
        {canApprove && purchase.status === 'pending_approval' && (returning === null ? (
          <>
            <Button size="sm" disabled={act.isPending} onClick={() => act.mutate({ action: 'approve' })}>
              {t('accounting.purchases.approve')}
            </Button>
            <Button size="sm" variant="outline" onClick={() => setReturning('')}>{t('accounting.purchases.return')}</Button>
          </>
        ) : (
          <>
            <Input aria-label={t('accounting.purchases.returnReason')} placeholder={t('accounting.purchases.returnReason')} className="w-64"
              value={returning} onChange={(e) => setReturning(e.target.value)} />
            <Button size="sm" disabled={returning.trim().length < 3 || act.isPending}
              onClick={() => act.mutate({ action: 'return', reason: returning.trim() }, { onSuccess: () => setReturning(null) })}>
              {t('accounting.confirm')}
            </Button>
          </>
        ))}
        {canManage && (purchase.status === 'draft' || purchase.status === 'approved') && (
          <Button size="sm" variant="outline" disabled={act.isPending} onClick={() => act.mutate({ action: 'close' })}>
            {t('accounting.purchases.close')}
          </Button>
        )}
        {/* в Telegram WebView скачивание blob не работает — файл поставщику только из дашборда */}
        {canManage && purchase.status !== 'draft' && !inTwa() && (
          <Button size="sm" variant="outline" onClick={() => void exportCsv()}>{t('accounting.purchases.export')}</Button>
        )}
      </div>
    </article>
  )
}
