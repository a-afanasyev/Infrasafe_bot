import { describe, it, expect, beforeEach, vi } from 'vitest'
import userEvent from '@testing-library/user-event'
import { render, screen } from '../../test/test-utils'
import DeletionRequestsPanel from './DeletionRequestsPanel'
import type { DeletionRequest } from '../../hooks/useDeletionRequests'

const { state, approveMutate, rejectMutate } = vi.hoisted(() => ({
  state: { items: [] as DeletionRequest[] },
  approveMutate: vi.fn(),
  rejectMutate: vi.fn(),
}))

vi.mock('../../hooks/useDeletionRequests', () => ({
  useDeletionRequests: () => ({ data: state.items }),
  useApproveDeletion: () => ({ mutate: approveMutate, isPending: false }),
  useRejectDeletion: () => ({ mutate: rejectMutate, isPending: false }),
}))

function item(over: Partial<DeletionRequest> = {}): DeletionRequest {
  return {
    id: 7, user_id: 28, name: 'Иван Петров', phone: '+998901112233',
    requested_at: '2026-12-08T10:00:00Z', due_at: '2026-12-11T10:00:00Z',
    open_requests: 0, ...over,
  }
}

beforeEach(() => {
  state.items = []
  approveMutate.mockClear()
  rejectMutate.mockClear()
})

describe('DeletionRequestsPanel', () => {
  it('без запросов панели нет', () => {
    const { container } = render(<DeletionRequestsPanel />)
    expect(container).toBeEmptyDOMElement()
  })

  it('подтверждение — только через диалог, затем запрос по id', async () => {
    state.items = [item()]
    render(<DeletionRequestsPanel />)
    expect(screen.getByText('Иван Петров')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Удалить данные' }))
    expect(approveMutate).not.toHaveBeenCalled()
    const buttons = screen.getAllByRole('button', { name: 'Удалить данные' })
    await userEvent.click(buttons[buttons.length - 1])
    expect(approveMutate).toHaveBeenCalledWith(7, expect.anything())
  })

  it('при открытых заявках удалить нельзя', () => {
    state.items = [item({ open_requests: 2 })]
    render(<DeletionRequestsPanel />)
    expect(screen.getByRole('button', { name: 'Удалить данные' })).toBeDisabled()
  })

  it('отказ требует причину', async () => {
    state.items = [item()]
    render(<DeletionRequestsPanel />)
    await userEvent.click(screen.getByRole('button', { name: 'Отклонить' }))
    const confirm = screen.getAllByRole('button', { name: 'Отклонить' }).at(-1)!
    expect(confirm).toBeDisabled()
    await userEvent.type(screen.getByLabelText('Причина'), 'долг по оплате')
    await userEvent.click(confirm)
    expect(rejectMutate).toHaveBeenCalledWith({ id: 7, reason: 'долг по оплате' }, expect.anything())
  })
})
