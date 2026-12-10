import { describe, it, expect } from 'vitest'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { render, screen } from '../../test/test-utils'
import { server } from '../../test/msw/server'
import FormsTab from './FormsTab'

describe('Печатные формы: заявка для учёта (4.5)', () => {
  it('по номеру — карточка без жителя и ссылка на акт', async () => {
    server.use(
      http.get('*/api/v2/accounting/forms/receipts', () => HttpResponse.json([])),
      http.get('*/api/v2/accounting/inventories', () => HttpResponse.json([])),
      http.get('*/api/v2/accounting/requests/261201-001', () => HttpResponse.json({
        request_number: '261201-001', category: 'Сантехника', status: 'Выполнена', address: 'ул. Учётная 1, кв. 5',
        description: 'Течёт кран, звоните [PHONE]', executor_name: 'Анна Ким', created_at: '2026-12-01T05:00:00Z',
        executed_at: '2026-12-02T05:00:00Z', completed_at: null,
      })),
    )
    render(<FormsTab />)
    await userEvent.setup().type(screen.getByRole('textbox', { name: 'Заявка' }), '261201-001')
    expect(await screen.findByText('Сантехника')).toBeInTheDocument()
    expect(screen.getByText('Анна Ким')).toBeInTheDocument()
    expect(screen.getByText('2026-12-02')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Акт списания материалов по заявке' })).toHaveAttribute('href', expect.stringContaining('rn=261201-001'))
  })
})
