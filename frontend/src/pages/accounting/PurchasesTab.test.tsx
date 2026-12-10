import { describe, it, expect, vi } from 'vitest'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { render, screen, waitFor } from '../../test/test-utils'
import { server } from '../../test/msw/server'
import PurchasesTab from './PurchasesTab'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }))

const CABLE = { id: 5, name: 'Кабель', category_id: 1, unit: 'м', purchase_unit: 'бухта', purchase_factor: '100',
  is_integer: false, min_stock: '250', is_active: true }
const PENDING = { id: 9, status: 'pending_approval', supplier_id: null, supplier_name: null, total_amount: '3000.00',
  actor_name: 'Инженер', lines: [{ id: 1, material_id: 5, material_name: 'Кабель', purchase_unit: 'бухта', qty: '2.000',
    qty_received: '0.000', price: '1500.00', source_kind: 'deficit', source_ref: null }] }

function mock() {
  const calls: { url: string; body: unknown }[] = []
  const record = async ({ request }: { request: Request }) => {
    calls.push({ url: new URL(request.url).pathname.replace(/^.*\/api\//, '/api/'), body: await request.json().catch(() => null) })
    return HttpResponse.json(PENDING)
  }
  server.use(
    http.get('*/api/v2/accounting/materials', () => HttpResponse.json([CABLE])),
    http.get('*/api/v2/accounting/suppliers', () => HttpResponse.json([])),
    http.get('*/api/v2/accounting/purchases', () => HttpResponse.json([PENDING])),
    http.get('*/api/v2/accounting/purchases/needs', () => HttpResponse.json({
      deficit: [{ material_id: 5, name: 'Кабель', unit: 'м', purchase_factor: '100', stock: '100', min_stock: '250',
        deficit: '150' }],
      requests: [
        { line_id: 'n1', request_number: '261210-001', material_id: 5, material_name: 'Кабель', unit: 'м', qty: '30',
          ordered: false },
        { line_id: 'n2', request_number: '261210-001', material_id: null, material_name: 'Хомут', unit: null, qty: '4',
          ordered: false },
      ] })),
    http.post('*/api/v2/accounting/purchases', record),
    http.post('*/api/v2/accounting/purchases/:id/:action', record),
  )
  return calls
}

describe('Закупки (3.2)', () => {
  it('инженер: из потребности — черновик в единицах закупки, «нет в справочнике» не выбрать', async () => {
    const calls = mock()
    const user = userEvent.setup()
    render(<PurchasesTab canManage canApprove={false} />)
    await user.click(await screen.findByLabelText('d5'))
    await user.click(screen.getByLabelText('n1'))
    expect(screen.getByLabelText('n2')).toBeDisabled()
    await user.click(screen.getByRole('button', { name: 'Сформировать закупку' }))
    await waitFor(() => expect(calls[0]?.body).toEqual({ lines: [
      { material_id: 5, qty: '1.5', source_kind: 'deficit' },
      { material_id: 5, qty: '0.3', source_kind: 'request', source_ref: '261210-001' },
    ] }))
    expect(screen.queryByRole('button', { name: 'Утвердить' })).toBeNull()
  })

  it('менеджер: утвердить или вернуть с причиной', async () => {
    const calls = mock()
    const user = userEvent.setup()
    render(<PurchasesTab canManage={false} canApprove />)
    expect(await screen.findByText('Ждёт утверждения')).toBeInTheDocument()
    expect(screen.queryByTestId('purchase-needs')).toBeNull()
    await user.click(screen.getByRole('button', { name: 'Вернуть' }))
    await user.type(screen.getByLabelText('Причина возврата'), 'дорого')
    await user.click(screen.getByRole('button', { name: 'ок' }))
    await waitFor(() => expect(calls.at(-1)).toEqual({ url: '/api/v2/accounting/purchases/9/return',
      body: { action: 'return', reason: 'дорого' } }))
    await user.click(await screen.findByRole('button', { name: 'Утвердить' }))
    await waitFor(() => expect(calls.at(-1)?.url).toBe('/api/v2/accounting/purchases/9/approve'))
  })
})
