import { describe, it, expect } from 'vitest'
import { AxiosError, type AxiosResponse } from 'axios'
import { missingPhotoGroups, photosRequiredMessage } from './photosRequired'
import { safeErrorMessage } from './errorMessage'
import { getErrorMessage } from '../twa/utils/errors'
import '../test/test-utils' // регистрирует тестовый i18n (ru)

function err(detail: unknown, status = 422): AxiosError {
  const response = { status, data: { detail } } as AxiosResponse
  return new AxiosError('fail', 'ERR_BAD_REQUEST', undefined, undefined, response)
}

describe('photosRequired', () => {
  it('разбирает недостающие группы из отказа канона', () => {
    expect(missingPhotoGroups(err('photos_required:before,after'))).toEqual(['before', 'after'])
    expect(missingPhotoGroups(err('photos_required:after'))).toEqual(['after'])
  })

  it('чужие отказы не трогает', () => {
    expect(missingPhotoGroups(err('invalid_status'))).toBeNull()
    expect(missingPhotoGroups(new Error('network'))).toBeNull()
    expect(photosRequiredMessage(err('invalid_status'))).toBeNull()
  })

  it('даёт понятный текст вместо машинного кода — дашборд и TWA', () => {
    const before = photosRequiredMessage(err('photos_required:before'))
    expect(before).toBe('Нельзя выполнить заявку без фото «до работ». Добавьте фото и повторите.')
    expect(photosRequiredMessage(err('photos_required:after'))).toContain('фото результата')
    expect(photosRequiredMessage(err('photos_required:before,after'))).toContain('«до работ» и фото результата')
    expect(safeErrorMessage(err('photos_required:before'), 'fallback')).toBe(before)
    expect(getErrorMessage(err('photos_required:before'), 'fallback')).toBe(before)
    expect(safeErrorMessage(err('duplicate_photo', 409), 'fallback')).toContain('уже приложено к другой заявке')
  })

  it('фото материалов (N2) — отдельной фразой, в том числе вместе с «после»', () => {
    expect(photosRequiredMessage(err('photos_required:materials'))).toBe(
      'Внесены материалы — добавьте их фото («Материалы» → «Фото материалов»).')
    const both = photosRequiredMessage(err('photos_required:after,materials'))
    expect(both).toContain('фото результата')
    expect(both).toContain('Внесены материалы')
  })
})
