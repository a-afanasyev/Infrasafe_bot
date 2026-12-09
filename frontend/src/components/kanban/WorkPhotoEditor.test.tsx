import { describe, it, expect, vi, beforeEach } from 'vitest'
import userEvent from '@testing-library/user-event'
import { render, screen, waitFor } from '../../test/test-utils'
import WorkPhotoEditor from './WorkPhotoEditor'

// PR 0.5 (N7): удаление и замена фото работ менеджером — причина обязательна.

const { mockDelete, mockPut, toastMock } = vi.hoisted(() => ({
  mockDelete: vi.fn(),
  mockPut: vi.fn(),
  toastMock: { success: vi.fn(), error: vi.fn() },
}))
vi.mock('../../api/client', () => ({ apiClient: { delete: mockDelete, put: mockPut } }))
vi.mock('sonner', () => ({ toast: toastMock }))

const URL = '/api/v2/requests/261209-050/photos/7'

function renderEditor(onClose = vi.fn()) {
  render(<WorkPhotoEditor requestNumber="261209-050" mediaId={7} onClose={onClose} />)
  return onClose
}

beforeEach(() => {
  mockDelete.mockReset().mockResolvedValue({})
  mockPut.mockReset().mockResolvedValue({ data: { media_id: 8 } })
  toastMock.success.mockReset()
  toastMock.error.mockReset()
})

describe('WorkPhotoEditor', () => {
  it('без причины удалить и заменить нельзя', () => {
    renderEditor()
    expect(screen.getByRole('button', { name: 'Удалить' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Заменить…' })).toBeDisabled()
  })

  it('удаление шлёт DELETE с причиной и закрывает панель', async () => {
    const onClose = renderEditor()
    await userEvent.type(screen.getByRole('textbox'), 'не то место')
    await userEvent.click(screen.getByRole('button', { name: 'Удалить' }))
    await waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(mockDelete).toHaveBeenCalledWith(URL, { params: { reason: 'не то место' } })
  })

  it('замена шлёт PUT с фото и причиной', async () => {
    renderEditor()
    await userEvent.type(screen.getByRole('textbox'), 'размыто')
    await userEvent.upload(screen.getByTestId('work-photo-replace-input'),
      new File(['x'], 'new.png', { type: 'image/png' }))
    await waitFor(() => expect(mockPut).toHaveBeenCalled())
    const form = mockPut.mock.calls[0][1] as FormData
    expect(mockPut.mock.calls[0][0]).toBe(URL)
    expect(form.get('reason')).toBe('размыто')
    expect(form.get('photo')).toBeInstanceOf(File)
  })

  it('отказ сервера показан понятным текстом, панель остаётся', async () => {
    mockDelete.mockRejectedValue({ response: { status: 409, data: { detail: 'last_required_photo' } } })
    const onClose = renderEditor()
    await userEvent.type(screen.getByRole('textbox'), 'не то место')
    await userEvent.click(screen.getByRole('button', { name: 'Удалить' }))
    await waitFor(() => expect(toastMock.error).toHaveBeenCalledWith(
      'Это последнее обязательное фото выполненной заявки — его можно только заменить'))
    expect(onClose).not.toHaveBeenCalled()
  })
})
