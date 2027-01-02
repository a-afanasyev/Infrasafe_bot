import { readFileSync } from 'node:fs'
import { render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import LiveCamera from './LiveCamera'
import { CAMERA_IDLE_MS, releaseCamera } from './camera'

/** Telegram на Android спрашивает разрешение на КАЖДЫЙ getUserMedia: 12 этажей — 12 вопросов. */
const track = () => {
  const t = { readyState: 'live', muted: false, stop: vi.fn(() => { t.readyState = 'ended' }) }
  return t
}
const getUserMedia = vi.fn()
let tracks: ReturnType<typeof track>[] = []

const openOnce = async () => {
  const view = render(<LiveCamera title="Этаж" subtitle="Дом" onShot={vi.fn()} onClose={vi.fn()} />)
  await waitFor(() => expect(screen.getByRole('button', { name: 'twa.cleaning.camera.shoot' })).toBeEnabled())
  view.unmount()
}

describe('LiveCamera', () => {
  beforeEach(() => {
    tracks = []
    getUserMedia.mockReset().mockImplementation(async () => {
      const t = track()
      tracks.push(t)
      return { getTracks: () => [t], getVideoTracks: () => [t] }
    })
    vi.stubGlobal('navigator', Object.assign(Object.create(navigator), { mediaDevices: { getUserMedia } }))
  })
  afterEach(() => {
    releaseCamera()
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('между соседними точками камера не запрашивается заново', async () => {
    await openOnce()
    await openOnce()
    expect(getUserMedia).toHaveBeenCalledTimes(1)
    expect(tracks[0].stop).not.toHaveBeenCalled()
  })

  it('камеру отобрала система (звонок, блокировка) — запрашивается снова', async () => {
    await openOnce()
    tracks[0].readyState = 'ended'
    await openOnce()
    expect(getUserMedia).toHaveBeenCalledTimes(2)
  })

  it('простаивающая камера выключается сама', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'], shouldAdvanceTime: true })
    await openOnce()
    await vi.advanceTimersByTimeAsync(CAMERA_IDLE_MS + 1)
    expect(tracks[0].stop).toHaveBeenCalled()
  })

  it('отказ в разрешении оставляет камеру телефона и не запоминается', async () => {
    getUserMedia.mockRejectedValueOnce(new DOMException('no', 'NotAllowedError'))
    const view = render(<LiveCamera title="Этаж" subtitle="Дом" onShot={vi.fn()} onClose={vi.fn()} />)
    expect(await screen.findByText('twa.cleaning.camera.openSystem')).toBeInTheDocument()
    view.unmount()
    await openOnce()
    expect(getUserMedia).toHaveBeenCalledTimes(2)
  })

  it('заголовок сайта разрешает камеру своим страницам и никому больше', () => {
    expect(readFileSync('security-headers.conf', 'utf8')).toContain('"camera=(self), microphone=(), geolocation=()"')
  })
})
