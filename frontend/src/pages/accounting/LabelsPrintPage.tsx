import { useState, type CSSProperties } from 'react'
import { useTranslation } from 'react-i18next'
import { useSearchParams } from 'react-router'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import LoadingSpinner from '../../components/shared/LoadingSpinner'
import QrCode from '../../components/home/QrCode'
import { useMaterials, type Material } from '../../features/accounting/api'
import {
  A4_LAYOUTS, MAX_TOTAL, THERMAL_LIMITS, THERMAL_PRESETS, labelFormat, loadPrinter, parseItems, savePrinter,
  type A4LayoutKey, type LabelFormat, type PrinterSettings,
} from '../../features/accounting/labels'

const BLACK = '#000' // термопринтер печатает только чистый чёрный — без растра
const PAD = 2 // мм
const field = 'rounded-md border border-border bg-transparent px-2 py-2 text-sm'

/** Одна наклейка: QR артикула, артикул крупно, название и единица. Узкая и высокая —
 *  QR сверху, текст под ним; иначе QR слева. Размеры — в мм. */
function Label({ material, format }: { material: Material; format: LabelFormat }) {
  const { width, height } = format
  const tall = width < height
  const qr = tall ? Math.min(width, height * 0.55) - PAD * 2 : Math.min(height, width * 0.45) - PAD * 2
  const base = tall ? width : Math.min(height, width * 0.7)  // от него — кегли
  const sku = material.sku ?? `#${material.id}`
  const box: CSSProperties = { width: `${width}mm`, height: `${height}mm`, padding: `${PAD}mm`, gap: `${PAD}mm`,
    breakInside: 'avoid', flexDirection: tall ? 'column' : 'row', alignItems: tall ? 'center' : 'stretch' }
  return (
    <div data-testid="label" className="flex overflow-hidden bg-white text-black outline-dashed outline-1 outline-gray-300 print:outline-none"
      style={box}>
      <div style={{ width: `${qr}mm`, height: `${qr}mm`, flex: 'none' }}>
        <QrCode value={sku} label={sku} fill={BLACK} />
      </div>
      <div className={`flex min-w-0 flex-col justify-center ${tall ? 'items-center text-center' : ''}`}>
        <div className="font-bold leading-tight" style={{ fontSize: `${Math.min(6, base * 0.14)}mm` }}>{sku}</div>
        <div className="leading-tight" style={{ fontSize: `${Math.min(4.5, base * 0.09)}mm`, display: '-webkit-box',
          WebkitLineClamp: 3, WebkitBoxOrient: 'vertical', overflow: 'hidden' }}>{material.name}</div>
        <div className="leading-tight" style={{ fontSize: `${Math.min(4, base * 0.08)}mm` }}>{material.unit}</div>
      </div>
    </div>
  )
}

/** Выбор принтера: термопринтер с размером наклейки или лист A4. Не печатается. */
function PrinterPicker({ value, onChange }: { value: PrinterSettings; onChange: (next: PrinterSettings) => void }) {
  const { t } = useTranslation()
  const thermal = value.kind === 'thermal' ? value : null
  return (
    <div className="flex flex-wrap items-end gap-3">
      <label className="flex flex-col gap-1 text-sm">{t('accounting.labels.printer')}
        <select className={field} value={value.kind} onChange={(e) => onChange(e.target.value === 'a4'
          ? { kind: 'a4', layout: 'a4-3x8' } : { kind: 'thermal', width: 58, height: 40 })}>
          <option value="thermal">{t('accounting.labels.thermal')}</option>
          <option value="a4">{t('accounting.labels.a4')}</option>
        </select>
      </label>
      {thermal && (
        <>
          <label className="flex flex-col gap-1 text-sm">{t('accounting.labels.width')}
            <Input type="number" className="w-24" min={THERMAL_LIMITS.min} max={THERMAL_LIMITS.max} step={0.5}
              value={thermal.width} onChange={(e) => onChange({ ...thermal, width: Number(e.target.value) })} />
          </label>
          <label className="flex flex-col gap-1 text-sm">{t('accounting.labels.height')}
            <Input type="number" className="w-24" min={THERMAL_LIMITS.min} max={THERMAL_LIMITS.max} step={0.5}
              value={thermal.height} onChange={(e) => onChange({ ...thermal, height: Number(e.target.value) })} />
          </label>
          <div className="flex flex-wrap gap-1" role="group" aria-label={t('accounting.labels.presets')}>
            {THERMAL_PRESETS.map(([w, h]) => (
              <Button key={`${w}x${h}`} size="sm" variant={thermal.width === w && thermal.height === h ? 'default' : 'outline'}
                onClick={() => onChange({ kind: 'thermal', width: w, height: h })}>{w}×{h}</Button>
            ))}
          </div>
        </>
      )}
      {value.kind === 'a4' && (
        <label className="flex flex-col gap-1 text-sm">{t('accounting.labels.layout')}
          <select className={field} value={value.layout}
            onChange={(e) => onChange({ kind: 'a4', layout: e.target.value as A4LayoutKey })}>
            {(Object.keys(A4_LAYOUTS) as A4LayoutKey[]).map((key) => (
              <option key={key} value={key}>{t(`accounting.labels.layouts.${key}`)}</option>
            ))}
          </select>
        </label>
      )}
    </div>
  )
}

/** Печать наклеек: `?items=id:кол-во,…`; принтер выбирается здесь и запоминается в браузере. */
export default function LabelsPrintPage() {
  const { t } = useTranslation()
  const [params] = useSearchParams()
  const [printer, setPrinter] = useState<PrinterSettings>(loadPrinter)
  const materials = useMaterials()
  const change = (next: PrinterSettings) => { setPrinter(next); savePrinter(next) }
  if (materials.isLoading) return <LoadingSpinner />
  const format = labelFormat(printer)
  const byId = new Map((materials.data ?? []).map((m) => [m.id, m]))
  const requested = parseItems(params.get('items')).flatMap(([id, n]) => {
    const material = byId.get(id)
    return material ? Array.from({ length: n }, () => material) : []
  })
  const labels = requested.slice(0, MAX_TOTAL)
  const perSheet = format.grid ? format.grid.cols * format.grid.rows : 1
  const sheets = Array.from({ length: Math.ceil(labels.length / perSheet) }, (_, i) => labels.slice(i * perSheet, (i + 1) * perSheet))
  const page = format.grid ? 'A4' : `${format.width}mm ${format.height}mm`
  const size = `${format.width}×${format.height}`

  return (
    // Панель — в цветах темы (в тёмной белый фон гасил кнопки); бумага — сами наклейки — всегда белая.
    <div className="min-h-screen bg-surface text-text-primary print:bg-white">
      <style>{`@page { size: ${page}; margin: 0 }`}</style>
      <div className="flex flex-col gap-3 border-b border-border p-4 print:hidden">
        <h1 className="text-lg font-semibold">{t('accounting.labels.printTitle', { count: labels.length })}</h1>
        <PrinterPicker value={printer} onChange={change} />
        <p className="text-sm text-text-secondary">
          {t(`accounting.labels.hint.${format.grid ? 'a4' : 'thermal'}`, { size })}
          {format.grid && ` ${t('accounting.labels.sheets', { count: sheets.length })}`}
        </p>
        {requested.length > MAX_TOTAL && (
          <p role="alert" className="text-sm font-medium text-red-700">
            {t('accounting.labels.tooMany', { max: MAX_TOTAL, count: requested.length })}
          </p>
        )}
        <div><Button onClick={() => window.print()} disabled={!labels.length}>{t('accounting.labels.print')}</Button></div>
      </div>
      {!labels.length && <p className="p-4 text-sm">{t('accounting.labels.nothing')}</p>}
      <div className="flex flex-col items-center gap-4 py-4 print:block print:gap-0 print:p-0">
        {sheets.map((sheet, i) => (
          <div key={i} data-testid="label-sheet" className={format.grid ? 'bg-white shadow print:shadow-none' : ''} style={{
            breakAfter: i < sheets.length - 1 ? 'page' : 'auto',
            // Неполный лист заполняется с первой ячейки сверху (ячейки листа самоклеек вырублены
            // на месте); по вертикали центрируется вся сетка — остаток высоты поровну сверху и снизу.
            ...(format.grid ? {
              width: '210mm', height: '297mm', display: 'grid', alignContent: 'start',
              paddingTop: `${Math.max(0, (297 - format.grid.rows * format.height) / 2)}mm`,
              gridTemplateColumns: `repeat(${format.grid.cols}, ${format.width}mm)`,
              gridAutoRows: `${format.height}mm`,
            } : { width: `${format.width}mm` }),
          }}>
            {sheet.map((material, j) => <Label key={j} material={material} format={format} />)}
          </div>
        ))}
      </div>
    </div>
  )
}
