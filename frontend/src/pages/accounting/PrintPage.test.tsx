import { describe, it, expect } from 'vitest'
import { http, HttpResponse } from 'msw'
import { render, screen } from '../../test/test-utils'
import { server } from '../../test/msw/server'
import PrintPage from './PrintPage'

const signers = { director: 'Каримов А.', storekeeper: 'Петров П.', accountant: 'Сидорова С.', commission: ['Иванов И.', 'Юсупов Ю.'] }

function mock() {
  server.use(
    http.get('*/api/v2/accounting/status', () => HttpResponse.json({ mode: 'live', service: 'ok', signers })),
    http.get('*/api/v2/accounting/forms/receipts/5', () => HttpResponse.json({
      id: 5, doc_type: 'purchase', doc_date: '2026-11-30', doc_number: 'СФ-1', supplier: 'ООО Свет', supplier_inn: '301234567',
      reversal_of_doc_id: null, warehouse: 'Основной склад',
      lines: [{ material: 'Кабель', unit: 'м', qty: '100', amount: '1000.00' }, { material: 'Лампа', unit: 'шт', qty: '2', amount: '50.50' }],
    })),
    http.get('*/api/v2/accounting/inventories/3', () => HttpResponse.json({
      id: 3, status: 'posted', started_by_name: 'Кладовщик', abort_reason: null, lines: [
        { material_id: 1, material_name: 'Кабель', unit: 'м', is_integer: false, qty_book: '10', qty_in_requests: '2', qty_fact: '7' },
        { material_id: 2, material_name: 'Лампа', unit: 'шт', is_integer: true, qty_book: '4', qty_in_requests: null, qty_fact: '5' },
      ],
    })),
    http.get('*/api/v2/accounting/forms/issues', ({ request }) => HttpResponse.json(
      new URL(request.url).searchParams.getAll('doc_type').join() !== 'request,object' ? [] : [
        { id: 1, doc_type: 'request', op_date: '2026-11-10', material_id: 1, material_name: 'Кабель', unit: 'м', qty: '3',
          total_cost: '30.00', reversal_of_issue_id: null, request_number: '261110-001' },
        { id: 3, doc_type: 'request', op_date: '2026-11-12', material_id: 1, material_name: 'Кабель', unit: 'м', qty: '1',
          total_cost: '10.00', reversal_of_issue_id: 1, request_number: '261110-001' },
      ])),
  )
}

describe('Печатные формы (4.4)', () => {
  it('приходный ордер: два языка в заголовке, итог и подписанты из настроек', async () => {
    mock()
    render(<PrintPage />, { routerEntries: ['/print?form=receipt&id=5'] })
    expect(await screen.findByRole('heading', { name: 'Приходный ордер / Kirim orderi № ПО-5' })).toBeInTheDocument()
    expect(screen.getByText('301234567', { exact: false })).toBeInTheDocument()
    expect(screen.getByText('1 050,5')).toBeInTheDocument()
    expect(screen.getByText('Петров П.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Печать / Chop etish' })).toBeInTheDocument()
  })

  it('сличительная ведомость: излишек и недостача, вся комиссия', async () => {
    mock()
    render(<PrintPage />, { routerEntries: ['/print?form=compare&id=3'] })
    expect(await screen.findByRole('heading', { name: /Сличительная ведомость .*№ СВ-3/ })).toBeInTheDocument()
    const rows = screen.getAllByRole('row')
    expect(rows[1]).toHaveTextContent('Кабель' + 'м' + '10' + '2' + '7' + '1')
    expect(rows[2]).toHaveTextContent('Лампа' + 'шт' + '4' + '0' + '5' + '1')
    expect(screen.getByText('Иванов И.')).toBeInTheDocument()
    expect(screen.getByText('Юсупов Ю.')).toBeInTheDocument()
  })

  it('сводный акт: только списания по заявкам и без заявки, сторно с минусом в количестве и сумме', async () => {
    mock()
    render(<PrintPage />, { routerEntries: ['/print?form=summary&from=2026-11-01&to=2026-11-30'] })
    expect(await screen.findByRole('heading', { name: /№ СА-20261101-20261130/ })).toBeInTheDocument()
    expect(screen.getAllByRole('row')).toHaveLength(4)  // шапка, две строки, итог
    expect(screen.getByText('-10')).toBeInTheDocument()
    expect(screen.getByText('-1')).toBeInTheDocument()
    expect(screen.getByText('20')).toBeInTheDocument()
  })
})
