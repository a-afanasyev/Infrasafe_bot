import { describe, it, expect, beforeEach, vi } from 'vitest'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { render, screen, waitFor } from '../../test/test-utils'
import { server } from '../../test/msw/server'
import { apiClient } from '../../api/client'
import RestoreCancelledModal from './RestoreCancelledModal'

// Возврат отменённой заявки в работу (суперадмин): тело запроса определяет, какое
// действие выполнит движок, поэтому проверяем именно его.

const EMPLOYEES = [
  { id: 5, first_name: 'Иван', last_name: 'Иванов', phone: null, specialization: ['plumber'],
    active_shift_id: 11, verification_status: 'verified', status: 'approved', roles: ['executor'] },
  { id: 7, first_name: 'Пётр', last_name: 'Петров', phone: null, specialization: ['plumber'],
    active_shift_id: null, verification_status: 'verified', status: 'approved', roles: ['executor'] },
]

beforeEach(() => {
  vi.restoreAllMocks()
  server.use(http.get('*/api/v2/shifts/employees', () => HttpResponse.json(EMPLOYEES)))
})

describe('RestoreCancelledModal', () => {
  it('по умолчанию выбран прежний исполнитель; «дежурного» нет; PATCH несёт статус и исполнителя', async () => {
    const patch = vi.spyOn(apiClient, 'patch').mockResolvedValue({ data: {} })
    const user = userEvent.setup()
    render(<RestoreCancelledModal requestNumber="261110-018" category="plumbing"
      previousExecutorId={5} onClose={() => {}} />)
    await screen.findByText('Пётр Петров')

    expect(screen.queryByText(/Дежурн/)).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Вернуть в работу' }))

    await waitFor(() => expect(patch).toHaveBeenCalledWith(
      '/api/v2/requests/261110-018', { status: 'В работе', executor_id: 5 }))
  })

  it('без прежнего исполнителя кнопка неактивна, пока исполнитель не выбран', async () => {
    const patch = vi.spyOn(apiClient, 'patch').mockResolvedValue({ data: {} })
    const user = userEvent.setup()
    render(<RestoreCancelledModal requestNumber="261110-018" category="plumbing"
      previousExecutorId={null} onClose={() => {}} />)
    await screen.findByText('Пётр Петров')

    const confirm = screen.getByRole('button', { name: 'Вернуть в работу' })
    expect(confirm).toBeDisabled()
    await user.click(screen.getByText('Пётр Петров'))
    await user.click(confirm)

    await waitFor(() => expect(patch).toHaveBeenCalledWith(
      '/api/v2/requests/261110-018', { status: 'В работе', executor_id: 7 }))
  })
})
