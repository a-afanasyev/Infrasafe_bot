import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen } from '../../test/test-utils'
import MediaGallery from './MediaGallery'

// Ревью медиасервиса 2026-09-28: сбой media-service прокси больше не маскирует
// пустым списком — галерея обязана показать ошибку, а не «фото нет».

const { mockGet } = vi.hoisted(() => ({ mockGet: vi.fn() }))
vi.mock('../twaClient', () => ({ twaClient: { get: mockGet } }))

afterEach(() => mockGet.mockReset())

describe('MediaGallery', () => {
  it('ошибка списка медиа видна пользователю', async () => {
    mockGet.mockRejectedValue(Object.assign(new Error('502'), { response: { status: 502 } }))
    render(<MediaGallery requestNumber="260928-001" kind="request" />)
    expect(await screen.findByText('Не удалось загрузить фото — попробуйте позже')).toBeInTheDocument()
  })

  it.each([
    ['request', [1, 4]],
    ['before', [2]],
    // Старый видео-отчёт (до запрета 2026-12-12) — в «После», не среди фото жителя.
    ['completion', [3, 6]],
    ['materials', [5]],
  ] as const)('kind=%s показывает только свои категории', async (kind, ids) => {
    mockGet.mockImplementation((url: string) =>
      url.endsWith('/request/260928-001')
        ? Promise.resolve({ data: [
          { id: 1, file_type: 'photo', mime_type: 'image/jpeg', category: 'request_photo' },
          { id: 2, file_type: 'photo', mime_type: 'image/jpeg', category: 'before_photo' },
          { id: 3, file_type: 'photo', mime_type: 'image/jpeg', category: 'completion_photo' },
          { id: 4, file_type: 'video', mime_type: 'video/mp4', category: 'request_video' },
          { id: 5, file_type: 'photo', mime_type: 'image/jpeg', category: 'materials_photo' },
          { id: 6, file_type: 'video', mime_type: 'video/mp4', category: 'completion_video' },
        ] })
        : new Promise(() => {}),
    )
    render(<MediaGallery requestNumber="260928-001" kind={kind} title="T" />)
    const thumbs = await screen.findAllByTestId('media-thumb')
    expect(thumbs.map((el) => Number(el.dataset.mediaId))).toEqual(ids)
  })

  it('пустой список — ничего не рисует', async () => {
    mockGet.mockResolvedValue({ data: [] })
    const { container } = render(<MediaGallery requestNumber="260928-001" kind="request" title="Фото" />)
    await vi.waitFor(() => expect(mockGet).toHaveBeenCalled())
    expect(container.textContent).not.toContain('Не удалось')
  })
})
