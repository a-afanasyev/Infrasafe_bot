import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '../../test/test-utils'
import MaterialsCard from './MaterialsCard'

// «Материалы v2»: черновик мастера. Каталог 404 (учёт выключен) — формы нет;
// строки видны всегда; цен нет нигде (их и не приходит).

const { mockGet, mockPost, mockDelete, toastMock } = vi.hoisted(() => ({
  mockGet: vi.fn(), mockPost: vi.fn(), mockDelete: vi.fn(),
  toastMock: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}))
vi.mock('../twaClient', () => ({ twaClient: { get: mockGet, post: mockPost, delete: mockDelete } }))
vi.mock('sonner', () => ({ toast: toastMock }))

const N = '261210-001'
const LINE = { line_id: 'l1', material_id: 5, material_name: 'Кабель', unit: 'м', qty: '2.500', state: 'draft' }
const CATALOG = [{ id: 5, name: 'Кабель', unit: 'м', is_integer: false, free_qty: '70.000' }]
let catalogOff: boolean

beforeEach(() => {
  catalogOff = false
  mockGet.mockReset(); mockPost.mockReset(); mockDelete.mockReset()
  mockGet.mockImplementation((url: string) => {
    if (url === '/api/v2/accounting/catalog') {
      return catalogOff ? Promise.reject({ response: { status: 404 } }) : Promise.resolve({ data: CATALOG })
    }
    return Promise.resolve({ data: [LINE] })
  })
  mockPost.mockResolvedValue({ data: LINE })
  mockDelete.mockResolvedValue({})
})

describe('MaterialsCard', () => {
  it('мастер добавляет материал из справочника со свободным остатком', async () => {
    render(<MaterialsCard requestNumber={N} status="В работе" canEdit />)
    expect(await screen.findByText(/Кабель — 2.5 м/)).toBeInTheDocument()
    const select = await screen.findByRole('combobox', { name: 'Выберите материал' })
    expect(screen.getByRole('option', { name: /свободно 70 м/ })).toBeInTheDocument()
    fireEvent.change(select, { target: { value: '5' } })
    fireEvent.change(screen.getByLabelText('Количество'), { target: { value: '3' } })
    fireEvent.click(screen.getByRole('button', { name: 'Добавить' }))
    await waitFor(() => expect(mockPost).toHaveBeenCalledWith(`/api/v2/requests/${N}/materials`,
      { material_id: 5, qty: '3' }))
  })

  it('«нет в справочнике» — шлёт название', async () => {
    render(<MaterialsCard requestNumber={N} status="Закуп" canEdit />)
    fireEvent.change(await screen.findByRole('combobox', { name: 'Выберите материал' }), { target: { value: 'other' } })
    fireEvent.change(screen.getByLabelText('Название материала'), { target: { value: 'Хомут' } })
    fireEvent.change(screen.getByLabelText('Количество'), { target: { value: '1' } })
    fireEvent.click(screen.getByRole('button', { name: 'Добавить' }))
    await waitFor(() => expect(mockPost).toHaveBeenCalledWith(`/api/v2/requests/${N}/materials`,
      { name: 'Хомут', qty: '1' }))
  })

  it('учёт выключен — только список, без формы и удаления', async () => {
    catalogOff = true
    render(<MaterialsCard requestNumber={N} status="В работе" canEdit />)
    expect(await screen.findByText(/Кабель/)).toBeInTheDocument()
    await waitFor(() => expect(mockGet).toHaveBeenCalledWith('/api/v2/accounting/catalog', expect.anything()))
    expect(screen.queryByRole('combobox')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Убрать' })).toBeNull()
  })

  it('выполненная заявка — каталог не запрашивается', async () => {
    render(<MaterialsCard requestNumber={N} status="Выполнена" canEdit />)
    expect(await screen.findByText(/Кабель/)).toBeInTheDocument()
    expect(mockGet).not.toHaveBeenCalledWith('/api/v2/accounting/catalog', expect.anything())
  })
})
