import { describe, expect, it, onTestFinished, vi } from 'vitest'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { render, screen, waitFor } from '../../test/test-utils'
import { server } from '../../test/msw/server'
import PeriodsView from './PeriodsView'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }))

function mock(blockers: unknown[], periods: unknown[] = []) {
  const calls: unknown[] = []
  server.use(
    http.get('*/api/v2/accounting/periods', () => HttpResponse.json(periods)),
    http.get('*/api/v2/accounting/periods/blockers', () => HttpResponse.json({ blockers })),
    http.post('*/api/v2/accounting/periods/close', async ({ request }) => {
      calls.push(['close', await request.json()])
      return HttpResponse.json({})
    }),
    http.get('*/api/v2/accounting/exports', () => HttpResponse.json([])),
    http.post('*/api/v2/accounting/exports', async ({ request }) => {
      calls.push(['export', await request.json()])
      return new HttpResponse('xlsx', { headers: { 'Content-Disposition': 'attachment; filename="uk-materials-2026-11-v1.xlsx"' } })
    }),
    http.post('*/api/v2/accounting/periods/reopen', async ({ request }) => {
      calls.push(['reopen', await request.json()])
      return HttpResponse.json({})
    }),
  )
  return calls
}

describe('Закрытие месяца (4.2)', () => {
  it('блокеры показаны и запрещают закрыть', async () => {
    mock([{ code: 'awaiting_stock', count: 2 }, { code: 'k5_mismatch', ledger: '100.00', stock: '90.00' }])
    render(<PeriodsView canEdit />)
    expect(await screen.findByText(/Заявки «ждёт склад»: 2/)).toBeInTheDocument()
    expect(screen.getByText(/по проводкам 100, по партиям 90/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Закрыть месяц' })).toBeDisabled()
  })

  it('без блокеров бухгалтер закрывает; закрытый переоткрывается только с причиной', async () => {
    const calls = mock([])
    const user = userEvent.setup()
    const { unmount } = render(<PeriodsView canEdit />)
    await user.click(await screen.findByRole('button', { name: 'Закрыть месяц' }))
    await waitFor(() => expect(calls).toEqual([['close', { month: expect.stringMatching(/^\d{4}-\d{2}-01$/) }]]))
    unmount()

    const month = (calls[0] as [string, { month: string }])[1].month
    const again = mock([], [{ month, closed_at: '2026-12-01T00:00:00Z', closed_by: 'Бухгалтер', reopen_log: [] }])
    render(<PeriodsView canEdit />)
    const reopen = await screen.findByRole('button', { name: 'Переоткрыть' })
    expect(reopen).toBeDisabled()
    await user.type(screen.getByLabelText('Причина переоткрытия'), 'ошибка в накладной')
    await user.click(reopen)
    await waitFor(() => expect(again.at(-1)).toEqual(['reopen', { month, reason: 'ошибка в накладной' }]))
  })

  it('закрытый месяц выгружается в XLSX; у читателя кнопок выгрузки нет', async () => {
    URL.createObjectURL = vi.fn(() => 'blob:x')
    URL.revokeObjectURL = vi.fn()
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    // Экран открывается на прошлом месяце: без фиксированной даты тест ломается с новым месяцем.
    vi.useFakeTimers({ toFake: ['Date'], now: new Date('2026-12-10T12:00:00Z') })
    onTestFinished(() => { vi.useRealTimers() })
    const month = '2026-11-01'
    const calls = mock([], [{ month, closed_at: '2026-12-01T00:00:00Z', closed_by: 'Бухгалтер', reopen_log: [] }])
    const user = userEvent.setup()
    const { unmount } = render(<PeriodsView canEdit={false} />)
    await screen.findByText(/Месяц закрыт/)
    expect(screen.queryByRole('button', { name: 'Скачать XLSX' })).toBeNull()
    unmount()
    render(<PeriodsView canEdit />)
    const input = await screen.findByLabelText('Месяц')
    await user.clear(input)
    await user.type(input, '2026-11')
    await user.click(await screen.findByRole('button', { name: 'Скачать XLSX' }))
    await waitFor(() => expect(calls).toContainEqual(['export', { month, format: 'xlsx' }]))
    await waitFor(() => expect(click).toHaveBeenCalled())
  })
})
