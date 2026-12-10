import { afterEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '../../../test/test-utils'
import StockPage from './StockPage'

// Склад в TWA (3.4): учётная панель через TWA-клиент, права — из профиля.
const { mockGet } = vi.hoisted(() => ({ mockGet: vi.fn() }))
vi.mock('../../twaClient', () => ({ twaClient: { get: mockGet, post: vi.fn(), put: vi.fn() } }))

function mockApi(actions: string[]) {
  mockGet.mockImplementation((url: string) => {
    if (url === '/api/v2/profile') return Promise.resolve({ data: { actions } })
    if (url === '/api/v2/accounting/status') return Promise.resolve({ data: { mode: 'live', service: 'ok' } })
    if (url === '/api/v2/accounting/stock') return Promise.resolve({ data: [{ material_id: 5, qty: '12', amount: '1200' }] })
    if (url === '/api/v2/accounting/materials') {
      return Promise.resolve({ data: [{ id: 5, name: 'Кабель', category_id: 1, unit: 'м', purchase_unit: 'м',
        purchase_factor: '1', is_integer: false, is_active: true, min_stock: null }] })
    }
    return Promise.resolve({ data: [] })
  })
}

describe('Склад в TWA', () => {
  afterEach(() => { mockGet.mockReset(); window.history.pushState({}, '', '/') })

  it('кладовщик видит склад; запросы идут TWA-клиентом', async () => {
    window.history.pushState({}, '', `${import.meta.env.BASE_URL}twa/stock`)
    mockApi(['accounting.panel', 'accounting.stock.read', 'accounting.inventory.manage'])
    render(<StockPage />)
    expect(await screen.findByText('Кабель')).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'Инвентаризация' })).toBeInTheDocument()
    expect(mockGet).toHaveBeenCalledWith('/api/v2/accounting/stock')
  })

  it('без права панели — экран «недоступно», панель не грузится', async () => {
    window.history.pushState({}, '', `${import.meta.env.BASE_URL}twa/stock`)
    mockApi(['requests.materials.own'])
    render(<StockPage />)
    expect(await screen.findByText(/недоступ/i)).toBeInTheDocument()
    expect(mockGet).not.toHaveBeenCalledWith('/api/v2/accounting/status')
  })
})
