# UK Management — Frontend (дашборд)

> _Последнее редактирование: 2026-10-31_

React-SPA дашборда управления ЖК: канбан заявок, персонал/смены, аналитика, адреса, контроль доступа, складской учёт материалов, а также публичное табло жителей и Telegram Mini App (TWA).

## Стек

- **React 19** + **TypeScript ~5.9**
- **Vite 7** (dev-server, сборка) — `@vitejs/plugin-react`
- **Tailwind CSS 4** (`@tailwindcss/vite`) + **shadcn/ui** (Radix UI primitives)
- **TanStack Query 5** — серверное состояние/кэш запросов
- **Zustand 5** — клиентское состояние (в т.ч. `authStore`)
- **react-router-dom 7** — роутинг
- **i18next** / **react-i18next** — локализация (RU/UZ)
- **axios** — HTTP-клиент; **recharts** — графики; **@dnd-kit** — drag&drop канбана; **sonner** — тосты

Полный список — `package.json`.

## Разработка

```bash
npm install          # первый раз
npm run dev          # → http://localhost:5173/uk/  (бренд InfraSafe)
npm run dev:profk    # то же в бренде ProFK
```

Бренд — build-arg `VITE_BRAND` (InfraSafe по умолчанию, `profk`); правила брендо-слоя — [CLAUDE.md](CLAUDE.md).

- **Открывать `http://localhost:5173/uk/`**, не `/`. Базовый путь `base: '/uk/'` задан в `vite.config.ts` (SPA смонтирована под `/uk/` на общем домене `infrasafe.uz`). Прямой заход на `/` ломает SPA.
- Dev-server проксирует backend: `/uk/api` → `http://localhost:8085/api`, `/uk/ws` → WS на 8085 (`vite.config.ts`). Для работающих данных нужен поднятый API.
- Контейнер `uk-frontend` (порт 3002) — nginx со статической сборкой, **не** hot-reload; для разработки использовать `npm run dev`.

## Сборка

```bash
npm run build        # tsc -b && vite build → dist/
npm run build:profk  # сборка в бренде ProFK
npm run preview      # предпросмотр собранного бандла
npm run lint         # eslint
```

- Ассеты собранного бандла ссылаются на `/uk/assets/*` (следствие `base: '/uk/'`).
- Тяжёлые вендоры вынесены в отдельные кэшируемые чанки (`manualChunks`, `vite.config.ts`); страницы `React.lazy`-загружаются (`src/App.tsx`).
- В production-сборке вырезаются `console`/`debugger` (`vite.config.ts`).

> После редеплоя фронта у открытых сессий возможен stale-chunk (404 стухшего lazy-чанка) → авто-reload по `vite:preloadError`; воркэраунд — `Ctrl+Shift+R`.

## Тесты

```bash
npm test             # vitest run
npm run test:watch   # watch
npm run test:cov     # coverage (v8)
# или: npx vitest
```

Стек тестов: **vitest** + **@testing-library/react** + **jsdom** + **msw** (моки сети).

## Структура `src/`

- `pages/` — страницы-роуты (`KanbanPage`, `AnalyticsPage`, `EmployeesPage`, …; вложенные модули `pages/access/*`, `pages/materials/*`, `twa/*`).
- `components/` — переиспользуемые компоненты; `components/ui/` — shadcn/ui примитивы; `components/shared/` — общие (спиннеры, error boundaries, `LanguageSwitcher`).
- `layouts/` — каркасы; `DashboardLayout.tsx` содержит сайдбар и реестр навигации `NAV_ENTRIES`.
- `hooks/` — кастомные хуки (`useTheme`, `useMediaQuery`, …).
- `stores/` — Zustand-сторы (`authStore` — сессия/роли/hydrating).
- `constants/` — константы; `constants/roles.ts` — строки ролей (подписи, бейджи), **не права**.
- `authz/` — права: `catalog.generated.json` (снимок каталога действий бэкенда), `actions.ts`, спецификация гейтов `uiActions.test.ts`; хук `hooks/useCan.ts`.
- `i18n/` — локализация: `index.ts` (init i18next), `apiMaps.ts` (маппинг API-значений → i18n-ключи: статусы/срочность/категории и т.д.), `formatters.ts` (даты/числа по локали), `locales/{ru,uz}.json`. Языка `en` в проекте нет.
- `contexts/`, `lib/`, `utils/`, `twa/` — контексты, утилиты, Telegram Mini App.

## Роутинг и доступ

Права решают **действия** каталога бэкенда (`uk_management_bot/authz/catalog.py`), а не имена
ролей — подробно в [../docs/tech/RBAC.md](../docs/tech/RBAC.md). Роуты и гарды — `src/App.tsx`:
весь `/dashboard` под `<ProtectedRoute action="dashboard.use">`, отдельные страницы — в
`<ActionRoute action="...">`. Кнопки внутри страниц — `useCan("<действие>")`.

### Как добавить страницу дашборда

1. **Роут** — `src/App.tsx`: lazy-import страницы и `<Route>` внутри нужной группы, обёрнутый в
   `<ActionRoute action="...">` и `<PageErrorBoundary>`.
2. **Пункт меню** — `src/layouts/DashboardLayout.tsx`, запись в `NAV_ENTRIES`
   (`{ to, labelKey, Icon, action }`); сайдбар сам скроет пункт без права. Иконка — `lucide-react`.
3. **Метка** — ключ `nav.*` в `src/i18n/locales/ru.json` **и** `uz.json`.
4. **Новое действие** (если подходящего нет) — добавить в каталог бэкенда, выполнить
   `python -m uk_management_bot.authz.export --write` (обновит `authz/catalog.generated.json`),
   перевести `rbac.actionTitles` (ru/uz), дополнить `src/authz/uiActions.test.ts`.
5. **Проверка** — `npm run dev`, вход пользователем с правом; `npm run lint`, `npm test`.

## Ссылки

- Быстрый старт, миграции, тесты: [../README.md](../README.md)
- Прод-эксплуатация/деплой: `../docs/ops/RUNBOOK.md`
- Локализация: `../docs/LOCALIZATION_GUIDE.md`
