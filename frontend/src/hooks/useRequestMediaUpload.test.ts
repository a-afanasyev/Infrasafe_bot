import { describe, it, expect, vi, beforeEach } from 'vitest'

const mockDownscale = vi.hoisted(() => vi.fn())
vi.mock('@/utils/downscaleImage', () => ({ downscaleImage: mockDownscale }))

import { prepareForUpload } from './useRequestMediaUpload'

const file = (name: string, type: string) => new File(['x'], name, { type })

describe('prepareForUpload (фото дашборда сжимаются общим модулем)', () => {
  beforeEach(() => mockDownscale.mockReset())

  it('пропускает фото через downscaleImage', async () => {
    const small = file('small.jpg', 'image/jpeg')
    mockDownscale.mockResolvedValue(small)
    const original = file('camera.jpg', 'image/jpeg')
    expect(await prepareForUpload(original)).toBe(small)
    expect(mockDownscale).toHaveBeenCalledWith(original)
  })

  it('GIF отдаёт как есть — перекодировка убила бы анимацию', async () => {
    const gif = file('anim.gif', 'image/gif')
    expect(await prepareForUpload(gif)).toBe(gif)
    expect(mockDownscale).not.toHaveBeenCalled()
  })
})
