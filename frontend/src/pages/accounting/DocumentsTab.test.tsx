import { describe, it, expect, beforeEach, vi } from 'vitest'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { render, screen, waitFor, within } from '../../test/test-utils'
import { server } from '../../test/msw/server'
import DocumentsTab from './DocumentsTab'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }))

const RECEIPTS = [
  { doc_id: 1, doc_date: '2026-12-10', doc_number: 'Н-15', supplier: 'ООО Свет', supplier_inn: null, amount: '1500.00',
    reversal_of_doc_id: null },
  { doc_id: 2, doc_date: '2026-12-11', doc_number: 'Н-15', supplier: 'ООО Свет', supplier_inn: null, amount: '-1500.00',
    reversal_of_doc_id: 1 },
]
const ISSUES = [
  { id: 9, doc_type: 'request', op_date: '2026-12-11', material_id: 5, material_name: 'Кабель', unit: 'м', qty: '3.000',
    total_cost: '45.00', reversal_of_issue_id: null, request_number: '261211-004' },
]

let calls: { url: string; body: unknown }[]

beforeEach(() => {
  calls = []
  server.use(
    http.get('*/api/v2/accounting/forms/receipts', () => HttpResponse.json(RECEIPTS)),
    http.get('*/api/v2/accounting/forms/issues', () => HttpResponse.json(ISSUES)),
    http.post('*/api/v2/accounting/:kind/:id/delete', async ({ request }) => {
      calls.push({ url: new URL(request.url).pathname, body: await request.json() })
      return HttpResponse.json({ deleted: true })
    }),
  )
})

describe('Документы: удаление суперадмином', () => {
  it('приходы и списания месяца; у сторно кнопки нет', async () => {
    render(<DocumentsTab />)
    const receipts = await screen.findByRole('table', { name: 'Приходы' })
    expect(within(receipts).getAllByRole('row')).toHaveLength(3) // заголовок + 2
    expect(within(receipts).getAllByRole('button', { name: 'Удалить' })).toHaveLength(1)
    const issues = screen.getByRole('table', { name: 'Списания' })
    expect(within(issues).getByRole('row', { name: /Кабель 3 м 261211-004/ })).toBeInTheDocument()
  })

  it('удаление — только с причиной', async () => {
    const user = userEvent.setup()
    render(<DocumentsTab />)
    const issues = await screen.findByRole('table', { name: 'Списания' })
    await user.click(within(issues).getByRole('button', { name: 'Удалить' }))
    const confirm = within(issues).getByRole('button', { name: 'Подтвердить удаление' })
    expect(confirm).toBeDisabled()
    await user.type(within(issues).getByLabelText('Причина удаления'), 'ошибка ввода')
    await user.click(confirm)
    await waitFor(() => expect(calls).toHaveLength(1))
    expect(calls[0].url).toMatch(/\/api\/v2\/accounting\/issues\/9\/delete$/)
    expect(calls[0].body).toEqual({ reason: 'ошибка ввода' })
  })
})
