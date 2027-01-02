/**
 * Камера, общая для соседних снимков.
 *
 * Telegram на Android спрашивает «Разрешить камеру?» на каждый getUserMedia и ответ
 * не запоминает. Поэтому после закрытия окна съёмки поток остаётся включённым и
 * гаснет сам после простоя либо при уходе со страницы уборки.
 */
export const CAMERA_IDLE_MS = 3 * 60_000

let current: Promise<MediaStream> | null = null
let idle: ReturnType<typeof setTimeout> | undefined

const isUsable = (stream: MediaStream) =>
  stream.getVideoTracks().some((track) => track.readyState === 'live' && !track.muted)

export function releaseCamera(): void {
  clearTimeout(idle)
  const closing = current
  current = null
  closing?.then((stream) => stream.getTracks().forEach((track) => track.stop()), () => undefined)
}

export async function acquireCamera(): Promise<MediaStream> {
  clearTimeout(idle)
  const kept = await current?.catch(() => null)
  if (kept && isUsable(kept)) return kept
  releaseCamera()
  current = navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: 'environment' } }, audio: false })
  return current
}

/** Окно съёмки закрыто: следующую точку обычно снимают сразу. */
export function parkCamera(): void {
  clearTimeout(idle)
  idle = setTimeout(releaseCamera, CAMERA_IDLE_MS)
}
