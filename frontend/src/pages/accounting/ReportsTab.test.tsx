import { describe, it, expect } from 'vitest'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { render, screen } from '../../test/test-utils'
import { server } from '../../test/msw/server'
import ReportsTab from './ReportsTab'

describe('Отчёты (4.6)', () => {
  it('оборотная ведомость и расход в выбранном разрезе', async () => {
    const groups: string[] = []
    server.use(
      http.get('*/api/v2/accounting/reports/turnover', () => HttpResponse.json([{
        material_id: 5, material: 'Кабель', unit: 'м', opening_qty: '0.000', opening_amount: '0.00',
        in_qty: '100.000', in_amount: '300.00', out_qty: '10.000', out_amount: '30.00',
        closing_qty: '90.000', closing_amount: '270.00',
      }])),
      http.get('*/api/v2/accounting/reports/consumption', ({ request }) => {
        const group = new URL(request.url).searchParams.get('group') ?? ''
        groups.push(group)
        return HttpResponse.json(group === 'doc_type'
          ? [{ key: 'request', amount: '30.00', requests: 1 }]
          : [{ key: 'ул. Учётная 1', amount: '30.00', requests: 1 }])
      }),
    )
    render(<ReportsTab />)
    expect(await screen.findByText('Кабель, м')).toBeInTheDocument()
    expect(screen.getByText('На начало')).toBeInTheDocument()
    expect(await screen.findByText('ул. Учётная 1')).toBeInTheDocument()
    await userEvent.setup().selectOptions(screen.getByLabelText('Разрез'), 'doc_type')
    expect(await screen.findByText('По заявкам')).toBeInTheDocument()
    expect(groups).toEqual(['object', 'doc_type'])
  })
})
