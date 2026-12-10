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

  it('контрольные сигналы (5.2): заявки и доли по исполнителям', async () => {
    server.use(
      http.get('*/api/v2/accounting/reports/turnover', () => HttpResponse.json([])),
      http.get('*/api/v2/accounting/reports/consumption', () => HttpResponse.json([])),
      http.get('*/api/v2/accounting/reports/signals', () => HttpResponse.json({
        no_materials: [{ request_number: '261201-005', category: 'plumbing', executor: 'Иванов', share: 0.8 }],
        above_typical: [],
        executors: [{ executor: 'Петров', amount: '100.00', waste_amount: '25.00', own_issues: 4, no_photo_issues: 1 }],
        similar_photos: { enabled: true, truncated: false, pairs: [{ distance: 1,
          a: { id: 1, request_number: '261201-007', category: 'completion_photo', uploaded_at: null },
          b: { id: 2, request_number: '261202-003', category: 'before_photo', uploaded_at: null } }] },
      })),
    )
    render(<ReportsTab />)
    expect(await screen.findByText('Контрольные сигналы')).toBeInTheDocument()
    expect(screen.getByText(/261201-005/)).toBeInTheDocument()
    expect(screen.getByText(/в 80% заявок/)).toBeInTheDocument()
    expect(screen.getByText('Петров')).toBeInTheDocument()
    expect(screen.getAllByText('25%')).toHaveLength(2)  // отходы 25 из 100, без фото 1 из 4
    expect(screen.getByText('Нет')).toBeInTheDocument()  // выше типичного — пусто
    expect(screen.getByText(/261201-007 \(после\) ↔ 261202-003 \(до\)/)).toBeInTheDocument()
  })
})
