import { describe, it, expect, vi } from 'vitest'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { render, screen, waitFor } from '../../test/test-utils'
import { server } from '../../test/msw/server'
import LedgerTab from './LedgerTab'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }))

const entry = { id: 1, op_date: '2026-12-05', debit: '2010', credit: '1010', amount: '300.00', source_type: 'issue',
  material_name: 'Кабель', request_number: '261205-001', building_name: null, yard_name: null, reversal_of: null }

function mock() {
  const calls: { url: string; body?: unknown }[] = []
  server.use(
    http.get('*/api/v2/accounting/ledger/journal', ({ request }) => {
      calls.push({ url: new URL(request.url).search })
      return HttpResponse.json({ entries: [entry], has_more: false })
    }),
    http.get('*/api/v2/accounting/ledger/balance', () => HttpResponse.json({ account: '1010', rows: [
      { material_id: 5, material_name: 'Кабель', opening: '0.00', debit: '1000.00', credit: '300.00', closing: '700.00' }],
      total: { opening: '0.00', debit: '1000.00', credit: '300.00', closing: '700.00' } })),
    http.get('*/api/v2/accounting/reports/receipts', () => HttpResponse.json([
      { doc_id: 3, doc_date: '2026-11-30', doc_number: 'СФ-1', supplier: 'ООО Свет', supplier_inn: '301234567',
        amount: '-500.00', reversal_of_doc_id: 2 }])),
    http.get('*/api/v2/accounting/posting-rules', () => HttpResponse.json([
      { id: 3, op_type: 'issue', purpose: 'request', debit: '2010', credit: '1010' }])),
    http.put('*/api/v2/accounting/posting-rules/3', async ({ request }) => {
      calls.push({ url: 'rule', body: await request.json() })
      return HttpResponse.json({})
    }),
    http.post('*/api/v2/accounting/ledger/rebuild', async ({ request }) => {
      calls.push({ url: 'rebuild', body: await request.json() })
      return HttpResponse.json({ changed: 1 })
    }),
  )
  return calls
}

describe('Бухгалтерия (4.1)', () => {
  it('журнал по счёту 1010 за текущий месяц; ОСВ с итогом', async () => {
    const calls = mock()
    const user = userEvent.setup()
    render(<LedgerTab canEdit={false} />)
    expect(await screen.findByText('261205-001')).toBeInTheDocument()
    expect(calls[0].url).toMatch(/account=1010/)
    await user.clear(screen.getByLabelText('Счёт'))  // журнал без счёта — все проводки
    await waitFor(() => expect(calls.at(-1)?.url).not.toMatch(/account/))
    await user.type(screen.getByLabelText('Счёт'), '1010')
    await user.click(screen.getByRole('tab', { name: 'Оборотно-сальдовая' }))
    expect(await screen.findByText('Итого')).toBeInTheDocument()
    expect(screen.getAllByText('700').length).toBe(2)
    await user.click(screen.getByRole('tab', { name: 'Приходы (ЭСФ)' }))
    expect(await screen.findByText('301234567')).toBeInTheDocument()
    expect(screen.getByText('-500')).toBeInTheDocument()
  })

  it('без права правила только читаются; бухгалтер меняет счёт и пересобирает месяц', async () => {
    const calls = mock()
    const user = userEvent.setup()
    const { unmount } = render(<LedgerTab canEdit={false} />)
    await user.click(screen.getByRole('tab', { name: 'Правила проводок' }))
    expect(await screen.findByText('Списание на заявку')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Сохранить' })).toBeNull()
    unmount()

    render(<LedgerTab canEdit />)
    await user.click(screen.getByRole('tab', { name: 'Правила проводок' }))
    const debit = await screen.findByLabelText('Списание на заявку Дт')
    await user.clear(debit)
    await user.type(debit, '1010')
    expect(screen.getByRole('button', { name: 'Сохранить' })).toBeDisabled()  // Дт = Кт
    await user.clear(debit)
    await user.type(debit, '2310')
    await user.click(screen.getByRole('button', { name: 'Сохранить' }))
    await user.click(screen.getByRole('button', { name: 'Пересобрать проводки с месяца' }))
    await waitFor(() => expect(calls.filter((c) => c.body)).toEqual([
      { url: 'rule', body: { debit: '2310', credit: '1010' } },
      { url: 'rebuild', body: { month: expect.stringMatching(/^\d{4}-\d{2}-01$/) } },
    ]))
  })
})
