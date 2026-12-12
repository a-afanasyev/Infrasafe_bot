/**
 * Строка для `qrcode-generator` в UTF-8. Библиотека по умолчанию берёт у символа только
 * младший байт (`charCode & 0xff`): кириллица («ЭЛ-0001») превращалась в мусор. Отдаём
 * ей байты UTF-8 по одному на символ — она кладёт их как есть, сканер читает UTF-8.
 */
export function qrBytes(value: string): string {
  return Array.from(new TextEncoder().encode(value), (byte) => String.fromCharCode(byte)).join('')
}
