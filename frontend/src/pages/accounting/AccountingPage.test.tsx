import { describe, it, expect, beforeEach, vi } from 'vitest'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { render, screen, waitFor, fireEvent } from '../../test/test-utils'
import { server } from '../../test/msw/server'
import { useAuthStore } from '../../stores/authStore'
import { actionsFor } from '../../test/authz'
import AccountingPage from './AccountingPage'
import RequestAccountingBlock from '../../components/accounting/RequestAccountingBlock'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }))

const as = (role: string) =>
  useAuthStore.setState({ user: { id: 1, roles: [role], actions: actionsFor([role]) }, isAuthenticated: true, hydrating: false })

const MATERIAL = { id: 5, name: 'Кабель', category_id: 1, unit: 'м', purchase_unit: 'м', purchase_factor: '1',
  is_integer: false, min_stock: '50', is_active: true }

function mock(mode: 'prepare' | 'live' = 'live') {
  const receipts: unknown[] = []
  server.use(
    http.get('*/api/v2/accounting/status', () => HttpResponse.json({ mode, service: 'ok' })),
    http.get('*/api/v2/accounting/materials', () => HttpResponse.json([MATERIAL])),
    http.get('*/api/v2/accounting/categories', () => HttpResponse.json([{ id: 1, name: 'Электрика', account_code: '1010' }])),
    http.get('*/api/v2/accounting/suppliers', () => HttpResponse.json([{ id: 3, name: 'ООО Свет', inn: null, is_active: true }])),
    http.get('*/api/v2/accounting/stock', () => HttpResponse.json([{ material_id: 5, qty: '30.000', amount: '4500.00' }])),
    http.post('*/api/v2/accounting/attachments', () => HttpResponse.json({ media_id: 77 })),
    http.post('*/api/v2/accounting/receipts', async ({ request }) => {
      receipts.push(await request.json())
      return HttpResponse.json({ id: 1 })
    }),
  )
  return receipts
}

beforeEach(() => as('material_accountant'))

describe('Учётная панель', () => {
  it('склад: остаток с суммой, ниже минимума — выделен', async () => {
    mock()
    render(<AccountingPage />)
    const qty = await screen.findByText('30 м')
    expect(qty).toHaveClass('text-red-600')
    expect(screen.getAllByText('4 500')).toHaveLength(2) // строка и итог
  })

  it('кладовщик проводит приход с фото накладной', async () => {
    as('storekeeper')
    const receipts = mock()
    const user = userEvent.setup()
    render(<AccountingPage />)
    await user.click(await screen.findByRole('tab', { name: 'Приход' }))
    await user.selectOptions(await screen.findByLabelText('Материал'), '5')
    await user.type(screen.getByLabelText('Количество'), '10')
    await user.type(screen.getByLabelText('Сумма'), '1500')
    const post = screen.getByRole('button', { name: 'Провести приход' })
    expect(post).toBeDisabled() // без накладной не проводится
    fireEvent.change(screen.getByTestId('receipt-attachment'),
      { target: { files: [new File(['x'], 'n.jpg', { type: 'image/jpeg' })] } })
    await waitFor(() => expect(post).toBeEnabled())
    await user.click(post)
    await waitFor(() => expect(receipts).toHaveLength(1))
    expect(receipts[0]).toMatchObject({ attachment_media_ids: [77], lines: [{ material_id: 5, qty: '10', amount: '1500' }] })
  })

  it('режим подготовки — вкладки «Приход» нет', async () => {
    mock('prepare')
    render(<AccountingPage />)
    expect(await screen.findByText(/Режим подготовки/)).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: 'Приход' })).toBeNull()
  })
})

describe('Материалы в карточке заявки', () => {
  beforeEach(() => {
    vi.stubEnv('VITE_ACCOUNTING_ENABLED', 'true')
    server.use(
      http.get('*/api/v2/requests/261210-001/materials', () => HttpResponse.json([
        { line_id: 'l1', material_id: 5, material_name: 'Кабель', unit: 'м', qty: '2.000', state: 'posted' }])),
      http.get('*/api/v2/requests/261210-001/cost-bearer', () => HttpResponse.json({ cost_bearer: 'uk' })),
      http.get('*/api/v2/accounting/requests/261210-001/issues', () => HttpResponse.json([
        { id: 9, doc_type: 'request', op_date: '2026-12-10', material_id: 5, material_name: 'Кабель', unit: 'м',
          qty: '2.000', total_cost: '300.00', reversal_of_issue_id: null }])),
    )
  })

  it('менеджер видит себестоимость, сторно и «за чей счёт»', async () => {
    as('manager')
    render(<RequestAccountingBlock requestNumber="261210-001" />)
    expect(await screen.findByText(/· 300/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'сторно' })).toBeInTheDocument()
    expect(await screen.findByText('За чей счёт:')).toBeInTheDocument()
  })

  it('исполнитель видит материалы без цен', async () => {
    as('executor')
    render(<RequestAccountingBlock requestNumber="261210-001" />)
    expect(await screen.findByText(/Кабель — 2 м/)).toBeInTheDocument()
    expect(screen.queryByText(/300/)).toBeNull()
    expect(screen.queryByRole('button', { name: 'сторно' })).toBeNull()
  })
})
