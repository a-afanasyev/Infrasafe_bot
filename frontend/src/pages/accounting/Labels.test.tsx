import { describe, it, expect, beforeEach } from 'vitest'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { Route, Routes } from 'react-router'
import { render, screen } from '../../test/test-utils'
import { server } from '../../test/msw/server'
import { labelFormat, loadPrinter, parseItems, serializeItems } from '../../features/accounting/labels'
import LabelsTab from './LabelsTab'
import LabelsPrintPage from './LabelsPrintPage'

const MATERIALS = [
  { id: 5, name: 'Кабель', sku: 'ЭЛ-0001', category_id: 1, unit: 'м', is_active: true },
  { id: 6, name: 'Лампа', sku: 'ЭЛ-0002', category_id: 1, unit: 'шт', is_active: true },
  { id: 7, name: 'Старый кран', sku: 'K2-0001', category_id: 2, unit: 'шт', is_active: false },
]

const mock = () => server.use(http.get('*/api/v2/accounting/materials', () => HttpResponse.json(MATERIALS)))
const openPrint = (items: string) =>
  render(<Routes><Route path="/l" element={<LabelsPrintPage />} /></Routes>, { routerEntries: [`/l?items=${items}`] })
const pageSize = (container: HTMLElement) => container.querySelector('style')?.textContent ?? ''

beforeEach(() => localStorage.clear())

describe('Наклейки', () => {
  it('позиции и количество — в адресе, мусор отбрасывается; размер термонаклейки в пределах', () => {
    expect(serializeItems({ 5: 2, 6: 0, 7: 1000 })).toBe('5:2,7:200')
    expect(parseItems('5:2,x:1,6:-1,7:1000,8')).toEqual([[5, 2], [7, 200]])
    expect(labelFormat({ kind: 'thermal', width: 500, height: 3 })).toMatchObject({ width: 120, height: 15, grid: null })
    expect(labelFormat({ kind: 'a4', layout: 'a4-4x10' }).grid).toEqual({ cols: 4, rows: 10 })
  })

  it('вкладка: скрытые позиции не предлагаются, ссылка несёт только позиции', async () => {
    mock()
    const user = userEvent.setup()
    render(<LabelsTab />)
    await screen.findByText('ЭЛ-0001')
    expect(screen.queryByText('Старый кран')).toBeNull()
    expect(screen.getByText('Укажите количество наклеек')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'По одной на каждую' }))
    const input = screen.getByLabelText('Наклеек: Кабель')
    await user.clear(input)
    await user.type(input, '3')
    const url = new URL(screen.getByRole('link', { name: 'Открыть печать: 4 шт.' }).getAttribute('href')!, 'http://x')
    expect(url.pathname).toMatch(/\/dashboard\/accounting\/labels$/)
    expect(Object.fromEntries(url.searchParams)).toEqual({ items: '5:3,6:1' })
  })

  it('по умолчанию — термопринтер 58×40: наклейка = страница; свой размер запоминается', async () => {
    mock()
    const user = userEvent.setup()
    const { container } = openPrint('6:2')
    expect(await screen.findAllByTestId('label-sheet')).toHaveLength(2)
    expect(pageSize(container)).toContain('size: 58mm 40mm')
    const width = screen.getByLabelText('Ширина, мм')
    await user.clear(width)
    await user.type(width, '75')
    await user.click(screen.getByRole('button', { name: '40×30' }))
    expect(pageSize(container)).toContain('size: 40mm 30mm')
    expect(loadPrinter()).toEqual({ kind: 'thermal', width: 40, height: 30 })
  })

  it('A4: листы по 24 или 40, на наклейке артикул и название', async () => {
    mock()
    const user = userEvent.setup()
    const { container } = openPrint('5:25,6:1')
    await screen.findAllByTestId('label')
    await user.selectOptions(screen.getByLabelText('Принтер'), 'a4')
    expect(pageSize(container)).toContain('size: A4')
    expect(screen.getAllByTestId('label')).toHaveLength(26)
    expect(screen.getAllByTestId('label-sheet')).toHaveLength(2)
    expect(screen.getByText(/Листов: 2/)).toBeInTheDocument()
    expect(screen.getAllByText('ЭЛ-0001')).toHaveLength(25)
    expect(screen.getByText('Лампа')).toBeInTheDocument()
    // неполный лист — с первой ячейки сверху, не по центру (ячейки листа вырублены на месте)
    const last = screen.getAllByTestId('label-sheet')[1]
    expect(last.style.alignContent).toBe('start')
    expect(last.style.paddingTop).toBe('0.5mm')  // (297 − 8 × 37) / 2
    await user.selectOptions(screen.getByLabelText('Лист самоклеек'), 'a4-4x10')
    expect(screen.getAllByTestId('label-sheet')).toHaveLength(1)
    expect(loadPrinter()).toEqual({ kind: 'a4', layout: 'a4-4x10' })
  })
})
