import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import LoadingSpinner from '../../components/shared/LoadingSpinner'
import { useMaterials } from '../../features/accounting/api'
import { MAX_COPIES, serializeItems } from '../../features/accounting/labels'

const cell = 'px-3 py-2 text-sm text-text-primary'

/** Наклейки с артикулом: выбрать позиции и количество — страница печати (там же выбор
 *  принтера) откроется новой вкладкой. */
export default function LabelsTab() {
  const { t } = useTranslation()
  const materials = useMaterials()
  const [counts, setCounts] = useState<Record<number, number>>({})
  const [search, setSearch] = useState('')
  if (materials.isLoading) return <LoadingSpinner />
  const query = search.trim().toLowerCase()
  const rows = (materials.data ?? []).filter((m) => m.is_active)
    .filter((m) => !query || m.name.toLowerCase().includes(query) || (m.sku ?? '').toLowerCase().includes(query))
  const total = Object.values(counts).reduce((sum, n) => sum + n, 0)
  const items = serializeItems(counts)
  const base = import.meta.env.BASE_URL.replace(/\/$/, '')
  const href = `${base}/dashboard/accounting/labels?${new URLSearchParams({ items })}`
  const setCount = (id: number, value: number) =>
    setCounts((prev) => ({ ...prev, [id]: Math.max(0, Math.min(MAX_COPIES, Number.isFinite(value) ? Math.trunc(value) : 0)) }))

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-end gap-3">
        <Input aria-label={t('accounting.labels.search')} placeholder={t('accounting.labels.search')} className="w-56"
          value={search} onChange={(e) => setSearch(e.target.value)} />
        <Button size="sm" variant="outline" onClick={() => setCounts(Object.fromEntries(rows.map((m) => [m.id, 1])))}>
          {t('accounting.labels.onePerItem')}
        </Button>
        <Button size="sm" variant="ghost" onClick={() => setCounts({})}>{t('accounting.labels.clear')}</Button>
        {total > 0
          ? <a className="text-sm font-medium text-accent underline" href={href} target="_blank" rel="noopener">
              {t('accounting.labels.open', { count: total })}
            </a>
          : <span className="text-sm text-text-secondary">{t('accounting.labels.pick')}</span>}
      </div>
      <div className="overflow-x-auto">
        <table aria-label={t('accounting.labels.title')} className="w-full border border-border rounded-lg">
          <thead><tr className="bg-surface-secondary text-left">
            <th className={cell}>{t('accounting.sku')}</th>
            <th className={cell}>{t('accounting.material')}</th>
            <th className={cell}>{t('accounting.labels.copies')}</th>
          </tr></thead>
          <tbody>
            {rows.length === 0 && (
              <tr className="border-t border-border">
                <td className={`${cell} text-text-secondary`} colSpan={3}>{t('accounting.catalogTable.empty')}</td>
              </tr>
            )}
            {rows.map((m) => (
              <tr key={m.id} className="border-t border-border">
                <td className={`${cell} whitespace-nowrap`}>{m.sku ?? '—'}</td>
                <td className={cell}>{m.name}</td>
                <td className={cell}>
                  <Input type="number" min={0} max={MAX_COPIES} className="w-20" aria-label={t('accounting.labels.copiesFor', { name: m.name })}
                    value={counts[m.id] ?? 0} onChange={(e) => setCount(m.id, Number(e.target.value))} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
