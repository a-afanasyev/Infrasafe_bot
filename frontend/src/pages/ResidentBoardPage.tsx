import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useSearchParams } from 'react-router'
import { useMediaQuery } from '../hooks/useMediaQuery'
import { useDisplayTz } from '../contexts/displayTz'
import ResidentBoardTv from '../components/board/ResidentBoardTv'
import { BOARD_STATUSES, boardClock, boardDate, boardDay, boardPublished } from '../components/board/boardDisplay'
import { tCategory } from '../i18n/apiMaps'
import { usePublicBoard } from '../hooks/usePublicBoard'
import { useBoardConfig } from '../hooks/useBoardConfig'
import { defaultBoardConfig } from '../types/boardConfig'
import type { BoardConfigData, LocalizedText } from '../types/boardConfig'
import { usePageTitle } from '../hooks/usePageTitle'
import { brand } from '../brand/brand'
import { groupBoardRows } from '../utils/boardRows'
import WorkReportsModule from '../components/board/WorkReportsModule'
import ElevatorsBoardModule from '../components/board/ElevatorsBoardModule'
import { isElevatorsEnabled } from '../utils/featureFlags'

// DARK-гейт модуля визуальных отчётов «до/после» на табло: монтируется только
// при VITE_WORK_REPORTS_ENABLED=true (билд-арг), по умолчанию OFF.
const WORK_REPORTS_ENABLED = import.meta.env.VITE_WORK_REPORTS_ENABLED === 'true'

// ── helpers ──────────────────────────────────────────────────────────────────

// "08:00" → "08", "09:30" → "09:30" — compact for the small day tile.
function hm(t: string) {
  return /:00$/.test(t) ? t.slice(0, 2) : t
}

const CATEGORY_ICONS: Record<string, string> = {
  // Russian keys (web/callcenter) + English keys (bot)
  'Сантехника': '\u{1F527}', 'plumbing': '\u{1F527}',
  'Электрика': '⚡', 'electricity': '⚡',
  'Лифт': '\u{1F6D7}', 'elevator': '\u{1F6D7}',
  'Вентиляция': '\u{1F4A8}', 'ventilation': '\u{1F4A8}',
  'Уборка': '\u{1F9F9}', 'cleaning': '\u{1F9F9}',
  'Отопление': '\u{1F525}', 'heating': '\u{1F525}',
  'Безопасность': '\u{1F512}', 'security': '\u{1F512}',
  'Благоустройство': '\u{1F33F}', 'landscaping': '\u{1F33F}',
  'Ремонт': '\u{1F3D7}️', 'repair': '\u{1F3D7}️',
  'Интернет/ТВ': '\u{1F4E1}', 'internet_tv': '\u{1F4E1}', 'internet': '\u{1F4E1}',
}

const PIPELINE_STATUSES = BOARD_STATUSES

const DOT: React.CSSProperties = { display: 'inline-block', width: 6, height: 6, background: 'rgba(255,255,255,0.4)', borderRadius: '50%', margin: '0 32px', verticalAlign: 'middle' }

interface ResidentBoardPageProps {
  // Live preview from the board editor renders with an unsaved draft.
  configOverride?: BoardConfigData
}

// ── Component ─────────────────────────────────────────────────────────────────

export default function ResidentBoardPage({ configOverride }: ResidentBoardPageProps) {
  const { t, i18n } = useTranslation()
  // QA-03: иначе document.title оставался от предыдущей страницы.
  // WR-07: в режиме live-preview (configOverride задан из BoardEditorPage) не
  // перетираем заголовок вкладки — иначе показывается «Табло жителей» вместо
  // «Редактор витрины».
  usePageTitle(t('nav.residentBoard'), !configOverride)
  const [now, setNow] = useState(new Date())
  const { data: board, dataUpdatedAt, isError: boardError } = usePublicBoard()
  const { data: fetchedConfig, isError: configError } = useBoardConfig()
  const timeZone = useDisplayTz()
  const [searchParams] = useSearchParams()
  const largeScreen = useMediaQuery('(min-width: 1100px) and (min-height: 650px) and (orientation: landscape)')
  // ТВ-режим — только по кнопке (?mode=tv), не по размеру экрана: табло в холле
  // открывают по ссылке с главной, а обычный ноутбук не должен попадать в ТВ сам.
  const tvMode = searchParams.get('mode') === 'tv' && largeScreen && !configOverride
  const configReady = !!(configOverride || fetchedConfig?.org)
  const updatedLabel = dataUpdatedAt
    ? t('board.tv.updated', { time: boardClock(new Date(dataUpdatedAt), timeZone, true) })
    : t('board.tv.loading')
  const interrupted = boardError || (!!dataUpdatedAt && now.getTime() - dataUpdatedAt > 120_000)

  const config = configOverride ?? (fetchedConfig?.org ? fetchedConfig : defaultBoardConfig)
  const lang: 'ru' | 'uz' = i18n.language?.startsWith('uz') ? 'uz' : 'ru'
  const loc = (lt: LocalizedText) => lt?.[lang] || lt?.ru || ''

  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), 1000)
    return () => clearInterval(id)
  }, [])
  // A9-P3-19 (класс ARCH-116): часы/дата/«сегодня» — стенка display-зоны
  // объекта (useDisplayTz + Intl), а не зоны браузера. `now` остаётся
  // инстантом — для «прошло N минут».

  const dateLabel = boardDate(now, timeZone, t)

  // Elapsed time helper — FE-035: takes the tracked `now` so it stays pure in
  // render (no impure Date.now() call; React Compiler no longer flags it).
  function elapsed(iso: string, now: Date) {
    const diff = Math.max(0, (now.getTime() - new Date(iso).getTime()) / 1000)
    if (!Number.isFinite(diff)) return t('board.tv.noData')
    if (diff < 3600) return t('board.elapsed.min', { count: Math.round(diff / 60) })
    if (diff < 86400) return t('board.elapsed.hours', { count: Math.round(diff / 3600) })
    return t('board.elapsed.days', { count: Math.round(diff / 86400) })
  }

  const statusCounts = board?.status_counts ?? {}
  const totalActive = ['Новая', 'В работе', 'Закуп', 'Уточнение'].reduce((s, k) => s + (statusCounts[k] ?? 0), 0)
  // Та же цифра, что на главной жителей: решённые за бизнес-месяц (бэк фильтрует по completed_at).
  const totalDone = board?.completed_month ?? 0

  const activeRequests = board?.active_requests ?? []

  const today = boardDay(now, timeZone)

  const avgResH = board?.avg_resolution_hours != null
    ? board.avg_resolution_hours.toFixed(1)
    : t('board.tv.noData')

  // Среднее арифметическое оценок жителей (1–5) при приёмке заявок.
  // Без оценок честно показываем «—», а не выдуманное число.
  const avgRating = board?.avg_rating ?? null
  const satisfactionVal = avgRating != null ? avgRating.toFixed(1) : t('board.tv.noRatings')
  const satisfactionPct = avgRating != null ? Math.round((avgRating / 5) * 100) : 0
  const starFill = avgRating != null ? Math.min(5, Math.round(avgRating)) : 0

  // ── Editable content from board config ──────────────────────────────────────
  const dispatchText = `${loc(config.contacts.dispatch_label)}: ${config.contacts.dispatch_phone}`
  const botText = `${loc(config.bot.label)}: @${config.bot.username}`

  if (tvMode) {
    return <ResidentBoardTv board={board} config={configReady ? config : undefined} now={now} updatedAt={dataUpdatedAt} isError={boardError} configError={configError} />
  }
  // Never show example announcements/phone numbers while the config is unavailable.
  if (!configReady) return <div className="rb-unavailable" style={{ padding: 32, background: '#f5f5f5', color: '#20252a', minHeight: '100vh' }}><h1>{brand.displayName}</h1><p>{t(configError ? 'board.tv.configUnavailable' : 'board.tv.loading')}</p></div>

  // ── Modules ─────────────────────────────────────────────────────────────────
  const cardStyle: React.CSSProperties = { background: '#fff', border: '1px solid rgba(0,0,0,0.06)', borderRadius: 16, boxShadow: '0 1px 3px rgba(0,0,0,0.04),0 4px 16px rgba(0,0,0,0.04)', overflow: 'hidden' }
  const headerStyle: React.CSSProperties = { padding: '20px 28px', borderBottom: '1px solid rgba(0,0,0,0.06)', background: '#f0ede6' }
  const titleStyle: React.CSSProperties = { fontFamily: "'Sora',sans-serif", fontWeight: 700, fontSize: '1.1rem' }

  const statsModule = (
    <div key="stats" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: 16 }}>
      {([
        { icon: '\u{1F4CB}', iconBg: '#eff3ff', label: t('board.stats.activeRequests'),
          render: () => <span style={{ fontFamily: "'IBM Plex Mono',monospace", fontWeight: 700, fontSize: '2rem', letterSpacing: '-0.03em', lineHeight: 1, color: '#2563eb' }}>{board ? totalActive : t('board.tv.noData')}</span> },
        { icon: '✅', iconBg: '#ecfdf5', label: t('board.stats.completedMonth'),
          render: () => <span style={{ fontFamily: "'IBM Plex Mono',monospace", fontWeight: 700, fontSize: '2rem', letterSpacing: '-0.03em', lineHeight: 1, color: '#059669' }}>{board ? totalDone : t('board.tv.noData')}</span> },
        { icon: '⏱', iconBg: '#fef9e7', label: t('board.stats.avgResolution'),
          render: () => <span style={{ fontFamily: "'IBM Plex Mono',monospace", fontWeight: 700, fontSize: '2rem', letterSpacing: '-0.03em', lineHeight: 1, color: '#d97706' }}>{avgResH}{board?.avg_resolution_hours != null && <span style={{ fontSize: '1rem', color: '#6b7280' }}> {t('analytics.h')}</span>}</span> },
        { icon: '\u{1F465}', iconBg: '#f3f0ff', label: t('board.stats.specialistsOnShift'),
          render: () => <span style={{ fontFamily: "'IBM Plex Mono',monospace", fontWeight: 700, fontSize: '2rem', letterSpacing: '-0.03em', lineHeight: 1, color: '#7c3aed' }}>{board?.active_executors ?? t('board.tv.noData')}</span> },
      ] as const).map(tile => (
        <div key={tile.label} className="rb-stat-tile" style={{ background: '#fff', border: '1px solid rgba(0,0,0,0.06)', borderRadius: 16, padding: '24px 28px', boxShadow: '0 1px 3px rgba(0,0,0,0.04),0 4px 16px rgba(0,0,0,0.04)', display: 'flex', alignItems: 'center', gap: 20, transition: 'transform 0.2s,box-shadow 0.2s', cursor: 'default' }}>
          <div style={{ width: 56, height: 56, borderRadius: 14, background: tile.iconBg, display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: '1.6rem', flexShrink: 0 }}>{tile.icon}</div>
          <div>
            {tile.render()}
            <div style={{ fontSize: '0.85rem', color: '#6b7280', marginTop: 4, fontWeight: 600 }}>{tile.label}</div>
          </div>
        </div>
      ))}
    </div>
  )

  const requestsModule = (
    <div key="requests" style={cardStyle}>
      <div style={{ ...headerStyle, display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
        <div style={{ ...titleStyle, letterSpacing: '-0.01em' }}>{t('board.sections.currentRequests')}</div>
        <div style={{ fontFamily: "'IBM Plex Mono',monospace", fontSize: '0.75rem', fontWeight: 700, padding: '4px 12px', borderRadius: 20, background: '#eff3ff', color: '#2563eb' }}>{t('board.sections.activeCount', { count: totalActive })}</div>
      </div>
      {/* Narrow screens wrap status tiles and request columns via the responsive styles below. */}
      <div className="rb-mobile-requests" style={{ padding: '20px 0', overflowX: 'auto', WebkitOverflowScrolling: 'touch' }}>
        <div className="rb-mobile-pipeline-inner" style={{ minWidth: 720, padding: '0 28px' }}>
          <div className="rb-mobile-stages" style={{ display: 'flex', alignItems: 'center', gap: 4, marginBottom: 20 }}>
            {PIPELINE_STATUSES.map((step, i) => (
              <div key={step.status} style={{ display: 'contents' }}>
                <div style={{ flex: 1, textAlign: 'center', padding: '14px 8px', borderRadius: 10, background: step.bg, color: step.color }}>
                  <span style={{ fontFamily: "'IBM Plex Mono',monospace", fontSize: '1.4rem', fontWeight: 700, display: 'block', marginBottom: 4 }}>{board ? statusCounts[step.status] ?? 0 : t('board.tv.noData')}</span>
                  <span style={{ fontSize: '0.7rem', fontWeight: 700, opacity: 0.8 }}>{t(`board.pipeline.${step.key}`)}</span>
                </div>
                {i < PIPELINE_STATUSES.length - 1 && <span style={{ color: '#9ca3af', fontSize: '1.2rem', flexShrink: 0 }}>{'→'}</span>}
              </div>
            ))}
          </div>
          <div className="rb-mobile-columns" style={{ display: 'grid', gridTemplateColumns: 'repeat(6, 1fr)' }}>
            {PIPELINE_STATUSES.map((step, i) => {
              const colReqs = activeRequests.filter(r => r.status === step.status)
              return (
                <div key={step.status} data-status={t(`board.pipeline.${step.key}`)} style={{ padding: '0 10px', borderRight: i < PIPELINE_STATUSES.length - 1 ? '1px solid rgba(0,0,0,0.07)' : 'none' }}>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                    {colReqs.length === 0 ? (
                      <div style={{ textAlign: 'center', padding: '14px 4px', color: '#cbd5e1', fontSize: '0.85rem' }}>{'—'}</div>
                    ) : colReqs.map((req, i) => {
                      const catIcon = CATEGORY_ICONS[req.category] ?? '\u{1F4CB}'
                      return (
                        // FE-037: PublicBoardRequest is anonymized (no id/number).
                        // created_at is minute-precision (A12-P3-01), so two
                        // same-category requests can collide — index disambiguates.
                        <div key={`${req.created_at}-${req.category}-${i}`} className="rb-req-row" style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid rgba(0,0,0,0.06)', borderLeft: `3px solid ${step.color}`, transition: 'background 0.15s', cursor: 'default' }}>
                          <div style={{ fontSize: '0.84rem', fontWeight: 600, color: '#1a1a1a', lineHeight: 1.3 }}>{catIcon} {tCategory(req.category, t)}</div>
                          <div style={{ fontFamily: "'IBM Plex Mono',monospace", fontSize: '0.72rem', color: '#9ca3af', marginTop: 4 }}>{elapsed(req.created_at, now)}</div>
                        </div>
                      )
                    })}
                  </div>
                </div>
              )
            })}
          </div>
        </div>
      </div>
    </div>
  )

  const announcementsModule = (
    <div key="announcements" style={cardStyle}>
      <div style={{ ...headerStyle, display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
        <div style={titleStyle}>{t('board.sections.announcements')}</div>
        <div style={{ fontFamily: "'IBM Plex Mono',monospace", fontSize: '0.75rem', fontWeight: 700, padding: '4px 12px', borderRadius: 20, background: '#fef9e7', color: '#d97706' }}>{t('board.sections.important')}</div>
      </div>
      <div style={{ padding: '20px 28px', display: 'flex', flexDirection: 'column', gap: 12 }}>
        {config.announcements.filter(a => loc(a.title)).map(ann => (
          <div key={ann.id} className="rb-ann" style={{ display: 'flex', gap: 16, padding: '18px 20px', borderRadius: 10, border: '1px solid rgba(0,0,0,0.06)', transition: 'box-shadow 0.2s' }}>
            <div style={{ width: 44, height: 44, borderRadius: 12, background: ann.important ? '#fef2f2' : '#eff3ff', display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: '1.3rem', flexShrink: 0 }}>{ann.icon}</div>
            <div style={{ flex: 1 }}>
              <div style={{ fontFamily: "'Sora',sans-serif", fontWeight: 700, fontSize: '0.95rem', marginBottom: 4 }}>{loc(ann.title)}</div>
              {loc(ann.text) && <div style={{ fontSize: '0.85rem', color: '#6b7280', lineHeight: 1.5 }}>{loc(ann.text)}</div>}
              <div style={{ fontFamily: "'IBM Plex Mono',monospace", fontSize: '0.72rem', color: '#9ca3af', marginTop: 6 }}>{t('board.sections.published')} {boardPublished(ann.published_at, timeZone)}</div>
            </div>
          </div>
        ))}
      </div>
    </div>
  )

  const ratingModule = (
    <div key="rating" style={cardStyle}>
      <div style={headerStyle}>
        <div style={titleStyle}>{t('board.sections.residentRating')}</div>
      </div>
      <div style={{ padding: '20px 28px', textAlign: 'center' }}>
        <div style={{ fontFamily: "'IBM Plex Mono',monospace", fontWeight: 800, fontSize: '3.5rem', color: 'var(--board-green)', letterSpacing: '-0.04em', lineHeight: 1 }}>{satisfactionVal}</div>
        <div style={{ fontSize: '1.5rem', margin: '8px 0', letterSpacing: 4 }}>{'★'.repeat(starFill)}{'☆'.repeat(5 - starFill)}</div>
        <div style={{ fontSize: '0.85rem', color: '#6b7280', fontWeight: 600 }}>{t('board.sections.avgAcceptanceRating')}</div>
        <div style={{ width: '80%', margin: '16px auto 0', height: 8, background: '#f0ede6', borderRadius: 4, overflow: 'hidden' }}>
          <div style={{ height: '100%', borderRadius: 4, background: 'linear-gradient(90deg,var(--board-green),#059669)', width: `${satisfactionPct}%` }} />
        </div>
      </div>
    </div>
  )

  const hoursModule = (
    <div key="hours" style={cardStyle}>
      <div style={headerStyle}>
        <div style={titleStyle}>{t('board.sections.workingHours')}</div>
      </div>
      {/* The week wraps into two columns on a phone. */}
      <div className="rb-mobile-hours" style={{ paddingTop: 20, overflowX: 'auto', WebkitOverflowScrolling: 'touch' }}>
        <div className="rb-mobile-hours-inner" style={{ minWidth: 560, padding: '0 28px' }}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(7,1fr)', gap: 8, textAlign: 'center' }}>
            {config.working_hours.map((d) => (
              <div key={d.day}>
                <div style={{ fontFamily: "'Sora',sans-serif", fontWeight: 700, fontSize: '0.78rem', color: d.day === today ? 'var(--board-green)' : '#6b7280', marginBottom: 6 }}>{t(`days.short.${d.day}`)}</div>
                <div style={{ fontFamily: "'IBM Plex Mono',monospace", fontSize: '0.75rem', fontWeight: 600, padding: '8px 4px', borderRadius: 8, background: d.day === today ? '#e8f5ef' : '#f0ede6', color: d.day === today ? 'var(--board-green)' : '#1a1a1a', border: `2px solid ${d.day === today ? 'var(--board-green)' : 'transparent'}` }}>
                  {d.closed ? t('board.tv.closed') : `${hm(d.open)}–${hm(d.close)}`}
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>
      <div style={{ padding: '0 28px 20px' }}>
        <div style={{ textAlign: 'center', marginTop: 16, padding: 12, background: '#fef2f2', borderRadius: 10, fontSize: '0.85rem', fontWeight: 600, color: '#dc2626' }}>
          {'\u{1F4DE}'} {loc(config.contacts.emergency)}
        </div>
        <div style={{ textAlign: 'center', marginTop: 10, fontSize: '0.82rem', color: '#6b7280' }}>
          {'\u{1F4F1}'} {botText}
        </div>
      </div>
    </div>
  )

  const MODULES: Record<string, React.ReactNode> = {
    stats: statsModule,
    requests: requestsModule,
    announcements: announcementsModule,
    rating: ratingModule,
    hours: hoursModule,
    // Настройки приходят props'ами, а не вторым useBoardConfig() внутри модуля:
    // здесь уже есть `config`, включая `configOverride` из редактора витрины —
    // значит превью в редакторе сразу отражает правку лимита/заголовка.
    ...(WORK_REPORTS_ENABLED
      ? { workreports: <WorkReportsModule limit={config.work_reports?.limit} title={loc(config.work_reports?.title as LocalizedText)} /> }
      : {}),
    // Виджет статусов лифтов (T16, Р16) — DARK за VITE_ELEVATORS_ENABLED.
    ...(isElevatorsEnabled()
      ? { elevators: <ElevatorsBoardModule title={loc(config.elevators?.title as LocalizedText)} /> }
      : {}),
  }

  return (
    <div style={{ fontFamily: "'Nunito', sans-serif", background: '#f5f5f5', color: '#1a1a1a', minHeight: '100vh', overflowX: 'hidden' }}>

      <style>{`
        /* FE-040: @import for Sora/Nunito/IBM Plex Mono moved to index.html
           (it re-injected and render-blocked on every render here). */
        @keyframes ticker { 0% { transform: translateX(100vw); } 100% { transform: translateX(-100%); } }

        .rb-req-row:hover { background: #f0ede6 !important; }
        .rb-ann:hover { box-shadow: 0 4px 24px rgba(0,0,0,0.08) !important; }
        .rb-stat-tile:hover { transform: translateY(-2px); box-shadow: 0 4px 24px rgba(0,0,0,0.08) !important; }
        /* Пара блоков (два соседних 'half') — 2 колонки, на узком экране в 1. */
        .rb-pair { display: grid; grid-template-columns: 1fr 1fr; gap: 24px; align-items: start; }
        .rb-pair > * { min-width: 0; }
        @media (prefers-reduced-motion: reduce) { .rb-ticker span { animation: none !important; transform: none !important; } }
        @media (max-width: 900px) {
          .rb-pair { grid-template-columns: 1fr; }
          .rb-header { padding: 16px !important; gap: 12px !important; flex-wrap: wrap; position: static !important; }
          .rb-header > div:last-child { width: 100%; text-align: left !important; }
          .rb-modules { padding: 16px !important; }
          .rb-stat-tile { padding: 16px !important; gap: 12px !important; flex-direction: column; align-items: flex-start !important; }
          .rb-stat-tile > div:last-child { min-width: 0; max-width: 100%; }
          .rb-stat-tile span { font-size: 1.5rem !important; overflow-wrap: anywhere; }
          .rb-stat-tile > div:first-child { width: 40px !important; height: 40px !important; }
          .rb-mobile-requests, .rb-mobile-hours { overflow-x: visible !important; }
          .rb-mobile-pipeline-inner, .rb-mobile-hours-inner { min-width: 0 !important; padding: 0 12px !important; }
          .rb-mobile-stages { display: grid !important; grid-template-columns: repeat(3,minmax(0,1fr)); gap: 8px !important; }
          .rb-mobile-stages > div > span { display: none; }
          .rb-mobile-columns { grid-template-columns: repeat(2,minmax(0,1fr)) !important; gap: 20px 4px; }
          .rb-mobile-columns > div:before { content: attr(data-status); display: block; margin-bottom: 8px; font-weight: 700; }
          .rb-mobile-hours-inner > div { grid-template-columns: repeat(2,minmax(0,1fr)) !important; gap: 12px !important; }
          .rb-ticker { display: none; }
        }
      `}</style>

      {/* Ticker */}
      <div className="rb-ticker" style={{ background: 'var(--board-green)', color: '#fff', padding: '10px 0', overflow: 'hidden', whiteSpace: 'nowrap' }}>
        <span style={{ display: 'inline-block', animation: 'ticker 34s linear infinite', fontWeight: 600, fontSize: '0.9rem', letterSpacing: '0.02em' }}>
          {'\u{1F4CB}'} {t('board.ticker.newRequests')}
          <span style={DOT} />
          {'\u{1F527}'} {t('board.ticker.specialistsWorking', { count: board?.active_executors ?? '…' })}
          <span style={DOT} />
          {'✅'} {t('board.stats.completedMonth')}: {board ? totalDone : t('board.tv.noData')}
          <span style={DOT} />
          {'\u{1F4DE}'} {dispatchText}
          <span style={DOT} />
          {'\u{1F4F1}'} {botText}
          <span style={DOT} />
        </span>
      </div>

      {/* Header */}
      <header className="rb-header" style={{ background: '#fff', borderBottom: '1px solid rgba(0,0,0,0.06)', padding: '24px 48px', display: 'flex', alignItems: 'center', gap: 24, boxShadow: '0 1px 3px rgba(0,0,0,0.04),0 4px 16px rgba(0,0,0,0.04)', position: 'sticky', top: 0, zIndex: 50 }}>
        {brand.id === 'profk' ? (
          <img
            src={`${import.meta.env.BASE_URL}${brand.logoMark}`}
            alt={brand.displayName}
            style={{ width: 52, height: 52, flexShrink: 0 }}
          />
        ) : (
          <div style={{ width: 52, height: 52, background: 'var(--board-green)', borderRadius: 14, display: 'flex', alignItems: 'center', justifyContent: 'center', fontFamily: "'Sora',sans-serif", fontWeight: 800, fontSize: '1.3rem', color: '#fff', flexShrink: 0 }}>{brand.boardBadge}</div>
        )}
        <div style={{ flex: 1 }}>
          <div style={{ fontFamily: "'Sora',sans-serif", fontWeight: 700, fontSize: '1.4rem', color: '#1a1a1a', letterSpacing: '-0.02em' }}>{loc(config.org.name)}</div>
          <div style={{ fontSize: '0.85rem', color: '#9ca3af', marginTop: 2 }}>{loc(config.org.subtitle)}</div>
        </div>
        {largeScreen && !configOverride && (
          <Link to="?mode=tv" title={t('home.tvViewHint')} style={{ fontFamily: "'IBM Plex Mono',monospace", fontSize: '0.8rem', fontWeight: 700, color: '#2563eb', textDecoration: 'none', border: '1px solid rgba(37,99,235,0.3)', borderRadius: 10, padding: '8px 14px' }}>
            {t('home.tvView')}
          </Link>
        )}
        <div style={{ textAlign: 'right' }}>
          <div style={{ fontFamily: "'IBM Plex Mono',monospace", fontWeight: 700, fontSize: '2rem', color: '#1a1a1a', letterSpacing: '-0.02em', lineHeight: 1 }}>{boardClock(now, timeZone)}</div>
          <div style={{ fontSize: '0.85rem', color: '#6b7280', marginTop: 4 }}>{dateLabel}</div>
        </div>
      </header>

      {/* Modules — rendered in layout order; two adjacent 'half' blocks pair
          into one 2-column row (groupBoardRows), everything else full-width. */}
      <div className="rb-modules" style={{ padding: '32px 48px', display: 'flex', flexDirection: 'column', gap: 24, maxWidth: 1600, margin: '0 auto' }}>
        {groupBoardRows(config.layout.filter(item => item.visible && MODULES[item.id]))
          .map(row => row.length === 2
            ? <div key={row[0].id} className="rb-pair">{row.map(item => MODULES[item.id])}</div>
            : MODULES[row[0].id])}
      </div>

      {/* Footer */}
      <footer style={{ padding: '20px 48px', textAlign: 'center', color: '#9ca3af', fontSize: '0.82rem', borderTop: '1px solid rgba(0,0,0,0.06)', background: '#fff' }}>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
          <span style={{ width: 8, height: 8, borderRadius: '50%', background: '#059669', display: 'inline-block' }} />
          {interrupted ? t(dataUpdatedAt ? 'board.tv.interrupted' : 'board.tv.unavailable') : updatedLabel}{interrupted && dataUpdatedAt > 0 && ` · ${updatedLabel}`}{configError && ` · ${t('board.tv.configUnavailable')}`}
        </span>
      </footer>
    </div>
  )
}
