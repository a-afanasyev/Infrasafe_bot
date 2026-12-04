/* Стенд скриншотов для инструкций по уборке (docs/manuals/build-cleaning-pdf.sh).
 * НЕ входит в сборку приложения и лежит вне src: открывается только через preview-cleaning-manual.html в vite dev.
 * Настоящие страницы модуля на образцовых данных; ответы API подменены адаптером axios. */
import { StrictMode, type ReactNode } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { I18nextProvider } from 'react-i18next'
import { MemoryRouter, Route, Routes } from 'react-router'
import type { AxiosAdapter, InternalAxiosRequestConfig } from 'axios'
import i18n from '../src/i18n'
import '../src/index.css'
import { apiClient } from '../src/api/client'
import { publicClient } from '../src/api/publicClient'
import { twaClient } from '../src/twa/twaClient'
import { useAuthStore } from '../src/stores/authStore'
import { isoDate, mondayOf, addDays } from '../src/features/cleaning/dates'
import CleaningPlanPage from '../src/pages/cleaning/CleaningPlanPage'
import CleaningStaffPage from '../src/pages/cleaning/CleaningStaffPage'
import CleaningControlPage from '../src/pages/cleaning/CleaningControlPage'
import CleaningTaskPage from '../src/pages/cleaning/CleaningTaskPage'
import ResidentCleaningPage from '../src/pages/ResidentCleaningPage'
import CleaningCard from '../src/components/home/CleaningCard'
import TwaCleaningPage from '../src/twa/cleaning/CleaningPage'
import ResidentTwaCleaningPage from '../src/twa/pages/applicant/CleaningPage'
import { createMemoryStore, type CleaningQueueItem } from '../src/twa/cleaning/queue'
import '../src/pages/ResidentHomePage.css'

const params = new URLSearchParams(window.location.search)
const screen = params.get('s') ?? 'plan'
const lng = params.get('lng') ?? 'ru'
const uz = lng === 'uz'

const TODAY = isoDate(new Date())
const MONDAY = mondayOf(TODAY)
const at = (hhmm: string) => `${TODAY}T${hhmm}:00+05:00`
const HOUSE = uz ? 'Navoiy ko‘chasi, 12' : 'ул. Навои, 12'
const HOUSE2 = uz ? 'Navoiy ko‘chasi, 14' : 'ул. Навои, 14'
const HOUSE3 = uz ? 'Navoiy ko‘chasi, 16' : 'ул. Навои, 16'

// ── образцовые «фото»: рисованный подъезд со штампом, как на настоящем кадре ──
const SLOT_TITLES: Record<string, [string, string]> = {
  'point:entry1': ['Вход 1', '1-kirish'], 'point:entry2': ['Вход 2', '2-kirish'],
  'point:lift_hall': ['Лифтовая зона', 'Lift oldi maydoni'], 'point:elevator': ['Лифт', 'Lift'],
}
const slotTitle = (slot: string) =>
  SLOT_TITLES[slot]?.[uz ? 1 : 0] ?? (uz ? `${slot.slice(6)}-qavat` : `Этаж ${slot.slice(6)}`)

function drawPhoto(slot: string, stamp: string, size = 640): string {
  const c = document.createElement('canvas')
  c.width = size
  c.height = Math.round(size * 1.25)
  const g = c.getContext('2d')!
  const hue = (slot.split('').reduce((sum, ch) => sum + ch.charCodeAt(0), 0) * 37) % 360
  const wall = g.createLinearGradient(0, 0, 0, c.height)
  wall.addColorStop(0, `hsl(${hue} 22% 86%)`)
  wall.addColorStop(0.62, `hsl(${hue} 20% 78%)`)
  g.fillStyle = wall
  g.fillRect(0, 0, c.width, c.height)
  // пол в перспективе
  g.fillStyle = `hsl(${hue} 14% 62%)`
  g.beginPath()
  g.moveTo(0, c.height); g.lineTo(c.width, c.height); g.lineTo(c.width * 0.72, c.height * 0.6); g.lineTo(c.width * 0.28, c.height * 0.6)
  g.closePath(); g.fill()
  g.strokeStyle = `hsl(${hue} 14% 52%)`
  g.lineWidth = 2
  for (let i = 1; i < 6; i += 1) {
    const y = c.height * (0.6 + 0.4 * (i / 6) ** 1.6)
    g.beginPath(); g.moveTo(0, y); g.lineTo(c.width, y); g.stroke()
  }
  // двери
  g.fillStyle = `hsl(${(hue + 30) % 360} 25% 42%)`
  g.fillRect(c.width * 0.36, c.height * 0.3, c.width * 0.12, c.height * 0.3)
  g.fillRect(c.width * 0.54, c.height * 0.3, c.width * 0.12, c.height * 0.3)
  g.fillStyle = '#ffffffcc'
  g.font = `600 ${Math.round(size / 16)}px Inter, Arial, sans-serif`
  g.textAlign = 'center'
  g.fillText(slotTitle(slot), c.width / 2, c.height * 0.2)
  // штамп
  g.fillStyle = '#000000b8'
  g.fillRect(0, c.height - size / 14, c.width, size / 14)
  g.fillStyle = '#fff'
  g.font = `${Math.round(size / 30)}px "IBM Plex Mono", monospace`
  g.textAlign = 'left'
  g.fillText(stamp, 12, c.height - size / 40)
  return c.toDataURL('image/jpeg', 0.86)
}

const dataUrlToBlob = (url: string): Blob => {
  const [head, body] = url.split(',')
  const bytes = Uint8Array.from(atob(body), (ch) => ch.charCodeAt(0))
  return new Blob([bytes], { type: head.slice(5, head.indexOf(';')) })
}

// ── данные ──────────────────────────────────────────────────────────────────
const ENTRANCE_SLOTS = ['point:entry1', 'point:entry2', 'point:lift_hall',
  ...Array.from({ length: 8 }, (_, i) => `floor:${i + 2}`), 'point:elevator']
const PHOTO_SLOT: Record<number, string> = Object.fromEntries(ENTRANCE_SLOTS.map((slot, i) => [100 + i, slot]))
const photoUrl = (id: number) => drawPhoto(PHOTO_SLOT[id] ?? 'floor:2', `${TODAY.split('-').reverse().join('.')} 11:${String(id % 60).padStart(2, '0')} | #24 | ${(PHOTO_SLOT[id] ?? 'floor:2').replace(':', ' ')} | live`)

const BUILDINGS = [
  { id: 1, address: HOUSE, yard_id: 1, floor_count: 9, entrance_count: 3, has_plan: true, show_to_residents: true, show_photos: true,
    entrances: [{ entrance: 1, user_id: 11 }, { entrance: 2, user_id: 11 }, { entrance: 3, user_id: 12 }] },
  { id: 2, address: HOUSE2, yard_id: 1, floor_count: 9, entrance_count: 2, has_plan: true, show_to_residents: true, show_photos: true,
    entrances: [{ entrance: 1, user_id: 12 }, { entrance: 2, user_id: null }] },
  { id: 3, address: HOUSE3, yard_id: 1, floor_count: 5, entrance_count: 2, has_plan: false, show_to_residents: false, show_photos: false,
    entrances: [{ entrance: 1, user_id: null }, { entrance: 2, user_id: null }] },
]
const PLAN = {
  building_id: 1, floor_count: 9, entrance_count: 3, upcoming: null, uncovered: {}, snapshot_mismatch: false,
  current: {
    id: 5, valid_from: '2026-11-10', valid_to: null, extra_points: [], floor_count: 9, entrance_count: 3,
    items: [
      { work_kind: 'wet', weekdays: [0, 3], floor_from: 1, floor_to: 5 },
      { work_kind: 'wet', weekdays: [1, 4], floor_from: 6, floor_to: 9 },
      { work_kind: 'elevator', weekdays: [0, 1, 2, 3, 4, 5] },
    ],
  },
}
const STAFF = {
  norm: 40,
  unassigned: [{ building_id: 2, entrance: 2 }],
  cleaners: [
    { user_id: 11, first_name: 'Дилноза', last_name: 'Каримова', entrances: [{ building_id: 1, entrance: 1 }, { building_id: 1, entrance: 2 }],
      by_weekday: [10, 8, 2, 10, 8, 2, 0], buildings: { 1: [10, 8, 2, 10, 8, 2, 0] }, week: 40, peak: 10, percent: 25, overloaded: false },
    { user_id: 12, first_name: 'Зухра', last_name: 'Турсунова',
      entrances: [{ building_id: 1, entrance: 3 }, { building_id: 2, entrance: 1 }],
      by_weekday: [46, 13, 2, 46, 13, 2, 0], buildings: { 1: [5, 4, 1, 5, 4, 1, 0], 2: [41, 9, 1, 41, 9, 1, 0] },
      week: 122, peak: 46, percent: 115, overloaded: true },
  ],
}
const row = (over: Record<string, unknown>) => ({
  id: 1, building_id: 1, address: HOUSE, entrance: 1, work_date: TODAY, status: 'accepted', responsible_id: 11,
  slots_total: 12, slots_done: 12, sampled: false, ...over,
})
const WEEK_TASKS = [0, 1, 2, 3, 4, 5].flatMap((offset) => {
  const day = addDays(MONDAY, offset)
  const past = day < TODAY
  const today = day === TODAY
  const status = (index: number) => past
    ? ['accepted', 'accepted', 'accepted', index === 3 && offset === 1 ? 'missed' : 'accepted'][index]
    : today ? ['accepted', 'review', 'in_progress', 'planned'][index] : 'planned'
  return [
    row({ id: offset * 10 + 1, entrance: 1, work_date: day, status: status(0) }),
    row({ id: today ? 24 : offset * 10 + 2, entrance: 2, work_date: day, status: status(1), sampled: false }),
    row({ id: offset * 10 + 3, entrance: 3, work_date: day, status: status(2), responsible_id: 12, slots_done: status(2) === 'in_progress' ? 5 : 12 }),
    row({ id: offset * 10 + 4, building_id: 2, address: HOUSE2, entrance: 1, work_date: day, status: status(3), responsible_id: 12,
          slots_done: status(3) === 'planned' || status(3) === 'missed' ? 0 : 12 }),
  ]
})
const shot = (id: number, slot: string, trust: string, time: string, extra: Record<string, unknown> = {}) => ({
  id, slot, outcome: 'activated', refusal_code: null, trust_level: trust, received_at: at(time), client_captured_at: at(time), has_file: true, ...extra,
})
const CARD = {
  task: row({ id: 24, entrance: 2, status: 'review' }), version: 5, works: ['wet', 'elevator'],
  slots_required: ENTRANCE_SLOTS, session_opened_at: at('10:52'),
  current: ENTRANCE_SLOTS.map((slot, i) => shot(100 + i, slot, i === 7 ? 'offline' : 'live', `11:${String(2 + i * 3).padStart(2, '0')}`)),
  evidence: [],
  other: [shot(140, 'floor:5', 'live', '11:18', { outcome: 'superseded', has_file: false })],
  events: [
    { kind: 'first_photo', actor_id: 11, from_status: 'planned', to_status: 'in_progress', reason: null, payload: null, created_at: at('11:02') },
    { kind: 'completed', actor_id: null, from_status: 'in_progress', to_status: 'review', reason: null,
      payload: { reasons: ['not_live', 'probation'], sampled: false }, created_at: at('11:36') },
  ],
  complaints: [],
}
const MY_TASKS = {
  work_date: TODAY, day_end_at: at('22:00'),
  tasks: [
    { id: 24, building_id: 1, address: HOUSE, entrance: 2, works: ['wet', 'elevator'], status: 'in_progress', version: 3, session_open: true,
      slots: ENTRANCE_SLOTS.map((slot, i) => ({ slot, done: i < 5, photo_id: i < 5 ? 100 + i : null, captured_at: i < 5 ? at('11:0' + i) : null })) },
    { id: 23, building_id: 1, address: HOUSE, entrance: 1, works: ['wet', 'elevator'], status: 'accepted', version: 6, session_open: true,
      slots: ENTRANCE_SLOTS.map((slot, i) => ({ slot, done: true, photo_id: 200 + i, captured_at: at('09:1' + (i % 10)) })) },
    { id: 31, building_id: 2, address: HOUSE2, entrance: 1, works: ['wet'], status: 'planned', version: 1, session_open: false,
      slots: ENTRANCE_SLOTS.slice(0, 11).map((slot) => ({ slot, done: false, photo_id: null, captured_at: null })) },
  ],
}
const PUBLIC_TODAY = {
  enabled: true, work_date: TODAY, buildings_total: 2, buildings_done: 1,
  buildings: [
    { building_id: 1, address: HOUSE, state: 'done', done_at: at('11:36'), entrances: [
      { entrance: 1, state: 'done', done_at: at('09:40'), photo_ids: ENTRANCE_SLOTS.map((_, i) => 100 + i) },
      { entrance: 2, state: 'done', done_at: at('11:36'), photo_ids: ENTRANCE_SLOTS.map((_, i) => 100 + i) },
      { entrance: 3, state: 'done', done_at: at('10:15'), photo_ids: [100, 111] },
    ] },
    { building_id: 2, address: HOUSE2, state: 'in_progress', done_at: null, entrances: [
      { entrance: 1, state: 'done', done_at: at('10:58'), photo_ids: [100, 101, 102, 103] },
      { entrance: 2, state: 'pending', done_at: null, photo_ids: [] },
    ] },
    { building_id: 3, address: HOUSE3, state: 'none', done_at: null, entrances: [
      { entrance: 1, state: 'none', done_at: null, photo_ids: [] }, { entrance: 2, state: 'none', done_at: null, photo_ids: [] },
    ] },
  ],
}
const PUBLIC_BUILDING = {
  building_id: 1, address: HOUSE, entrance_count: 3, work_date: TODAY,
  entrances: [
    { entrance: 1, state: 'done', done_at: at('09:40'), photo_ids: [100, 111] },
    { entrance: 2, state: 'done', done_at: at('11:36'), photo_ids: [100, 111] },
    { entrance: 3, state: 'pending', done_at: null, photo_ids: [] },
  ],
  week: [
    [{ work_kind: 'wet', floor_from: 1, floor_to: 5 }, { work_kind: 'elevator' }],
    [{ work_kind: 'wet', floor_from: 6, floor_to: 9 }, { work_kind: 'elevator' }],
    [{ work_kind: 'dry', floor_from: 1, floor_to: 1 }, { work_kind: 'elevator' }],
    [{ work_kind: 'wet', floor_from: 1, floor_to: 5 }, { work_kind: 'elevator' }],
    [{ work_kind: 'wet', floor_from: 6, floor_to: 9 }, { work_kind: 'elevator' }],
    [{ work_kind: 'dry', floor_from: 1, floor_to: 1 }, { work_kind: 'elevator' }],
    [],
  ],
}

// ── подмена API ─────────────────────────────────────────────────────────────
function answer(config: InternalAxiosRequestConfig): unknown {
  const url = (config.url ?? '').split('?')[0]
  const photo = url.match(/photos\/(\d+)\/file$/)
  if (photo) return dataUrlToBlob(photoUrl(Number(photo[1])))
  if (/\/cleaning\/control\/tasks\/\d+$/.test(url)) return CARD
  if (/\/cleaning\/buildings\/\d+\/plan$/.test(url)) return PLAN
  if (/\/public\/cleaning\/buildings\/\d+$/.test(url)) return PUBLIC_BUILDING
  const table: Record<string, unknown> = {
    '/api/v2/cleaning/buildings': { buildings: BUILDINGS },
    '/api/v2/cleaning/staff': STAFF,
    '/api/v2/cleaning/rules': { version: 3, data: { day_end_time: '22:00', sample_every: 10, session_ttl_minutes: 120, allow_deferred_auto: false, floors_norm_per_day: 40 } },
    '/api/v2/cleaning/control/tasks': {
      date_from: MONDAY, date_to: TODAY,
      tasks: (config.params as { status?: string } | undefined)?.status ? WEEK_TASKS.filter((t) => t.status === 'review') : WEEK_TASKS,
    },
    '/api/v2/cleaning/control/complaints': { complaints: [
      { id: 9, building_id: 1, entrance: 3, work_date: TODAY, author_id: 5, task_id: 33, request_number: `${TODAY.slice(2).replace(/-/g, '')}-004`, outcome: 'pending', created_at: at('12:10') },
    ] },
    '/api/v2/cleaning/control/timesheet': { date_from: TODAY, date_to: TODAY, rows: [
      { user_id: 11, first_name: 'Дилноза', last_name: 'Каримова', planned: 28, accepted: 26, rejected: 1, expired: 1, missed: 0, complaints: 1, confirmed: 0, percent: 93 },
      { user_id: 12, first_name: 'Зухра', last_name: 'Турсунова', planned: 30, accepted: 25, rejected: 0, expired: 2, missed: 3, complaints: 3, confirmed: 2, percent: 83 },
    ] },
    '/api/v2/cleaning/my/tasks': MY_TASKS,
    '/api/v2/profile': { id: 11 },
    '/api/v2/public/cleaning/today': PUBLIC_TODAY,
    '/api/v2/profile/request-addresses': { yards: [], buildings: [], apartments: [{ id: 5, label: `${HOUSE}, ${uz ? '5-xonadon' : 'кв. 5'}`, building_id: 1 }] },
  }
  return table[url]
}

const adapter: AxiosAdapter = async (config) => {
  const data = answer(config)
  if (data === undefined) {
    return Promise.reject(Object.assign(new Error(`preview: нет ответа для ${config.url}`), { config, response: { status: 404, data: {}, headers: {}, config } }))
  }
  return { data, status: 200, statusText: 'OK', headers: {}, config }
}
for (const client of [apiClient, publicClient, twaClient]) client.defaults.adapter = adapter

// <img src=".../cleaning/photos/ID"> открытых страниц — на образцовое фото.
const samplePhoto = (value: string) => {
  const match = /cleaning\/photos\/(\d+)/.exec(value)
  return match ? photoUrl(Number(match[1])) : value
}
const setAttribute = Element.prototype.setAttribute
Element.prototype.setAttribute = function patched(name: string, value: string) {
  return setAttribute.call(this, name, this instanceof HTMLImageElement && name === 'src' ? samplePhoto(value) : value)
}
const srcProperty = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'src')!
Object.defineProperty(HTMLImageElement.prototype, 'src', {
  ...srcProperty,
  set(value: string) { srcProperty.set!.call(this, samplePhoto(value)) },
})

// ── экраны ──────────────────────────────────────────────────────────────────
const queueItem = (slot: string, failed?: string): CleaningQueueItem => ({
  id: `q-${slot}`, userId: 11, taskId: 24, slot, photo: new Blob(['x'], { type: 'image/jpeg' }), capturedAt: Date.now(), source: 'live',
  attempts: 1, nextAttemptAt: Date.now() + 3_600_000, ...(failed ? { failed } : {}),
}) as CleaningQueueItem

async function twaStore() {
  const store = createMemoryStore()
  if (screen === 'twa-entrance') {
    await store.put(queueItem('floor:4'))
    await store.put(queueItem('floor:5', 'bad_photo'))
  }
  return store
}

// Точка входа превью без экспортов — fast refresh здесь не нужен.
// eslint-disable-next-line react-refresh/only-export-components
const Phone = ({ children }: { children: ReactNode }) => (
  <div className="min-h-screen bg-gray-50 text-gray-900">{children}</div>
)

const SCREENS: Record<string, ReactNode> = {
  plan: <CleaningPlanPage />,
  staff: <CleaningStaffPage />,
  control: <CleaningControlPage />,
  task: <Routes><Route path="*" element={<CleaningTaskPage />} /></Routes>,
  home: <div className="rh" style={{ minHeight: 0 }}><div className="rh-frame"><div className="rh-shell" style={{ minHeight: 0 }}><CleaningCard title="" /></div></div></div>,
  overview: <ResidentCleaningPage />,
  'twa-list': <Phone><TwaCleaningPage backTo="/twa/exec/shift" openStore={twaStore} send={async () => ({ kind: 'retry' })} /></Phone>,
  'twa-entrance': <Phone><TwaCleaningPage backTo="/twa/exec/shift" openStore={twaStore} send={async () => ({ kind: 'retry' })} /></Phone>,
  'twa-camera': <Phone><TwaCleaningPage backTo="/twa/exec/shift" openStore={twaStore} send={async () => ({ kind: 'retry' })} /></Phone>,
  'resident-app': <Phone><ResidentTwaCleaningPage /></Phone>,
}

/** Нажать первый элемент, чей текст подходит, как только он появится. */
function clickWhenReady(test: (el: HTMLElement) => boolean, then?: () => void) {
  const timer = window.setInterval(() => {
    const target = [...document.querySelectorAll<HTMLElement>('button')].find(test)
    if (!target) return
    window.clearInterval(timer)
    target.click()
    then?.()
  }, 100)
}
const entranceButton = (el: HTMLElement) => /подъезд 2|2-yo'lak/.test(el.textContent ?? '') && /Навои, 12|Navoiy ko‘chasi, 12/.test(el.textContent ?? '')

// Камера стенда: вместо настоящей — поток с нарисованным подъездом (headless-браузеру нечего снимать).
if (screen === 'twa-camera') {
  const canvas = document.createElement('canvas')
  canvas.width = 720
  canvas.height = 960
  const picture = new Image()
  picture.src = drawPhoto('floor:7', '', 720)
  const paint = () => canvas.getContext('2d')!.drawImage(picture, 0, 0, canvas.width, canvas.height)
  picture.onload = paint
  window.setInterval(paint, 200)
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true,
    value: { getUserMedia: async () => canvas.captureStream(5) },
  })
}

useAuthStore.setState({
  user: { id: 1, roles: ['manager'], actions: ['dashboard.use', 'cleaning.read', 'cleaning.manage'] } as never,
  isAuthenticated: true, hydrating: false,
})
document.body.classList.add('light')
document.documentElement.dataset.brand = 'profk'

void i18n.changeLanguage(lng).then(() => {
  createRoot(document.getElementById('root')!).render(
    <StrictMode>
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <I18nextProvider i18n={i18n}>
          <MemoryRouter initialEntries={[screen === 'task' ? '/dashboard/cleaning/tasks/24' : '/']}>
            <Routes>
              <Route path="/dashboard/cleaning/tasks/:id" element={<CleaningTaskPage />} />
              <Route path="*" element={<>{SCREENS[screen] ?? SCREENS.plan}</>} />
            </Routes>
          </MemoryRouter>
        </I18nextProvider>
      </QueryClientProvider>
    </StrictMode>,
  )
  if (screen === 'twa-entrance') clickWhenReady(entranceButton)
  if (screen === 'twa-camera') clickWhenReady(entranceButton, () => clickWhenReady((el) => /Этаж 7|7-qavat/.test(el.textContent ?? '')))
  if (screen === 'overview') clickWhenReady((el) => el.getAttribute('aria-expanded') === 'false')
})
