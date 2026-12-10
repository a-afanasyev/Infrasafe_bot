-- Разовая подготовка БД `uk_accounting` в общем uk-postgres (design, развилка 1).
-- Запуск суперпользователем кластера, пароли — из окружения (Doppler):
--   psql -U <superuser> -d postgres -f accounting_service/provision.sql
-- Идемпотентно: повторный запуск (ротация паролей) ничего не ломает.
\set ON_ERROR_STOP on
\getenv owner_password ACCOUNTING_OWNER_PASSWORD
\getenv app_password ACCOUNTING_APP_PASSWORD

SELECT 'CREATE ROLE accounting_owner LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE'
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'accounting_owner') \gexec
SELECT 'CREATE ROLE accounting_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE'
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'accounting_app') \gexec
SELECT format('ALTER ROLE accounting_owner PASSWORD %L', :'owner_password') \gexec
SELECT format('ALTER ROLE accounting_app PASSWORD %L', :'app_password') \gexec

SELECT 'CREATE DATABASE uk_accounting OWNER accounting_owner'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'uk_accounting') \gexec
REVOKE ALL ON DATABASE uk_accounting FROM PUBLIC;
GRANT CONNECT ON DATABASE uk_accounting TO accounting_app;

\connect uk_accounting
-- PG15+: CREATE в public есть только у владельца БД; рантайм-роли — только USAGE.
GRANT USAGE ON SCHEMA public TO accounting_app;
-- Таблиц ещё нет (их создаёт accounting-migrate): базовые права «читать и
-- дописывать» для будущих таблиц; точные UPDATE/DELETE выдаёт миграция.
ALTER DEFAULT PRIVILEGES FOR ROLE accounting_owner IN SCHEMA public
  GRANT SELECT, INSERT ON TABLES TO accounting_app;
ALTER DEFAULT PRIVILEGES FOR ROLE accounting_owner IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO accounting_app;
GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA public TO accounting_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO accounting_app;
