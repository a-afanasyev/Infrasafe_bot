import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { render, screen, waitFor, within } from '../../test/test-utils'
import { server } from '../../test/msw/server'
import { apiClient } from '../../api/client'
import RequestDetailModal from './RequestDetailModal'

// Гейты карточки — действия (useCan). Две группы, как и раньше:
//  * менеджерские (правка полей, переназначение) — mockHasRole, задаётся per test;
//  * склад и загрузчик фото (RequestMaterialsBlock, фотоотчёт) — mockHasAnyRole,
//    по умолчанию false (beforeEach), включается точечно в тестах фотоотчёта.
const MANAGER_ACTIONS = new Set(['requests.manage', 'management.decide'])
const mockHasRole = vi.fn()
const mockHasAnyRole = vi.fn()
vi.mock('../../hooks/useCan', () => ({
  useCan: (action: string) => (MANAGER_ACTIONS.has(action) ? mockHasRole(action) : mockHasAnyRole(action)),
}))

function noop() {}

function makeRequest(over: Record<string, unknown> = {}) {
  return {
    request_number: '260101-001',
    status: 'В работе',          // active (non-terminal) by default
    category: 'electricity',
    urgency: 'high',
    source: 'web',
    description: 'desc',
    address: 'addr',
    apartment_id: null,
    executor_id: null,
    executor_name: null,
    created_at: '2026-01-01T12:00:00Z',
    updated_at: null,
    manager_confirmed: false,
    ...over,
  }
}

function mockEndpoints(req: Record<string, unknown>) {
  server.use(
    http.get('*/api/v2/requests/:number/comments', () => HttpResponse.json([])),
    http.get('*/api/v2/requests/:number', () => HttpResponse.json(req)),
  )
}

async function renderModal(req: Record<string, unknown>) {
  mockEndpoints(req)
  render(<RequestDetailModal requestNumber={String(req.request_number)} onClose={noop} />)
  // Wait until the request data loaded (urgency badge text appears).
  await waitFor(() => expect(screen.getByText('Срочная')).toBeInTheDocument())
}

beforeEach(() => {
  mockHasRole.mockReset()
  mockHasAnyRole.mockReset()
  mockHasAnyRole.mockReturnValue(false)
})

describe('RequestDetailModal — от кого заявка', () => {
  it('в шапке видно, что заявка от сотрудника', async () => {
    mockHasRole.mockReturnValue(true)
    await renderModal(makeRequest({ source: 'inspector', author_kind: 'staff' }))
    expect(screen.getByText('От сотрудника')).toBeInTheDocument()
  })
})

describe('RequestDetailModal — manager urgency editor gating (TASK 17)', () => {
  it('manager + active status → urgency is an editable dropdown trigger', async () => {
    mockHasRole.mockReturnValue(true) // manager
    await renderModal(makeRequest({ urgency: 'high', status: 'В работе' }))
    // The editable variant renders a <button> trigger (DropdownMenu); badge-only is a <span>.
    expect(screen.getByRole('button', { name: /Срочная/ })).toBeInTheDocument()
  })

  it('non-manager → urgency is badge only (no dropdown)', async () => {
    mockHasRole.mockReturnValue(false) // executor/applicant
    await renderModal(makeRequest({ urgency: 'high', status: 'В работе' }))
    expect(screen.queryByRole('button', { name: /Срочная/ })).not.toBeInTheDocument()
    expect(screen.getByText('Срочная')).toBeInTheDocument()
  })

  it('manager + terminal status (Принято) → urgency badge only, frozen', async () => {
    mockHasRole.mockReturnValue(true)
    await renderModal(makeRequest({ urgency: 'high', status: 'Принято' }))
    expect(screen.queryByRole('button', { name: /Срочная/ })).not.toBeInTheDocument()
    expect(screen.getByText('Срочная')).toBeInTheDocument()
  })

  it('manager + terminal status (Отменена) → urgency badge only, frozen', async () => {
    mockHasRole.mockReturnValue(true)
    await renderModal(makeRequest({ urgency: 'high', status: 'Отменена' }))
    expect(screen.queryByRole('button', { name: /Срочная/ })).not.toBeInTheDocument()
  })

  it('dual-read: legacy-russian stored urgency still renders + stays editable for manager', async () => {
    mockHasRole.mockReturnValue(true)
    await renderModal(makeRequest({ urgency: 'Срочная', status: 'В работе' }))
    // tUrgency('Срочная') → 'Срочная' via dual-read; editable trigger present.
    expect(screen.getByRole('button', { name: /Срочная/ })).toBeInTheDocument()
  })
})

describe('RequestDetailModal — «Вернуть в работу» у отменённой заявки (только суперадмин)', () => {
  it('суперадмин видит кнопку у отменённой заявки', async () => {
    mockHasRole.mockReturnValue(true)
    mockHasAnyRole.mockImplementation((action: string) => action === 'requests.restore_cancelled')
    await renderModal(makeRequest({ status: 'Отменена' }))
    expect(screen.getByRole('button', { name: 'Вернуть в работу' })).toBeInTheDocument()
  })

  it('обычный менеджер кнопки не видит', async () => {
    mockHasRole.mockReturnValue(true)
    await renderModal(makeRequest({ status: 'Отменена' }))
    expect(screen.queryByRole('button', { name: 'Вернуть в работу' })).not.toBeInTheDocument()
  })

  it('у неотменённой заявки кнопки нет даже у суперадмина', async () => {
    mockHasRole.mockReturnValue(true)
    mockHasAnyRole.mockImplementation((action: string) => action === 'requests.restore_cancelled')
    await renderModal(makeRequest({ status: 'Принято' }))
    expect(screen.queryByRole('button', { name: 'Вернуть в работу' })).not.toBeInTheDocument()
  })
})

describe('RequestDetailModal — status dropdown «В работе» executor gating (FE-129)', () => {
  // Bug: выбор «В работе» из статус-дропдауна для заявки из «Закуп» без
  // исполнителя открывал модалку выбора исполнителя и слал executor_id →
  // backend 422 «manager_purchase_done: unexpected field 'executor_id'».
  // Модалка назначения нужна только при взятии из «Новая».
  async function selectStatus(req: Record<string, unknown>, target: string) {
    mockHasRole.mockReturnValue(true)
    let patchBody: unknown = null
    server.use(
      http.get('*/api/v2/requests/:number/comments', () => HttpResponse.json([])),
      http.get('*/api/v2/requests/:number', () => HttpResponse.json(req)),
      http.patch('*/api/v2/requests/:number', async ({ request }) => {
        patchBody = await request.json()
        return HttpResponse.json({ ...req, status: target })
      }),
    )
    render(<RequestDetailModal requestNumber={String(req.request_number)} onClose={noop} />)
    await waitFor(() => expect(screen.getByText('Срочная')).toBeInTheDocument())
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: new RegExp(String(req.status)) }))
    await user.click(await screen.findByRole('menuitem', { name: new RegExp(target) }))
    return () => patchBody
  }

  it('«Закуп» → «В работе» without executor: commits directly, no executor modal, no executor_id', async () => {
    const getBody = await selectStatus(
      makeRequest({ status: 'Закуп', executor_id: null, urgency: 'high' }),
      'В работе',
    )
    await waitFor(() => expect(getBody()).toEqual({ status: 'В работе' }))
    expect(screen.queryByText('Назначить исполнителя')).not.toBeInTheDocument()
  })

  it('«Новая» → «В работе» without executor: opens the executor modal (no direct PATCH)', async () => {
    const getBody = await selectStatus(
      makeRequest({ status: 'Новая', executor_id: null, urgency: 'high' }),
      'В работе',
    )
    expect(await screen.findByText('Назначить исполнителя')).toBeInTheDocument()
    expect(getBody()).toBeNull()
  })
})

describe('RequestDetailModal — фотоотчёт: загрузка менеджером + группировка', () => {
  // Минимальный JPEG-префикс: MediaThumb конвертирует blob в data: URL через
  // FileReader — телу достаточно быть валидным Blob'ом.
  const jpegBytes = new Uint8Array([0xff, 0xd8, 0xff])

  function mockMediaEndpoints(items: Array<Record<string, unknown>>) {
    server.use(
      http.get('*/api/v2/media/request/:number', () => HttpResponse.json(items)),
      http.get('*/api/v2/media/:id/file', () =>
        new HttpResponse(jpegBytes, { headers: { 'Content-Type': 'image/jpeg' } })),
      // RequestMaterialsBlock активируется тем же моком (группа склада/фото).
      http.get('*/api/v2/materials/by-request/:number', () =>
        HttpResponse.json({ items: [], total_cost: 0 })),
    )
  }

  it('менеджер: секция «Фотоотчёт» с кнопкой добавления; категории разведены по секциям', async () => {
    mockHasRole.mockReturnValue(true)
    mockHasAnyRole.mockReturnValue(true)
    mockMediaEndpoints([
      { id: 1, file_type: 'photo', mime_type: 'image/jpeg', category: 'request_photo' },
      { id: 2, file_type: 'photo', mime_type: 'image/jpeg', category: 'completion_photo' },
    ])
    await renderModal(makeRequest({}))
    expect(await screen.findByText('Фото')).toBeInTheDocument()
    expect(screen.getByText('Фотоотчёт')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Добавить фото работ' })).toBeInTheDocument()
  })

  // Ревью медиасервиса 2026-09-28: сбой media-service прокси отдаёт ошибкой,
  // а не пустым списком — дашборд показывает её, а не молча «фото нет».
  it('сбой списка медиа: видна ошибка, даже без права загрузки', async () => {
    mockHasRole.mockReturnValue(false)
    mockHasAnyRole.mockReturnValue(false)
    server.use(
      http.get('*/api/v2/media/request/:number', () => new HttpResponse(null, { status: 502 })),
      http.get('*/api/v2/materials/by-request/:number', () =>
        HttpResponse.json({ items: [], total_cost: 0 })),
    )
    await renderModal(makeRequest({}))
    expect(await screen.findByText('Не удалось загрузить фото — попробуйте позже')).toBeInTheDocument()
  })

  it('не-менеджер без медиа: раздела и кнопки нет', async () => {
    mockHasRole.mockReturnValue(false)
    mockHasAnyRole.mockReturnValue(false)
    mockMediaEndpoints([])
    await renderModal(makeRequest({}))
    expect(screen.queryByText('Фотоотчёт')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Добавить фото работ' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Добавить фото заявки' })).not.toBeInTheDocument()
  })

  // Фото заявки (фото проблемы): заявка оформлена по телефону, житель прислал
  // фото в мессенджер — менеджер прикладывает их к заявке из дашборда.
  it('менеджер без медиа: секция «Фото» с кнопкой добавления фото заявки видна', async () => {
    mockHasRole.mockReturnValue(true)
    mockHasAnyRole.mockReturnValue(true)
    mockMediaEndpoints([])
    await renderModal(makeRequest({}))
    expect(await screen.findByText('Фото')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Добавить фото заявки' })).toBeInTheDocument()
    expect(screen.getByTestId('request-upload-input')).toBeInTheDocument()
  })

  it('загрузка фото заявки шлёт category=request_photo, видео — request_video', async () => {
    mockHasRole.mockReturnValue(true)
    mockHasAnyRole.mockReturnValue(true)
    let listCalls = 0
    mockMediaEndpoints([])
    server.use(http.get('*/api/v2/media/request/:number', () => { listCalls += 1; return HttpResponse.json([]) }))
    const postSpy = vi.spyOn(apiClient, 'post').mockResolvedValue({ data: { id: 11 } } as never)
    try {
      await renderModal(makeRequest({}))
      await waitFor(() => expect(listCalls).toBeGreaterThan(0))
      const callsBeforeUpload = listCalls

      const input = screen.getByTestId('request-upload-input')
      await userEvent.upload(input, [
        new File([jpegBytes], 'leak.jpg', { type: 'image/jpeg' }),
        new File([new Uint8Array([0, 0, 0, 0x18])], 'leak.mp4', { type: 'video/mp4' }),
      ])

      await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(2))
      const forms = postSpy.mock.calls.map((c) => c[1] as FormData)
      expect(postSpy.mock.calls.every((c) => c[0] === '/api/v2/media/upload')).toBe(true)
      expect(forms.map((f) => f.get('category'))).toEqual(['request_photo', 'request_video'])
      expect(forms.every((f) => f.get('request_number') === '260101-001')).toBe(true)
      await waitFor(() => expect(listCalls).toBeGreaterThan(callsBeforeUpload))
    } finally {
      postSpy.mockRestore()
    }
  })

  it('выбор файла шлёт FormData с category=completion_photo и инвалидирует список', async () => {
    mockHasRole.mockReturnValue(true)
    mockHasAnyRole.mockReturnValue(true)
    let listCalls = 0
    mockMediaEndpoints([])
    server.use(
      http.get('*/api/v2/media/request/:number', () => {
        listCalls += 1
        return HttpResponse.json([])
      }),
    )
    // Не msw: парсинг multipart-тела (request.formData) падает на CI-ноде
    // (undici AssertionError на jsdom-File). Шпион на apiClient.post видит
    // исходный FormData без сериализации — стабильно на любой ноде.
    const postSpy = vi.spyOn(apiClient, 'post').mockResolvedValue({ data: { id: 10 } } as never)
    try {
      await renderModal(makeRequest({}))
      await waitFor(() => expect(listCalls).toBeGreaterThan(0))
      const callsBeforeUpload = listCalls

      const input = screen.getByTestId('completion-upload-input')
      const file = new File([jpegBytes], 'work.jpg', { type: 'image/jpeg' })
      await userEvent.upload(input, file)

      await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(1))
      const [url, form] = postSpy.mock.calls[0] as [string, FormData]
      expect(url).toBe('/api/v2/media/upload')
      expect(form.get('category')).toBe('completion_photo')
      expect(form.get('request_number')).toBe('260101-001')
      expect((form.get('file') as File).name).toBe('work.jpg')
      // Успешная загрузка инвалидирует ['request-media', number] → refetch.
      await waitFor(() => expect(listCalls).toBeGreaterThan(callsBeforeUpload))
    } finally {
      postSpy.mockRestore()
    }
  })
})

describe('RequestDetailModal — FE-07 per-request state reset', () => {
  it('clears the manager-note field when a different request opens (render-time reset, no remount)', async () => {
    mockHasRole.mockReturnValue(true)
    server.use(
      http.get('*/api/v2/requests/:number/comments', () => HttpResponse.json([])),
      http.get('*/api/v2/requests/:number', ({ params }) =>
        HttpResponse.json(makeRequest({ request_number: params.number, status: 'В работе' }))),
    )
    const { rerender } = render(
      <RequestDetailModal requestNumber="260101-001" onClose={noop} />,
    )
    await waitFor(() => expect(screen.getByText('Срочная')).toBeInTheDocument())

    const note = screen.getByPlaceholderText('Добавить заметку...')
    await userEvent.type(note, 'черновик')
    expect(note).toHaveValue('черновик')

    // Switch to a different request — state must reset without a key-remount.
    rerender(<RequestDetailModal requestNumber="260101-002" onClose={noop} />)
    await waitFor(() =>
      expect(screen.getByPlaceholderText('Добавить заметку...')).toHaveValue(''),
    )
  })
})

// ──────────────────────────────────────────────────────────────────────────
// Смена исполнителя из карточки
// ──────────────────────────────────────────────────────────────────────────
//
// До этого исполнитель в карточке был read-only текстом, и сменить его можно
// было только «от сотрудника» (Сотрудники → «Назначить заявку»). Статусы —
// те же, что пускает канон MANAGER_ASSIGN.

describe('смена исполнителя из карточки', () => {
  it('менеджер видит «Сменить» рядом с исполнителем в «В работе»', async () => {
    mockHasRole.mockReturnValue(true)
    await renderModal(makeRequest({
      status: 'В работе', executor_id: 5, executor_name: 'Иван Иванов',
    }))

    expect(screen.getByRole('button', { name: 'Сменить' })).toBeInTheDocument()
  })

  it('без исполнителя предлагает «Назначить», а не «Сменить»', async () => {
    mockHasRole.mockReturnValue(true)
    await renderModal(makeRequest({
      status: 'Новая', executor_id: null, executor_name: null,
    }))

    expect(screen.getByRole('button', { name: 'Назначить' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Сменить' })).not.toBeInTheDocument()
  })

  // ИИ-менеджер уводит заявку в «Уточнение» из «Новой» без исполнителя — без
  // «Назначить» оттуда заявка была в тупике (канон теперь пускает MANAGER_ASSIGN).
  it('в «Уточнении» без исполнителя предлагает «Назначить»', async () => {
    mockHasRole.mockReturnValue(true)
    await renderModal(makeRequest({
      status: 'Уточнение', executor_id: null, executor_name: null,
    }))

    expect(screen.getByRole('button', { name: 'Назначить' })).toBeInTheDocument()
  })

  it.each(['Закуп', 'Выполнена', 'Исполнено', 'Отменена'])(
    'в статусе %s контрола нет — канон оттуда не пускает',
    async (status) => {
      mockHasRole.mockReturnValue(true)
      await renderModal(makeRequest({
        status, executor_id: 5, executor_name: 'Иван Иванов',
      }))

      expect(screen.queryByRole('button', { name: 'Сменить' })).not.toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Назначить' })).not.toBeInTheDocument()
    })

  it('не-менеджеру контрол не показывается', async () => {
    mockHasRole.mockReturnValue(false)
    await renderModal(makeRequest({
      status: 'В работе', executor_id: 5, executor_name: 'Иван Иванов',
    }))

    expect(screen.queryByRole('button', { name: 'Сменить' })).not.toBeInTheDocument()
    // сам исполнитель при этом виден
    expect(screen.getByText('Иван Иванов')).toBeInTheDocument()
  })
})


describe('RequestDetailModal — смена категории менеджером', () => {
  function categoryResponse(over: Record<string, unknown> = {}) {
    return {
      request: makeRequest({ category: 'plumbing' }),
      no_op: false,
      old_category: 'electricity',
      new_category: 'plumbing',
      specialization_changed: true,
      old_specialization: 'electrician',
      new_specialization: 'plumber',
      redispatched: false,
      executor_id: null,
      executor_name: null,
      executor_spec_mismatch: false,
      can_reassign: true,
      ...over,
    }
  }

  it('менеджер + активный статус → заголовок-категория это dropdown-кнопка', async () => {
    mockHasRole.mockReturnValue(true)
    await renderModal(makeRequest({ category: 'electricity', status: 'Новая' }))
    expect(screen.getByRole('button', { name: /Электрика/ })).toBeInTheDocument()
  })

  it('не-менеджер → категория только текстом', async () => {
    mockHasRole.mockReturnValue(false)
    await renderModal(makeRequest({ category: 'electricity', status: 'Новая' }))
    expect(screen.queryByRole('button', { name: /Электрика/ })).not.toBeInTheDocument()
    expect(screen.getByText('Электрика')).toBeInTheDocument()
  })

  it.each(['Принято', 'Отменена'])('терминальный статус %s → без dropdown', async (status) => {
    mockHasRole.mockReturnValue(true)
    await renderModal(makeRequest({ category: 'electricity', status }))
    expect(screen.queryByRole('button', { name: /Электрика/ })).not.toBeInTheDocument()
  })

  it('выбор другой категории → PATCH …/category с канон-ключом', async () => {
    mockHasRole.mockReturnValue(true)
    const patch = vi.spyOn(apiClient, 'patch').mockResolvedValue({ data: categoryResponse() })
    await renderModal(makeRequest({ category: 'electricity', status: 'Новая' }))

    await userEvent.click(screen.getByRole('button', { name: /Электрика/ }))
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Сантехника' }))

    await waitFor(() => expect(patch).toHaveBeenCalledWith(
      '/api/v2/requests/260101-001/category', { category: 'plumbing' }))
    patch.mockRestore()
  })

  it('выбор той же категории → запрос не уходит', async () => {
    mockHasRole.mockReturnValue(true)
    const patch = vi.spyOn(apiClient, 'patch').mockResolvedValue({ data: categoryResponse() })
    await renderModal(makeRequest({ category: 'electricity', status: 'Новая' }))

    await userEvent.click(screen.getByRole('button', { name: /Электрика/ }))
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Электрика' }))

    expect(patch).not.toHaveBeenCalled()
    patch.mockRestore()
  })

  it('несоответствие специализации в «В работе» → баннер и кнопка переназначения', async () => {
    mockHasRole.mockReturnValue(true)
    const patch = vi.spyOn(apiClient, 'patch').mockResolvedValue({
      data: categoryResponse({
        request: makeRequest({ category: 'plumbing', status: 'В работе', executor_id: 5, executor_name: 'Иван Иванов' }),
        executor_id: 5, executor_name: 'Иван Иванов',
        executor_spec_mismatch: true, can_reassign: true,
      }),
    })
    await renderModal(makeRequest({
      category: 'electricity', status: 'В работе', executor_id: 5, executor_name: 'Иван Иванов',
    }))

    await userEvent.click(screen.getByRole('button', { name: /Электрика/ }))
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Сантехника' }))

    const banner = await screen.findByRole('alert')
    expect(banner).toHaveTextContent('Специализация текущего исполнителя не соответствует новой категории')
    expect(within(banner).getByRole('button', { name: 'Переназначить' })).toBeInTheDocument()
    patch.mockRestore()
  })

  it('несоответствие в «Закуп» → баннер без кнопки (канон не пускает переназначение)', async () => {
    mockHasRole.mockReturnValue(true)
    const patch = vi.spyOn(apiClient, 'patch').mockResolvedValue({
      data: categoryResponse({
        request: makeRequest({ category: 'plumbing', status: 'Закуп', executor_id: 5, executor_name: 'Иван Иванов' }),
        executor_id: 5, executor_name: 'Иван Иванов',
        executor_spec_mismatch: true, can_reassign: false,
      }),
    })
    await renderModal(makeRequest({
      category: 'electricity', status: 'Закуп', executor_id: 5, executor_name: 'Иван Иванов',
    }))

    await userEvent.click(screen.getByRole('button', { name: /Электрика/ }))
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Сантехника' }))

    const banner = await screen.findByRole('alert')
    expect(within(banner).queryByRole('button', { name: 'Переназначить' })).not.toBeInTheDocument()
    patch.mockRestore()
  })
})

// ──────────────────────────────────────────────────────────────────────────
// Ревью 2026-09-03: жизнь баннера после смены категории
// ──────────────────────────────────────────────────────────────────────────
//
// Live-QA на dev: после успешного переназначения на сантехника баннер
// «специализация не соответствует» продолжал висеть; при повторном выборе
// (no_op) — тоже. И тихая потеря группы: диспетч выключен → заявка осталась
// «Новая» без группы, а менеджер видел только «Категория изменена».

describe('RequestDetailModal — баннер после смены категории', () => {
  const PLUMBER = {
    id: 7, first_name: 'Пётр', last_name: 'Петров', phone: null,
    specialization: ['plumber'], active_shift_id: null,
    verification_status: 'verified', status: 'approved', roles: ['executor'],
  }

  function response(over: Record<string, unknown> = {}) {
    return {
      request: makeRequest({ category: 'plumbing', status: 'В работе', executor_id: 5, executor_name: 'Иван Иванов' }),
      no_op: false,
      old_category: 'electricity',
      new_category: 'plumbing',
      specialization_changed: true,
      old_specialization: 'electrician',
      new_specialization: 'plumber',
      redispatched: false,
      dispatch_kind: null,
      executor_id: 5,
      executor_name: 'Иван Иванов',
      executor_spec_mismatch: true,
      can_reassign: true,
      ...over,
    }
  }

  async function changeTo(name: string) {
    await userEvent.click(screen.getByRole('button', { name: /Электрика/ }))
    await userEvent.click(await screen.findByRole('menuitem', { name }))
  }

  it('после успешного переназначения баннер несоответствия гаснет', async () => {
    mockHasRole.mockReturnValue(true)
    server.use(http.get('*/api/v2/shifts/employees', () => HttpResponse.json([PLUMBER])))
    const spy = vi.spyOn(apiClient, 'patch').mockImplementation(((url: string) =>
      Promise.resolve({
        data: url.endsWith('/category')
          ? response()
          : makeRequest({ category: 'plumbing', status: 'В работе', executor_id: 7, executor_name: 'Пётр Петров' }),
      })) as never)
    await renderModal(makeRequest({
      category: 'electricity', status: 'В работе', executor_id: 5, executor_name: 'Иван Иванов',
    }))

    await changeTo('Сантехника')
    const banner = await screen.findByRole('alert')
    await userEvent.click(within(banner).getByRole('button', { name: 'Переназначить' }))

    await userEvent.click(await screen.findByText('Пётр Петров'))
    const dialog = screen.getByRole('dialog', { name: 'Сменить исполнителя' })
    await userEvent.click(within(dialog).getByRole('button', { name: 'Переназначить' }))

    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
    spy.mockRestore()
  })

  it('повторный выбор → no_op → баннер гаснет', async () => {
    mockHasRole.mockReturnValue(true)
    const spy = vi.spyOn(apiClient, 'patch')
      .mockResolvedValueOnce({ data: response() })
      .mockResolvedValueOnce({ data: response({ no_op: true, executor_spec_mismatch: false }) })
    await renderModal(makeRequest({
      category: 'electricity', status: 'В работе', executor_id: 5, executor_name: 'Иван Иванов',
    }))

    await changeTo('Сантехника')
    await screen.findByRole('alert')
    // GET карточки в тесте отдаёт прежнюю «Электрика» → повторный выбор снова уходит на сервер
    await changeTo('Сантехника')

    await waitFor(() => expect(
      spy.mock.calls.filter(c => String(c[0]).endsWith('/category')).length,
    ).toBeGreaterThanOrEqual(2))
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
    spy.mockRestore()
  })

  it('диспетч выключен → баннер «осталась без группы» с кнопкой «Назначить»', async () => {
    mockHasRole.mockReturnValue(true)
    const spy = vi.spyOn(apiClient, 'patch').mockResolvedValue({
      data: response({
        request: makeRequest({ category: 'plumbing', status: 'Новая', executor_id: null, executor_name: null }),
        dispatch_kind: 'disabled', executor_id: null, executor_name: null,
        executor_spec_mismatch: false, can_reassign: true,
      }),
    })
    await renderModal(makeRequest({ category: 'electricity', status: 'Новая' }))

    await changeTo('Сантехника')

    const banner = await screen.findByRole('alert')
    expect(banner).toHaveTextContent('Заявка осталась «Новая» без группы — назначьте исполнителя')
    expect(within(banner).getByRole('button', { name: 'Назначить' })).toBeInTheDocument()
    spy.mockRestore()
  })

  it('диспетч передал дежурному → баннера нет', async () => {
    mockHasRole.mockReturnValue(true)
    const spy = vi.spyOn(apiClient, 'patch').mockResolvedValue({
      data: response({
        request: makeRequest({ category: 'plumbing', status: 'В работе', executor_id: 7, executor_name: 'Пётр Петров' }),
        dispatch_kind: 'assigned', redispatched: true, executor_id: 7, executor_name: 'Пётр Петров',
        executor_spec_mismatch: false,
      }),
    })
    await renderModal(makeRequest({ category: 'electricity', status: 'Новая' }))

    await changeTo('Сантехника')

    await waitFor(() => expect(spy).toHaveBeenCalled())
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    spy.mockRestore()
  })
})

describe('RequestDetailModal — подсказка «Лифт работает?» после подтверждения (Ф4a-3)', () => {
  afterEach(() => vi.unstubAllEnvs())

  const ELEVATOR_FIELDS = { elevator_id: 7, elevator_label: 'д. 12, подъезд 2, лифт 1', elevator_status: 'working' }

  async function confirmCompletion(req: Record<string, unknown>) {
    mockHasRole.mockReturnValue(true)
    let putBody: Record<string, unknown> | null = null
    let patched = false
    server.use(
      http.get('*/api/v2/requests/:number/comments', () => HttpResponse.json([])),
      http.get('*/api/v2/requests/:number', () => HttpResponse.json(req)),
      http.patch('*/api/v2/requests/:number', () => {
        patched = true
        return HttpResponse.json({ ...req, status: 'Исполнено', manager_confirmed: true })
      }),
      http.put('*/api/v2/elevators/7/status', async ({ request }) => {
        putBody = (await request.json()) as Record<string, unknown>
        return HttpResponse.json({ changed: true, old_status: 'working', new_status: 'not_working', status_since: null, notified_residents: 2 })
      }),
    )
    render(<RequestDetailModal requestNumber={String(req.request_number)} onClose={noop} />)
    await waitFor(() => expect(screen.getByText('Срочная')).toBeInTheDocument())
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: /✓ Подтвердить/ }))
    await user.click(screen.getByRole('button', { name: 'Подтвердить' }))
    await waitFor(() => expect(patched).toBe(true))
    return { user, getPut: () => putBody }
  }

  it('заявка с elevator_id: после подтверждения открывается диалог, выбор шлёт PUT с request_number', async () => {
    vi.stubEnv('VITE_ELEVATORS_ENABLED', 'true')
    const { user, getPut } = await confirmCompletion(makeRequest({ status: 'Выполнена', ...ELEVATOR_FIELDS }))

    const dialog = await screen.findByRole('dialog', { name: 'Лифт работает?' })
    expect(dialog).toHaveTextContent('Лифт д. 12, подъезд 2, лифт 1: сейчас «Работает». Лифт работает?')
    await user.click(within(dialog).getByRole('button', { name: 'Не работает' }))
    await waitFor(() =>
      expect(getPut()).toEqual({
        status: 'not_working',
        reason: 'подтверждение заявки 260101-001',
        request_number: '260101-001',
      }),
    )
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Лифт работает?' })).toBeNull())
  })

  it('заявка без elevator_id: диалога нет', async () => {
    vi.stubEnv('VITE_ELEVATORS_ENABLED', 'true')
    await confirmCompletion(makeRequest({ status: 'Выполнена', elevator_id: null, elevator_label: null, elevator_status: null }))

    expect(screen.queryByRole('dialog', { name: 'Лифт работает?' })).toBeNull()
  })

  it('модуль выключен: диалога нет даже у заявки с лифтом', async () => {
    vi.stubEnv('VITE_ELEVATORS_ENABLED', 'false')
    await confirmCompletion(makeRequest({ status: 'Выполнена', ...ELEVATOR_FIELDS }))

    expect(screen.queryByRole('dialog', { name: 'Лифт работает?' })).toBeNull()
  })

  it('приёмка за жителя («Исполнено» → «Принято») тоже открывает диалог', async () => {
    vi.stubEnv('VITE_ELEVATORS_ENABLED', 'true')
    mockHasRole.mockReturnValue(true)
    const req = makeRequest({ status: 'Исполнено', ...ELEVATOR_FIELDS })
    let patchBody: Record<string, unknown> | null = null
    server.use(
      http.get('*/api/v2/requests/:number/comments', () => HttpResponse.json([])),
      http.get('*/api/v2/requests/:number', () => HttpResponse.json(req)),
      http.patch('*/api/v2/requests/:number', async ({ request }) => {
        patchBody = (await request.json()) as Record<string, unknown>
        return HttpResponse.json({ ...req, status: 'Принято' })
      }),
    )
    render(<RequestDetailModal requestNumber={String(req.request_number)} onClose={noop} />)
    await waitFor(() => expect(screen.getByText('Срочная')).toBeInTheDocument())
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: /✓ Принять за жителя/ }))
    await user.type(screen.getByPlaceholderText(/Минимум 10 символов/), 'житель недоступен три дня')
    await user.click(screen.getByRole('button', { name: 'Принять за жителя' }))

    await waitFor(() => expect(patchBody).toEqual({ status: 'Принято', manager_confirmation_notes: 'житель недоступен три дня' }))
    expect(await screen.findByRole('dialog', { name: 'Лифт работает?' })).toBeInTheDocument()
  })

  it('label лифта отсутствует — в диалоге fallback «#id»', async () => {
    vi.stubEnv('VITE_ELEVATORS_ENABLED', 'true')
    await confirmCompletion(makeRequest({ status: 'Выполнена', elevator_id: 7, elevator_label: null, elevator_status: null }))

    const dialog = await screen.findByRole('dialog', { name: 'Лифт работает?' })
    expect(dialog).toHaveTextContent('Лифт #7: сейчас «Не введён». Лифт работает?')
  })
})

describe('RequestDetailModal — инженер смотрит карточку без менеджерских решений', () => {
  it.each(['Выполнена', 'Исполнено'])('«%s»: нет подтверждения, возврата, напоминания и принудительной приёмки', async (status) => {
    mockHasRole.mockReturnValue(false)
    await renderModal(makeRequest({ status }))
    for (const name of [/Подтвердить/, /Вернуть в работу/, /Напомнить/, /Принять/]) {
      expect(screen.queryByRole('button', { name })).not.toBeInTheDocument()
    }
  })

  it('статус — бейдж, без выпадающего списка переходов', async () => {
    mockHasRole.mockReturnValue(false)
    await renderModal(makeRequest({ status: 'В работе' }))
    expect(screen.queryByRole('button', { name: /В работе/ })).not.toBeInTheDocument()
    expect(screen.getAllByText('В работе').length).toBeGreaterThan(0)
  })
})
