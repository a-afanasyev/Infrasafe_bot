# syntax=docker/dockerfile:1.6
# Node 24 (как в CI): react-router 8 требует engines node >=22.22.0, Vite 7 —
# >=20.19. engine-strict у нас выключен, так что на node:20 сборка пока лишь
# ругалась бы EBADENGINE — но образ фронта в CI не собирается, и рассинхрон
# всплыл бы только на прод-хосте.
FROM node:24-alpine@sha256:ebfe2f90462722a7a4de65e91990e97fe0d401c70e0e762c5b53302f905ec1c1 AS builder
WORKDIR /app
COPY package*.json ./
RUN --mount=type=cache,target=/root/.npm npm ci
COPY . .
# Telegram login-widget bot username — build-time (Vite инлайнит import.meta.env
# в бандл). Дефолт = прод infrasafe.uz; profk.uz передаёт profkbot через compose.
ARG VITE_BOT_USERNAME=infrasafebot
ENV VITE_BOT_USERNAME=$VITE_BOT_USERNAME
# Brand variant — build-time (Vite инлайнит import.meta.env; плагин
# transformIndexHtml читает process.env.VITE_BRAND для шрифтов/favicon/manifest).
# Дефолт = infrasafe (тёмная тема). profk.uz передаёт profk через compose.
ARG VITE_BRAND=infrasafe
ENV VITE_BRAND=$VITE_BRAND
# DARK-гейт нативного раздела «Учёт ресурсов» — build-time. Пусто = OFF (пункт
# меню и роут не монтируются). Включение: --build-arg VITE_RESOURCES_ENABLED=true
# ПОСЛЕ того как партнёрский edge начнёт проксировать /uk/api/resource/* + минтинг.
ARG VITE_RESOURCES_ENABLED=
ENV VITE_RESOURCES_ENABLED=$VITE_RESOURCES_ENABLED
# DARK-гейт визуального модуля «Отчёты о работах» (before/after фото) — build-time.
# Пусто = OFF (модуль табло, роут архива и пункт меню не монтируются). Включение:
# --build-arg VITE_WORK_REPORTS_ENABLED=true (согласованно с backend WORK_REPORTS_ENABLED).
ARG VITE_WORK_REPORTS_ENABLED=
ENV VITE_WORK_REPORTS_ENABLED=$VITE_WORK_REPORTS_ENABLED
# DARK-гейт модуля «Лифты» (реестр/карточка/календарь/конфиг в дашборде) — build-time.
# Пусто = OFF (роуты и пункт меню не монтируются). Включение:
# --build-arg VITE_ELEVATORS_ENABLED=true (согласованно с backend ELEVATORS_ENABLED).
ARG VITE_ELEVATORS_ENABLED=
ENV VITE_ELEVATORS_ENABLED=$VITE_ELEVATORS_ENABLED
# Модуль «Уборка» (согласованно с backend CLEANING_ENABLED).
ARG VITE_CLEANING_ENABLED=
ENV VITE_CLEANING_ENABLED=$VITE_CLEANING_ENABLED
# Модуль «Паспорт дома» — DARK по умолчанию (согласованно с backend PASSPORT_ENABLED).
ARG VITE_PASSPORT_ENABLED=
ENV VITE_PASSPORT_ENABLED=$VITE_PASSPORT_ENABLED
# Учёт материалов — DARK (согласованно с backend ACCOUNTING_MODE).
ARG VITE_ACCOUNTING_ENABLED=
ENV VITE_ACCOUNTING_ENABLED=$VITE_ACCOUNTING_ENABLED

# DARK-гейт раздела «Отключения» (мониторинг новостей): пусто = OFF.
# Включение: --build-arg VITE_NEWS_WATCH_ENABLED=true (согласованно с backend NEWS_WATCH_ENABLED).
ARG VITE_NEWS_WATCH_ENABLED=
ENV VITE_NEWS_WATCH_ENABLED=$VITE_NEWS_WATCH_ENABLED

# DARK-гейт раздела «Контроль платежей»: пусто = OFF (пункт меню не монтируется).
# Включение: --build-arg VITE_PAYMENTS_ENABLED=true — только там, где поднят
# overlay docker-compose.payments.yml и заявлен edge-префикс /api/v2/payment-control.
ARG VITE_PAYMENTS_ENABLED=
ENV VITE_PAYMENTS_ENABLED=$VITE_PAYMENTS_ENABLED
RUN npm run build

FROM nginx:1.27-alpine@sha256:65645c7bb6a0661892a8b03b89d0743208a18dd2f3f17a54ef4b76fb8e2f2a10
# A12-18: исправления безопасности ОС поверх закреплённого digest — иначе images-scan
# (CRITICAL с готовым исправлением) блокирует promote.
RUN apk upgrade --no-cache
COPY --from=builder /app/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY security-headers.conf /etc/nginx/security-headers.conf
EXPOSE 80
