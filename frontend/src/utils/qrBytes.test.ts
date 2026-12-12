import { describe, it, expect } from 'vitest'
import qrcode from 'qrcode-generator'
import { qrBytes } from './qrBytes'

const codes = (s: string) => Array.from(s, (c) => c.charCodeAt(0))
const matrix = (data: string) => {
  const qr = qrcode(0, 'M')
  qr.addData(data)
  qr.make()
  return Array.from({ length: qr.getModuleCount() ** 2 }, (_, i) => qr.isDark(Math.floor(i / qr.getModuleCount()), i % qr.getModuleCount()))
}

describe('qrBytes', () => {
  it('кириллица — байтами UTF-8, латиница без изменений', () => {
    expect(codes(qrBytes('Э'))).toEqual([0xd0, 0xad])
    expect(qrBytes('K1-0001')).toBe('K1-0001')
  })

  it('артикулы, различающиеся только кириллицей, дают разные QR (раньше совпадали)', () => {
    // «Э» (0x42D) и «-» (0x2D) по младшему байту одинаковы — без UTF-8 QR был один и тот же
    expect(matrix('Э-1')).toEqual(matrix('--1'))
    expect(matrix(qrBytes('Э-1'))).not.toEqual(matrix(qrBytes('--1')))
  })
})
