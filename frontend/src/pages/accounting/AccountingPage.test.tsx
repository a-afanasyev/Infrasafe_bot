import { describe, it, expect, beforeEach, vi } from 'vitest'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { render, screen, waitFor, fireEvent, within } from '../../test/test-utils'
import { server } from '../../test/msw/server'
import { useAuthStore } from '../../stores/authStore'
import { actionsFor } from '../../test/authz'
import AccountingPage from './AccountingPage'
import RequestAccountingBlock from '../../components/accounting/RequestAccountingBlock'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }))

const as = (role: string) =>
  useAuthStore.setState({ user: { id: 1, roles: [role], actions: actionsFor([role]) }, isAuthenticated: true, hydrating: false })

const MATERIAL = { id: 5, name: 'Кабель', sku: 'ЭЛ-0001', category_id: 1, unit: 'м', purchase_unit: 'м', purchase_factor: '1',
  is_integer: false, min_stock: '50', is_active: true }

function mock(mode: 'prepare' | 'live' = 'live') {
  const receipts: unknown[] = []
  server.use(
    http.get('*/api/v2/accounting/status', () => HttpResponse.json({ mode, service: 'ok' })),
    http.get('*/api/v2/accounting/materials', () => HttpResponse.json([MATERIAL])),
    http.get('*/api/v2/accounting/categories', () => HttpResponse.json([{ id: 1, name: 'Электрика', account_code: '1010', prefix: 'EL' }])),
    http.get('*/api/v2/accounting/suppliers', () => HttpResponse.json([{ id: 3, name: 'ООО Свет', inn: null, is_active: true }])),
    http.get('*/api/v2/accounting/units', () => HttpResponse.json([
      { id: 1, name: 'м', name_uz: 'm', is_active: true }, { id: 2, name: 'шт', name_uz: null, is_active: true },
      { id: 3, name: 'бухта', name_uz: null, is_active: true }, { id: 4, name: 'кг', name_uz: null, is_active: false },
    ])),
    http.get('*/api/v2/accounting/stock', () => HttpResponse.json([{ material_id: 5, qty: '30.000', amount: '4500.00' }])),
    http.post('*/api/v2/accounting/attachments', () => HttpResponse.json({ media_id: 77 })),
    http.post('*/api/v2/accounting/receipts', async ({ request }) => {
      receipts.push(await request.json())
      return HttpResponse.json({ id: 1 })
    }),
  )
  return receipts
}

beforeEach(() => as('material_accountant'))

describe('Учётная панель', () => {
  it('склад: остаток с суммой, ниже минимума — выделен', async () => {
    mock()
    render(<AccountingPage />)
    const qty = await screen.findByText('30 м')
    expect(qty).toHaveClass('text-red-600')
    expect(screen.getAllByText('4 500')).toHaveLength(2) // строка и итог
  })

  it('ошибка сервера — не «Склад пуст»: текст и «Повторить» (A15-14)', async () => {
    mock()
    server.use(http.get('*/api/v2/accounting/stock', () => HttpResponse.json({ detail: 'x' }, { status: 503 })))
    render(<AccountingPage />)
    expect(await screen.findByRole('alert', {}, { timeout: 5000 })).toBeInTheDocument()
    expect(screen.queryByText('Склад пуст')).toBeNull()
    mock()
    await userEvent.click(screen.getByRole('button', { name: 'Повторить' }))
    expect(await screen.findByText('30 м')).toBeInTheDocument()
  })

  it('кладовщик проводит приход с фото накладной', async () => {
    as('storekeeper')
    const receipts = mock()
    const user = userEvent.setup()
    render(<AccountingPage />)
    await user.click(await screen.findByRole('tab', { name: 'Приход' }))
    await user.selectOptions(await screen.findByLabelText('Материал'), '5')
    await user.type(screen.getByLabelText('Количество'), '10')
    await user.type(screen.getByLabelText('Сумма'), '1500')
    const post = screen.getByRole('button', { name: 'Провести приход' })
    expect(post).toBeDisabled() // без накладной не проводится
    fireEvent.change(screen.getByTestId('receipt-attachment'),
      { target: { files: [new File(['x'], 'n.jpg', { type: 'image/jpeg' })] } })
    await waitFor(() => expect(post).toBeEnabled())
    await user.click(post)
    await waitFor(() => expect(receipts).toHaveLength(1))
    expect(receipts[0]).toMatchObject({ attachment_media_ids: [77], lines: [{ material_id: 5, qty: '10', amount: '1500' }] })
  })

  it('директор только читает: склад, справочник без правки, формы — без прихода, закупок и разбора (4.5)', async () => {
    as('director')
    mock()
    render(<AccountingPage />)
    await screen.findByRole('tab', { name: 'Склад' })
    const tabs = screen.getAllByRole('tab').map((tab) => tab.textContent)
    expect(tabs).toEqual(['Склад', 'Справочник', 'Наклейки', 'Отчёты', 'Печатные формы'])
    fireEvent.click(screen.getByRole('tab', { name: 'Справочник' }))
    expect(await screen.findByRole('row', { name: /Кабель м Электрика/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Добавить|Сохранить/ })).toBeNull()
  })

  it('вкладки сгруппированы: приход и расход, справочники, отчёты', async () => {
    mock()
    render(<AccountingPage />)
    await screen.findByRole('tab', { name: 'Склад' })
    const names = (group: string) =>
      within(screen.getByRole('tablist', { name: group })).getAllByRole('tab').map((tab) => tab.textContent)
    // «Закупок» у бухгалтера материалов нет — нет прав на закупки (как и до группировки)
    // «Документы» — у бухгалтера материалов есть перенос даты прихода (2026-12-12)
    expect(names('Приход и расход')).toEqual(['Приход', 'Без заявки', 'Разбор', 'Обрезки', 'Инвентаризация', 'Документы'])
    expect(names('Справочники')).toEqual(['Справочник', 'Наклейки'])
    expect(names('Отчёты')).toEqual(['Отчёты', 'Печатные формы'])
    fireEvent.click(screen.getByRole('tab', { name: 'Справочник' }))
    expect(await screen.findByRole('row', { name: /Кабель м Электрика/ })).toBeInTheDocument()
  })

  it('справочники — таблицами: материалы, категории, поставщики', async () => {
    mock()
    render(<AccountingPage />)
    fireEvent.click(await screen.findByRole('tab', { name: 'Справочник' }))
    const table = (name: string) => screen.getByRole('table', { name })
    const headers = (name: string) => within(table(name)).getAllByRole('columnheader').map((h) => h.textContent)
    await screen.findByRole('table', { name: 'Материалы' })
    // последний столбец — действия («Изменить»: у бухгалтера есть право на справочник)
    expect(headers('Материалы')).toEqual(['Артикул', 'Материал', 'Единица', 'Категория', 'Штучный', 'Мин. остаток', ''])
    expect(within(table('Материалы')).getByRole('row', { name: 'ЭЛ-0001 Кабель м Электрика — 50 Фото Изменить' })).toBeInTheDocument()
    expect(headers('Категории')).toEqual(['Категория', 'Префикс', 'Счёт', 'Материалов', ''])
    expect(within(table('Категории')).getByRole('row', { name: 'Электрика EL 1010 1 Изменить' })).toBeInTheDocument()
    expect(headers('Поставщики')).toEqual(['Поставщик', 'ИНН', ''])
    expect(within(table('Поставщики')).getByRole('row', { name: 'ООО Свет — Изменить' })).toBeInTheDocument()
  })

  it('артикулы: префикс категории заглавными, у материала пусто — артикул выдаст сервис', async () => {
    mock()
    const posted: Record<string, unknown>[] = []
    server.use(http.post('*/api/v2/accounting/:kind', async ({ request }) => {
      posted.push(await request.json() as Record<string, unknown>)
      return HttpResponse.json({ id: 9 })
    }))
    const user = userEvent.setup()
    render(<AccountingPage />)
    await user.click(await screen.findByRole('tab', { name: 'Справочник' }))
    await user.type(await screen.findByRole('textbox', { name: 'Категория' }), 'Сантехника')
    await user.type(screen.getByLabelText('Префикс'), 'сн-sn1')  // кириллица и знаки отбрасываются
    await user.click(within(screen.getByLabelText('Префикс').closest('form')!).getByRole('button', { name: 'Добавить' }))
    await waitFor(() => expect(posted).toEqual([{ name: 'Сантехника', prefix: 'SN1' }]))
    await user.type(screen.getAllByLabelText('Материал')[0], 'Кран')
    await user.selectOptions(screen.getByRole('combobox', { name: 'Категория' }), '1')
    await user.click(within(screen.getByLabelText('Артикул').closest('form')!).getByRole('button', { name: 'Добавить' }))
    await waitFor(() => expect(posted[1]).toMatchObject({ name: 'Кран', sku: null, category_id: 1 }))
  })

  const capturePut = () => {
    const put: { url: string; body: unknown }[] = []
    server.use(http.put('*/api/v2/accounting/:kind/:id', async ({ request }) => {
      put.push({ url: new URL(request.url).pathname, body: await request.json() })
      return HttpResponse.json({ id: 1 })
    }))
    return put
  }

  it('правка категории: название и префикс в диалоге, префикс — латиница заглавными', async () => {
    mock()
    const put = capturePut()
    const user = userEvent.setup()
    render(<AccountingPage />)
    await user.click(await screen.findByRole('tab', { name: 'Справочник' }))
    const categories = await screen.findByRole('table', { name: 'Категории' })
    await user.click(within(categories).getByRole('button', { name: 'Изменить' }))
    const dialog = await screen.findByRole('dialog')
    const prefix = within(dialog).getByLabelText('Префикс')
    expect(prefix).toHaveValue('EL')
    await user.clear(prefix)
    await user.type(prefix, 'сн-sn')
    await user.click(within(dialog).getByRole('button', { name: 'Сохранить' }))
    await waitFor(() => expect(put).toEqual([{ url: expect.stringMatching(/\/categories\/1$/),
      body: { name: 'Электрика', prefix: 'SN', account_code: '1010' } }]))
  })

  it('правка позиции: артикул вручную латиницей, скрытую можно вернуть в выбор', async () => {
    mock()
    server.use(http.get('*/api/v2/accounting/materials', () => HttpResponse.json([{ ...MATERIAL, is_active: false }])))
    const put = capturePut()
    const user = userEvent.setup()
    render(<AccountingPage />)
    await user.click(await screen.findByRole('tab', { name: 'Справочник' }))
    const materials = await screen.findByRole('table', { name: 'Материалы' })
    await user.click(within(materials).getByRole('button', { name: 'Изменить' }))
    const dialog = await screen.findByRole('dialog')
    const sku = within(dialog).getByLabelText('Артикул')
    await user.clear(sku)
    await user.type(sku, 'еl-0100')  // кириллическая «е» отбрасывается
    await user.click(within(dialog).getByLabelText(/Показывать в выборе/))
    await user.click(within(dialog).getByRole('button', { name: 'Сохранить' }))
    await waitFor(() => expect(put).toEqual([{ url: expect.stringMatching(/\/materials\/5$/), body: {
      name: 'Кабель', name_uz: null, unit: 'м', purchase_unit: 'м', purchase_factor: '1', category_id: 1, sku: 'L-0100',
      is_integer: false, min_stock: '50', is_active: true } }]))
  })

  it('карточка позиции: все поля, единицы — из справочника (скрытой «кг» в выборе нет)', async () => {
    mock()
    const put = capturePut()
    const user = userEvent.setup()
    render(<AccountingPage />)
    await user.click(await screen.findByRole('tab', { name: 'Справочник' }))
    await user.click(within(await screen.findByRole('table', { name: 'Материалы' })).getByRole('button', { name: 'Изменить' }))
    const dialog = await screen.findByRole('dialog')
    const purchaseUnit = within(dialog).getByLabelText('Единица закупки')
    expect(within(purchaseUnit).getAllByRole('option').map((o) => o.textContent)).toEqual(['м', 'шт', 'бухта'])
    await user.selectOptions(purchaseUnit, 'бухта')
    const factor = within(dialog).getByLabelText('Сколько «м» в единице закупки')
    await user.clear(factor)
    await user.type(factor, '100,5')
    await user.type(within(dialog).getByLabelText('Название по-узбекски'), 'Kabel')
    await user.clear(within(dialog).getByLabelText('Артикул'))  // кириллический «ЭЛ-0001» форма не пропускает; пусто — не меняется
    await user.click(within(dialog).getByRole('button', { name: 'Сохранить' }))
    await waitFor(() => expect(put[0]?.body).toMatchObject({ name_uz: 'Kabel', purchase_unit: 'бухта', purchase_factor: '100.5' }))
  })

  it('фото позиции: загрузка из карточки сразу, просмотр — и без права на справочник', async () => {
    mock()
    const uploads: string[] = []
    let photo: number | null = null
    server.use(
      http.get('*/api/v2/accounting/materials', () => HttpResponse.json([{ ...MATERIAL, photo_media_id: photo }])),
      http.post('*/api/v2/accounting/materials/5/photo', ({ request }) => {
        uploads.push(new URL(request.url).pathname)
        photo = 55
        return HttpResponse.json({ ...MATERIAL, photo_media_id: 55 })
      }),
      http.get('*/api/v2/accounting/materials/5/photo', () =>
        new HttpResponse(new Uint8Array([0x89, 0x50, 0x4e, 0x47]), { headers: { 'Content-Type': 'image/png' } })),
    )
    const user = userEvent.setup()
    const { unmount } = render(<AccountingPage />)
    await user.click(await screen.findByRole('tab', { name: 'Справочник' }))
    await user.click(within(await screen.findByRole('table', { name: 'Материалы' })).getByRole('button', { name: 'Изменить' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('Фото нет')).toBeInTheDocument()
    fireEvent.change(within(dialog).getByTestId('material-photo'),
      { target: { files: [new File(['x'], 'p.jpg', { type: 'image/jpeg' })] } })
    expect(await within(dialog).findByRole('img', { name: 'Кабель' })).toHaveAttribute('src', expect.stringMatching(/^data:/))
    expect(uploads).toHaveLength(1)
    unmount()

    as('director')
    render(<AccountingPage />)
    fireEvent.click(await screen.findByRole('tab', { name: 'Справочник' }))
    const materials = await screen.findByRole('table', { name: 'Материалы' })
    await user.click(await within(materials).findByRole('button', { name: 'Фото' }))
    expect(await within(await screen.findByRole('dialog')).findByRole('img', { name: 'Кабель' })).toBeInTheDocument()
  })

  it('кладовщик добавляет фото позиции без права на справочник', async () => {
    as('storekeeper')
    mock()
    const uploads: string[] = []
    server.use(http.post('*/api/v2/accounting/materials/5/photo', ({ request }) => {
      uploads.push(new URL(request.url).pathname)
      return HttpResponse.json({ ...MATERIAL, photo_media_id: 55 })
    }))
    const user = userEvent.setup()
    render(<AccountingPage />)
    await user.click(await screen.findByRole('tab', { name: 'Справочник' }))
    const materials = await screen.findByRole('table', { name: 'Материалы' })
    expect(within(materials).queryByRole('button', { name: 'Изменить' })).toBeNull()
    await user.click(within(materials).getByRole('button', { name: 'Фото' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.change(within(dialog).getByTestId('material-photo'),
      { target: { files: [new File(['x'], 'p.jpg', { type: 'image/jpeg' })] } })
    await waitFor(() => expect(uploads).toHaveLength(1))
  })

  it('справочник единиц: добавление и переименование', async () => {
    mock()
    const put = capturePut()
    const posted: unknown[] = []
    server.use(http.post('*/api/v2/accounting/units', async ({ request }) => {
      posted.push(await request.json())
      return HttpResponse.json({ id: 9 })
    }))
    const user = userEvent.setup()
    render(<AccountingPage />)
    await user.click(await screen.findByRole('tab', { name: 'Справочник' }))
    const units = await screen.findByRole('table', { name: 'Единицы измерения' })
    expect(within(units).getByRole('row', { name: 'м m Изменить' })).toBeInTheDocument()
    const form = within(units.closest('section')!)
    await user.type(form.getByRole('textbox', { name: 'Единица' }), 'компл')
    await user.click(form.getByRole('button', { name: 'Добавить' }))
    await waitFor(() => expect(posted).toEqual([{ name: 'компл' }]))
    await user.click(within(within(units).getByRole('row', { name: /^шт/ })).getByRole('button', { name: 'Изменить' }))
    const dialog = await screen.findByRole('dialog')
    const name = within(dialog).getByLabelText('Единица')
    await user.clear(name)
    await user.type(name, 'шт.')
    await user.click(within(dialog).getByRole('button', { name: 'Сохранить' }))
    await waitFor(() => expect(put).toEqual([{ url: expect.stringMatching(/\/units\/2$/),
      body: { name: 'шт.', name_uz: null, is_active: true } }]))
  })

  it('без права на справочник кнопки «Изменить» нет', async () => {
    as('director')
    mock()
    render(<AccountingPage />)
    fireEvent.click(await screen.findByRole('tab', { name: 'Справочник' }))
    await screen.findByRole('table', { name: 'Материалы' })
    expect(screen.queryByRole('button', { name: 'Изменить' })).toBeNull()
  })

  it('удаление записей: кнопки справочника — только с правом; «Документы» — с правом удаления или переноса даты', async () => {
    as('storekeeper')  // ни удаления, ни переноса даты
    mock()
    const { unmount } = render(<AccountingPage />)
    await screen.findByRole('tab', { name: 'Склад' })
    expect(screen.queryByRole('tab', { name: 'Документы' })).toBeNull()
    unmount()
    as('material_accountant')  // перенос даты прихода есть, удаления нет
    render(<AccountingPage />)
    expect(await screen.findByRole('tab', { name: 'Документы' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('tab', { name: 'Справочник' }))
    await screen.findByRole('table', { name: 'Материалы' })
    expect(screen.queryByRole('button', { name: /Удалить/ })).toBeNull()
  })

  it('суперадмин удаляет запись справочника после подтверждения; скрытые помечены', async () => {
    useAuthStore.setState({
      user: { id: 1, roles: ['material_accountant'], actions: [...actionsFor(['material_accountant']), 'accounting.records.delete'] },
      isAuthenticated: true, hydrating: false,
    })
    mock()
    const deleted: string[] = []
    server.use(
      http.get('*/api/v2/accounting/materials', () => HttpResponse.json([MATERIAL, { ...MATERIAL, id: 6, name: 'Старый кран', is_active: false }])),
      http.delete('*/api/v2/accounting/:kind/:id', ({ params }) => {
        deleted.push(`${params.kind}/${params.id}`)
        return HttpResponse.json({ result: 'deleted' })
      }),
    )
    const user = userEvent.setup()
    render(<AccountingPage />)
    const movements = await screen.findByRole('tablist', { name: 'Приход и расход' })
    expect(within(movements).getByRole('tab', { name: 'Документы' })).toBeInTheDocument()
    await user.click(screen.getByRole('tab', { name: 'Справочник' }))
    const materials = await screen.findByRole('table', { name: 'Материалы' })
    expect(within(materials).getByText(/скрыт/)).toBeInTheDocument()
    await user.click(within(within(materials).getByRole('row', { name: /^ЭЛ-0001 Кабель/ })).getByRole('button', { name: 'Удалить' }))
    await user.click(await screen.findByRole('button', { name: 'Удалить запись' }))
    await waitFor(() => expect(deleted).toEqual(['materials/5']))
  })

  it('режим подготовки — вкладки «Приход» нет', async () => {
    mock('prepare')
    render(<AccountingPage />)
    expect(await screen.findByText(/Режим подготовки/)).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: 'Приход' })).toBeNull()
    expect(screen.queryByRole('tab', { name: 'Разбор' })).toBeNull()
  })

  it('разбор «нет в справочнике»: сопоставить с материалом и «из старых запасов»', async () => {
    mock()
    const posted: { id: string; body: unknown }[] = []
    server.use(
      http.get('*/api/v2/accounting/unresolved', () => HttpResponse.json([
        { line_id: 'a1', request_number: '261210-001', name: 'Хомут', qty: '4.000', executed_at: null, address: null }])),
      http.post('*/api/v2/accounting/unresolved/:id', async ({ params, request }) => {
        posted.push({ id: String(params.id), body: await request.json() })
        return HttpResponse.json({ line_id: 'a1', state: 'posted' })
      }),
    )
    const user = userEvent.setup()
    render(<AccountingPage />)
    await user.click(await screen.findByRole('tab', { name: 'Разбор' }))
    expect(await screen.findByText(/«Хомут» — 4/)).toBeInTheDocument()
    const write = screen.getByRole('button', { name: 'Списать' })
    expect(write).toBeDisabled() // без материала не списать
    await user.selectOptions(screen.getByLabelText('Материал'), '5')
    await user.click(write)
    await user.click(screen.getByRole('button', { name: 'Из старых запасов' }))
    await waitFor(() => expect(posted).toHaveLength(2))
    expect(posted[0]).toMatchObject({ id: 'a1', body: { outcome: 'material', material_id: 5, qty: '4' } })
    expect(posted[1].body).toMatchObject({ outcome: 'old_stock' })
  })

  it('обрезки: списать в отходы с поправкой количества', async () => {
    mock()
    const posted: { id: string; body: unknown }[] = []
    server.use(
      http.get('*/api/v2/accounting/waste', () => HttpResponse.json([{ line_id: 'w1', request_number: '261210-001',
        name: 'Кабель', unit: 'м', qty: '0.700', photo_media_id: 55, address: null }])),
      http.post('*/api/v2/accounting/waste/:id', async ({ params, request }) => {
        posted.push({ id: String(params.id), body: await request.json() })
        return HttpResponse.json({ line_id: 'w1', state: 'waste_posted' })
      }),
    )
    const user = userEvent.setup()
    render(<AccountingPage />)
    await user.click(await screen.findByRole('tab', { name: 'Обрезки' }))
    expect(await screen.findByText(/Кабель — 0.7 м/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Фото обрезка' })).toBeInTheDocument()
    const qty = screen.getByLabelText('Количество')
    await user.clear(qty)
    await user.type(qty, '0,5')
    await user.click(screen.getByRole('button', { name: 'Списать в отходы' }))
    await waitFor(() => expect(posted).toHaveLength(1))
    expect(posted[0]).toMatchObject({ id: 'w1', body: { decision: 'confirm', qty: '0.5' } })
  })

  it('списание без заявки: ключ формы и дата не раньше сегодня без права «задним числом»', async () => {
    as('engineer')
    mock()
    const bodies: Record<string, unknown>[] = []
    server.use(http.post('*/api/v2/accounting/issues/object', async ({ request }) => {
      bodies.push(await request.json() as Record<string, unknown>)
      return HttpResponse.json({ issues: [] })
    }))
    const user = userEvent.setup()
    render(<AccountingPage />)
    await user.click(await screen.findByRole('tab', { name: 'Без заявки' }))
    const date = screen.getByLabelText('Дата списания')
    expect(date).toHaveAttribute('min', date.getAttribute('max'))
    expect(screen.queryByLabelText('Почему нет фото')).toBeNull()
    await user.type(screen.getByLabelText('Причина списания'), 'лампы в холле')
    await user.selectOptions(screen.getByLabelText('Материал'), '5')
    await user.type(screen.getByLabelText('Количество'), '2,5')
    const submit = screen.getByRole('button', { name: 'Списать' })
    expect(submit).toBeDisabled() // без фото не списать
    fireEvent.change(screen.getByTestId('object-issue-photo'),
      { target: { files: [new File(['x'], 'p.jpg', { type: 'image/jpeg' })] } })
    await waitFor(() => expect(submit).toBeEnabled())
    await user.click(submit)
    await waitFor(() => expect(bodies).toHaveLength(1))
    expect(bodies[0]).toMatchObject({ object_kind: 'general', photo_media_ids: [77], lines: [{ material_id: 5, qty: '2.5' }] })
    expect(bodies[0].client_key).toMatch(/^[0-9a-f-]{36}$/)
  })
})

describe('Материалы в карточке заявки', () => {
  beforeEach(() => {
    vi.stubEnv('VITE_ACCOUNTING_ENABLED', 'true')
    server.use(
      http.get('*/api/v2/requests/261210-001/materials', () => HttpResponse.json([
        { line_id: 'l1', material_id: 5, material_name: 'Кабель', unit: 'м', qty: '2.000', state: 'posted' }])),
      http.get('*/api/v2/requests/261210-001/cost-bearer', () => HttpResponse.json({ cost_bearer: 'uk' })),
      http.get('*/api/v2/accounting/requests/261210-001/issues', () => HttpResponse.json([
        { id: 9, doc_type: 'request', op_date: '2026-12-10', material_id: 5, material_name: 'Кабель', unit: 'м',
          qty: '2.000', total_cost: '300.00', reversal_of_issue_id: null }])),
    )
  })

  it('менеджер видит себестоимость, сторно и «за чей счёт»', async () => {
    as('manager')
    render(<RequestAccountingBlock requestNumber="261210-001" />)
    expect(await screen.findByText(/· 300/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'сторно' })).toBeInTheDocument()
    expect(await screen.findByText('За чей счёт:')).toBeInTheDocument()
  })

  it('исполнитель видит материалы без цен', async () => {
    as('executor')
    render(<RequestAccountingBlock requestNumber="261210-001" />)
    expect(await screen.findByText(/Кабель — 2 м/)).toBeInTheDocument()
    expect(screen.queryByText(/300/)).toBeNull()
    expect(screen.queryByRole('button', { name: 'сторно' })).toBeNull()
  })
})
