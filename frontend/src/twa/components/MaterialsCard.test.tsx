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
vi.mock('@/utils/downscaleImage', () => ({ downscaleImage: (file: File) => Promise.resolve(file) }))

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
      { material_id: 5, qty: '3', kind: 'used' }))
  })

  it('«нет в справочнике» — шлёт название', async () => {
    render(<MaterialsCard requestNumber={N} status="Закуп" canEdit />)
    fireEvent.change(await screen.findByRole('combobox', { name: 'Выберите материал' }), { target: { value: 'other' } })
    fireEvent.change(screen.getByLabelText('Название материала'), { target: { value: 'Хомут' } })
    fireEvent.change(screen.getByLabelText('Количество'), { target: { value: '1' } })
    fireEvent.click(screen.getByRole('button', { name: 'Добавить' }))
    await waitFor(() => expect(mockPost).toHaveBeenCalledWith(`/api/v2/requests/${N}/materials`,
      { name: 'Хомут', qty: '1', kind: 'used' }))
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

  it('обрезок: материал, количество, фото — один ключ на повтор той же попытки', async () => {
    mockPost.mockRejectedValueOnce({ response: { status: 503 } }).mockResolvedValue({ data: LINE })
    render(<MaterialsCard requestNumber={N} status="В работе" canEdit />)
    fireEvent.change(await screen.findByRole('combobox', { name: 'Обрезок — материал' }), { target: { value: '5' } })
    fireEvent.change(screen.getByLabelText('Количество обрезка'), { target: { value: '0,4' } })
    const input = screen.getByTestId('waste-photo')
    const photo = new File(['x'], 'w.jpg', { type: 'image/jpeg' })
    fireEvent.change(input, { target: { files: [photo] } })
    await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1))
    fireEvent.change(input, { target: { files: [photo] } })
    await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(2))
    const [url, form] = mockPost.mock.calls[0] as [string, FormData]
    expect(url).toBe(`/api/v2/requests/${N}/materials/waste`)
    expect([form.get('material_id'), form.get('qty')]).toEqual(['5', '0.4'])
    expect((mockPost.mock.calls[1][1] as FormData).get('idempotency_key')).toBe(form.get('idempotency_key'))
    await waitFor(() => expect(toastMock.success).toHaveBeenCalled())
  })

  it('фото материалов (N2): кнопка при черновике, своя загрузка с ключом', async () => {
    mockPost.mockResolvedValue({ data: { media_id: 7, count: 1 } })
    render(<MaterialsCard requestNumber={N} status="В работе" canEdit />)
    expect(await screen.findByRole('button', { name: /Фото материалов/ })).toBeInTheDocument()
    fireEvent.change(screen.getByTestId('materials-photo'),
      { target: { files: [new File(['x'], 'm.jpg', { type: 'image/jpeg' })] } })
    await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1))
    const [url, form] = mockPost.mock.calls[0] as [string, FormData]
    expect(url).toBe(`/api/v2/requests/${N}/materials-photo`)
    expect(form.get('idempotency_key')).toBeTruthy()
    await waitFor(() => expect(toastMock.success).toHaveBeenCalled())
  })

  it('фото материалов не предлагается в закрытой заявке', async () => {
    render(<MaterialsCard requestNumber={N} status="Выполнена" canEdit />)
    expect(await screen.findByText(/Кабель/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Фото материалов/ })).toBeNull()
  })

  it('потребность (3.1): своя секция, форма только в «Закупе», без фото и обрезков', async () => {
    const NEED = { ...LINE, line_id: 'n1', kind: 'need', material_name: 'Хомут', unit: 'шт', qty: '4' }
    mockGet.mockImplementation((url: string) => url === '/api/v2/accounting/catalog'
      ? Promise.resolve({ data: CATALOG }) : Promise.resolve({ data: [LINE, NEED] }))
    const { unmount } = render(<MaterialsCard requestNumber={N} status="В работе" canEdit kind="need" />)
    expect(await screen.findByText('Нужно купить')).toBeInTheDocument()
    expect(screen.getByText(/Хомут — 4 шт/)).toBeInTheDocument()
    expect(screen.queryByText(/Кабель — 2.5/)).toBeNull()
    expect(screen.queryByRole('combobox')).toBeNull()
    unmount()
    render(<MaterialsCard requestNumber={N} status="Закуп" canEdit kind="need" />)
    fireEvent.change(await screen.findByRole('combobox', { name: 'Выберите материал' }), { target: { value: '5' } })
    fireEvent.change(screen.getByLabelText('Количество'), { target: { value: '10' } })
    fireEvent.click(screen.getByRole('button', { name: 'Добавить' }))
    await waitFor(() => expect(mockPost).toHaveBeenCalledWith(`/api/v2/requests/${N}/materials`,
      { material_id: 5, qty: '10', kind: 'need' }))
    expect(screen.queryByRole('button', { name: /Фото материалов/ })).toBeNull()
    expect(screen.queryByRole('combobox', { name: 'Обрезок — материал' })).toBeNull()
  })
})
