/**
 * Наклейки с артикулом (решение владельца 2026-12-12). Принтер выбирается на странице
 * печати: термопринтер — свой размер наклейки (ширина × длина, мм), наклейка = страница;
 * A4 — сетка стандартного листа самоклеек без полей. Печать — из браузера.
 * Страница: `/dashboard/accounting/labels?items=id:кол-во,…`.
 */
export type A4LayoutKey = 'a4-3x8' | 'a4-4x10'

export type PrinterSettings =
  | { kind: 'thermal'; width: number; height: number }
  | { kind: 'a4'; layout: A4LayoutKey }

export interface LabelFormat {
  /** Размер наклейки, мм. */
  width: number
  height: number
  /** A4: колонок × строк на листе; термо — null (страница = наклейка). */
  grid: { cols: number; rows: number } | null
}

export const A4_LAYOUTS: Record<A4LayoutKey, LabelFormat> = {
  'a4-3x8': { width: 70, height: 37, grid: { cols: 3, rows: 8 } },
  'a4-4x10': { width: 52.5, height: 29.7, grid: { cols: 4, rows: 10 } },
}

/** Ходовые размеры термонаклеек, мм: ширина × длина. */
export const THERMAL_PRESETS: [number, number][] = [[58, 40], [58, 30], [40, 30], [100, 50]]
/** Допустимые размеры термонаклейки, мм — что печатают ходовые термопринтеры. */
export const THERMAL_LIMITS = { min: 15, max: 120 }

export const DEFAULT_PRINTER: PrinterSettings = { kind: 'thermal', width: 58, height: 40 }

/** Наклеек одной позиции за раз — защита от опечатки «1000» вместо «10». */
export const MAX_COPIES = 200
/** Наклеек на одну печать: каждая — QR в DOM, больше браузер строит заметно долго. */
export const MAX_TOTAL = 2000

const clampMm = (value: number, fallback: number) =>
  Number.isFinite(value) && value > 0
    ? Math.min(THERMAL_LIMITS.max, Math.max(THERMAL_LIMITS.min, Math.round(value * 10) / 10))
    : fallback

export function labelFormat(settings: PrinterSettings): LabelFormat {
  if (settings.kind === 'a4') return Object.hasOwn(A4_LAYOUTS, settings.layout) ? A4_LAYOUTS[settings.layout] : A4_LAYOUTS['a4-3x8']
  return { width: clampMm(settings.width, 58), height: clampMm(settings.height, 40), grid: null }
}

const STORAGE_KEY = 'accounting.labels.printer'

/** Настройки принтера этого браузера; хранилище может быть недоступно — тогда по умолчанию. */
export function loadPrinter(): PrinterSettings {
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? 'null') as PrinterSettings | null
    if (saved?.kind === 'a4' && Object.hasOwn(A4_LAYOUTS, saved.layout)) return saved
    if (saved?.kind === 'thermal') {
      return { kind: 'thermal', width: clampMm(saved.width, 58), height: clampMm(saved.height, 40) }
    }
  } catch { /* приватный режим / битое значение — по умолчанию */ }
  return DEFAULT_PRINTER
}

export function savePrinter(settings: PrinterSettings): void {
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify(settings)) } catch { /* не критично */ }
}

/** `{5: 2, 6: 0}` → `5:2`; нулевые позиции отбрасываются. */
export function serializeItems(counts: Record<number, number>): string {
  return Object.entries(counts)
    .filter(([, n]) => n > 0)
    .map(([id, n]) => `${id}:${Math.min(n, MAX_COPIES)}`)
    .join(',')
}

/** Обратное `serializeItems`, с отбрасыванием мусора из адресной строки. */
export function parseItems(value: string | null): [number, number][] {
  return (value ?? '').split(',').flatMap((part) => {
    const [id, n] = part.split(':').map(Number)
    return Number.isInteger(id) && id > 0 && Number.isInteger(n) && n > 0 ? [[id, Math.min(n, MAX_COPIES)] as [number, number]] : []
  })
}
