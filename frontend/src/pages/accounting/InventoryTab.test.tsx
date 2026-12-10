import { describe, it, expect, vi } from 'vitest'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { render, screen, waitFor } from '../../test/test-utils'
import { server } from '../../test/msw/server'
import InventoryTab from './InventoryTab'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }))

const line = (material_id: number, name: string, book: string, inRequests: string, fact: string | null) => ({
  material_id, material_name: name, unit: 'шт', is_integer: true, qty_book: book, qty_in_requests: inRequests,
  qty_fact: fact })

function mock(lines: unknown[]) {
  const calls: { url: string; body: unknown }[] = []
  const sheet = { id: 4, status: 'counting', started_by_name: 'Кладовщик', abort_reason: null, lines }
  const record = async ({ request }: { request: Request }) => {
    calls.push({ url: new URL(request.url).pathname.replace(/^.*\/api\//, '/api/'), body: await request.json() })
    return HttpResponse.json(sheet)
  }
  server.use(
    http.get('*/api/v2/accounting/inventories', () => HttpResponse.json([sheet])),
    http.get('*/api/v2/accounting/inventories/4', () => HttpResponse.json(sheet)),
    http.put('*/api/v2/accounting/inventories/4/facts', record),
    http.post('*/api/v2/accounting/inventories/4/post', record),
    http.post('*/api/v2/accounting/inventories/4/abort', record),
  )
  return calls
}

describe('Инвентаризация (3.3)', () => {
  it('сличение с заявками; излишек не проводится без решения, с решением — уходит в команду', async () => {
    const calls = mock([line(5, 'Лампа', '10', '2', '9'), line(6, 'Хомут', '4', '0', '4')])
    const user = userEvent.setup()
    render(<InventoryTab canManage={false} canPost canUnlock={false} />)
    // ожидается 10 − 2 = 8, на полке 9 → излишек 1
    expect(await screen.findByText('Лампа, шт')).toBeInTheDocument()
    const post = screen.getByRole('button', { name: 'Провести ведомость' })
    expect(post).toBeDisabled()
    await user.selectOptions(screen.getByLabelText('Излишек: Лампа'), 'post')
    await user.type(screen.getByLabelText('Цена за ед.: Лампа'), '1500')
    await waitFor(() => expect(post).toBeEnabled())
    await user.click(post)
    await waitFor(() => expect(calls.at(-1)).toEqual({ url: '/api/v2/accounting/inventories/4/post',
      body: { decisions: [{ material_id: 5, decision: 'post', price: '1500' }] } }))
    expect(screen.queryByRole('button', { name: 'Снять блокировку' })).toBeNull()
  })

  it('факт сохраняется по изменённым строкам; без факта по всем — не проводится', async () => {
    const calls = mock([line(5, 'Лампа', '10', '0', null)])
    const user = userEvent.setup()
    render(<InventoryTab canManage canPost={false} canUnlock />)
    await user.type(await screen.findByLabelText('Факт: Лампа'), '7')
    expect(screen.queryByRole('button', { name: 'Провести ведомость' })).toBeNull()  // проводит бухгалтер
    await user.click(screen.getByRole('button', { name: 'Сохранить факт' }))
    await waitFor(() => expect(calls.at(-1)).toEqual({ url: '/api/v2/accounting/inventories/4/facts',
      body: { facts: [{ material_id: 5, qty_fact: '7' }] } }))
    await user.click(screen.getByRole('button', { name: 'Снять блокировку' }))
    await user.type(screen.getByLabelText('Причина снятия'), 'кладовщик заболел')
    await user.click(screen.getByRole('button', { name: 'ок' }))
    await waitFor(() => expect(calls.at(-1)?.url).toBe('/api/v2/accounting/inventories/4/abort'))
  })
})
