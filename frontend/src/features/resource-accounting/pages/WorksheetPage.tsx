import { useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '../api/client';
import type {
  ObjectNode,
  Period,
  ResourceType,
  ValidationSummary,
  Worksheet,
} from '../api/types';
import { Empty, ErrorState, Loading } from '../components/DataState';
import { PeriodStatusBadge, ReadingStatusBadge } from '../components/StatusBadge';
import { Modal } from '../components/Modal';
import { formatNumber } from '../utils/format';
import { useResourceFormat } from '../utils/useResourceFormat';
import { type DraftRow, pruneSubmittedDrafts } from '../utils/drafts';
import { canEnterReadings, canReview } from '../auth/roles';
import { useResourceAuth } from '../auth/ResourceAuthContext';

function useDebounced<T>(value: T, delay: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), delay);
    return () => clearTimeout(timer);
  }, [value, delay]);
  return debounced;
}

function defaultMonth(): string {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`;
}

export function WorksheetPage({ entryMode = false }: { entryMode?: boolean } = {}) {
  const { t } = useTranslation();
  const { formatMonth } = useResourceFormat();
  const { role } = useResourceAuth();
  const queryClient = useQueryClient();

  const [selectedMonth, setSelectedMonth] = useState<string | null>(null);
  const [resourceType, setResourceType] = useState<'' | ResourceType>('');
  const [objectId, setObjectId] = useState('');
  const [search, setSearch] = useState('');
  const debouncedSearch = useDebounced(search, 300);
  const [drafts, setDrafts] = useState<Record<string, DraftRow>>({});
  const [createPeriodOpen, setCreatePeriodOpen] = useState(false);
  const [newMonth, setNewMonth] = useState(defaultMonth());
  const [actionError, setActionError] = useState<string | null>(null);

  const periodsQuery = useQuery({
    queryKey: ['periods'],
    queryFn: () => api<Period[]>('/v1/periods'),
  });

  const periods = useMemo(
    () => [...(periodsQuery.data ?? [])].sort((a, b) => b.month.localeCompare(a.month)),
    [periodsQuery.data],
  );

  // Контролёр (entryMode): работает только в открытом периоде, без переключения на прочие.
  const openMonth = periods.find((p) => p.status === 'open')?.month ?? null;
  const month = selectedMonth ?? (entryMode ? openMonth : periods[0]?.month) ?? null;
  const period = periods.find((p) => p.month === month) ?? null;
  const editable = Boolean(period && period.status === 'open' && canEnterReadings(role));

  const worksheetQuery = useQuery({
    queryKey: ['worksheet', month, resourceType, objectId],
    queryFn: () =>
      api<Worksheet>(`/v1/periods/${month}/worksheet`, {
        params: { resource_type: resourceType, object_id: objectId },
      }),
    enabled: Boolean(month),
  });

  const objectsQuery = useQuery({
    queryKey: ['objects', 'all'],
    queryFn: () => api<ObjectNode[]>('/v1/objects', { params: { status: 'active' } }),
    enabled: !entryMode, // контролёру объекты недоступны (403)
  });

  const canValidate = !entryMode && role !== 'resource_viewer';
  const validationQuery = useQuery({
    queryKey: ['validate', month],
    queryFn: () => api<ValidationSummary>(`/v1/periods/${month}/validate`, { method: 'POST' }),
    enabled: Boolean(month) && canValidate,
  });

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['worksheet'] });
    void queryClient.invalidateQueries({ queryKey: ['validate'] });
    void queryClient.invalidateQueries({ queryKey: ['periods'] });
  };

  const createPeriod = useMutation({
    mutationFn: (m: string) => api<Period>('/v1/periods', { method: 'POST', body: { month: m } }),
    onSuccess: (created) => {
      setCreatePeriodOpen(false);
      setSelectedMonth(created.month);
      invalidate();
    },
    onError: (e: Error) => setActionError(e.message),
  });

  const bulkSave = useMutation({
    mutationFn: (items: { meter_id: string; value: string; comment?: string | null }[]) =>
      api(`/v1/periods/${month}/readings/bulk`, {
        method: 'POST',
        body: {
          items: items.map((item) => ({
            meter_id: item.meter_id,
            value: item.value,
            comment: item.comment || null,
          })),
        },
      }),
    onSuccess: (_result, submitted) => {
      // AUD6-P2-10: setDrafts({}) стирал и правки, введённые пока запрос летел
      // (items захвачены в момент клика) — чистим только ушедшие в этот запрос.
      setDrafts((prev) => pruneSubmittedDrafts(prev, submitted));
      invalidate();
    },
    onError: (e: Error) => setActionError(e.message),
  });

  const transition = useMutation({
    mutationFn: (action: 'move-to-review' | 'reopen' | 'submit' | 'close') =>
      api(`/v1/periods/${month}/${action}`, { method: 'POST' }),
    onSuccess: invalidate,
    onError: (e: Error) => setActionError(e.message),
  });

  const rows = worksheetQuery.data?.rows ?? [];
  const filteredRows = useMemo(() => {
    const q = debouncedSearch.trim().toLowerCase();
    if (!q) return rows;
    return rows.filter((r) => r.meter_number.toLowerCase().includes(q));
  }, [rows, debouncedSearch]);

  const changedItems = useMemo(() => {
    const items: { meter_id: string; value: string; comment?: string | null }[] = [];
    for (const row of rows) {
      const draft = drafts[row.meter_id];
      if (!draft) continue;
      const current = row.reading?.value != null ? formatNumber(row.reading.value) : '';
      const draftValue = draft.value.trim();
      const currentComment = row.reading?.comment ?? '';
      // COR-12: сравниваем нормализованные числа, чтобы "123.0" vs "123.0000" не считалось изменением
      const valueChanged = formatNumber(draftValue) !== current;
      if (draftValue !== '' && (valueChanged || draft.comment !== currentComment)) {
        items.push({ meter_id: row.meter_id, value: draftValue, comment: draft.comment || null });
      }
    }
    return items;
  }, [rows, drafts]);

  const setDraft = (meterId: string, patch: Partial<DraftRow>, row: (typeof rows)[number]) => {
    setDrafts((prev) => {
      const existing = prev[meterId] ?? {
        value: row.reading?.value != null ? formatNumber(row.reading.value) : '',
        comment: row.reading?.comment ?? '',
      };
      return { ...prev, [meterId]: { ...existing, ...patch } };
    });
  };

  const v = validationQuery.data;
  const submitTitle = validationQuery.isError
    ? t('resourceAccounting.worksheet.submitValidationFailed')
    : !v
      ? t('resourceAccounting.worksheet.submitPendingValidation')
      : v.can_submit
        ? ''
        : t('resourceAccounting.worksheet.submitBlocked');

  return (
    <div>
      <div className="page-header">
        <h1>{t('resourceAccounting.worksheet.title')}</h1>
      </div>

      <div className="toolbar">
        {entryMode ? (
          <span className="field-inline">
            <span>{t('resourceAccounting.worksheet.period')}</span>
            <strong>
              {month ? formatMonth(month) : t('resourceAccounting.worksheet.noOpenPeriod')}
            </strong>
          </span>
        ) : (
          <label className="field-inline">
            <span>{t('resourceAccounting.worksheet.period')}</span>
            <select
              value={month ?? ''}
              onChange={(e) => {
                setSelectedMonth(e.target.value);
                setDrafts({});
              }}
            >
              {periods.length === 0 && <option value="">—</option>}
              {periods.map((p) => (
                <option key={p.id} value={p.month}>
                  {formatMonth(p.month)}
                </option>
              ))}
            </select>
          </label>
        )}
        {!entryMode && canEnterReadings(role) && (
          <button className="btn" onClick={() => setCreatePeriodOpen(true)}>
            {t('resourceAccounting.worksheet.createPeriod')}
          </button>
        )}
        <label className="field-inline">
          <span>{t('resourceAccounting.worksheet.resource')}</span>
          <select
            value={resourceType}
            onChange={(e) => setResourceType(e.target.value as '' | ResourceType)}
          >
            <option value="">{t('resourceAccounting.worksheet.all')}</option>
            <option value="electricity">{t('resourceAccounting.resourceTypes.electricity')}</option>
            <option value="cold_water">{t('resourceAccounting.resourceTypes.cold_water')}</option>
          </select>
        </label>
        {!entryMode && (
          <label className="field-inline">
            <span>{t('resourceAccounting.worksheet.object')}</span>
            <select value={objectId} onChange={(e) => setObjectId(e.target.value)}>
              <option value="">{t('resourceAccounting.worksheet.all')}</option>
              {(objectsQuery.data ?? []).map((o) => (
                <option key={o.id} value={o.id}>
                  {o.name}
                </option>
              ))}
            </select>
          </label>
        )}
        <input
          className="search-input"
          placeholder={t('resourceAccounting.worksheet.searchPlaceholder')}
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
        {editable && (
          <button
            className="btn btn-primary"
            disabled={changedItems.length === 0 || bulkSave.isPending}
            onClick={() => bulkSave.mutate(changedItems)}
          >
            {bulkSave.isPending
              ? t('resourceAccounting.worksheet.saving')
              : t('resourceAccounting.worksheet.saveAll', { n: changedItems.length })}
          </button>
        )}
      </div>

      {actionError && (
        <div className="form-error" role="alert">
          {actionError}
          <button className="btn btn-sm btn-ghost" onClick={() => setActionError(null)}>
            ×
          </button>
        </div>
      )}

      {period && !entryMode && (
        <div className="period-panel">
          <div className="period-panel-status">
            {t('resourceAccounting.worksheet.periodStatus')}{' '}
            <PeriodStatusBadge status={period.status} />
            {v && (
              <span className="period-panel-validation">
                {t('resourceAccounting.worksheet.validationSummary', {
                  entered: v.entered,
                  active: v.active_meters,
                  notEntered: v.not_entered,
                })}{' '}
                <span className="text-warning">
                  {t('resourceAccounting.worksheet.validationWarnings', {
                    n: v.by_status?.warning ?? 0,
                  })}
                </span>
                ,{' '}
                <span className="text-error">
                  {t('resourceAccounting.worksheet.validationErrors', { n: v.errors.length })}
                </span>
                {v.warnings_without_comment.length > 0 &&
                  t('resourceAccounting.worksheet.validationNoComment', {
                    n: v.warnings_without_comment.length,
                  })}
              </span>
            )}
            {validationQuery.isError && (
              <span className="period-panel-validation text-error">
                {t('resourceAccounting.worksheet.submitValidationFailed')}{' '}
                <button className="btn btn-sm" onClick={() => validationQuery.refetch()}>
                  {t('resourceAccounting.worksheet.validationRetry')}
                </button>
              </span>
            )}
          </div>
          <div className="period-panel-actions">
            {period.status === 'open' && canEnterReadings(role) && (
              <button
                className="btn btn-sm"
                disabled={transition.isPending}
                onClick={() => transition.mutate('move-to-review')}
              >
                {t('resourceAccounting.worksheet.toReview')}
              </button>
            )}
            {period.status === 'review' && canReview(role) && (
              <>
                <button
                  className="btn btn-sm"
                  disabled={transition.isPending}
                  onClick={() => transition.mutate('reopen')}
                >
                  {t('resourceAccounting.worksheet.returnToWork')}
                </button>
                <button
                  className="btn btn-sm btn-primary"
                  disabled={transition.isPending || validationQuery.isError || !v || !v.can_submit}
                  onClick={() => transition.mutate('submit')}
                  title={submitTitle}
                >
                  {t('resourceAccounting.worksheet.submit')}
                </button>
              </>
            )}
            {period.status === 'submitted' && canReview(role) && (
              <button
                className="btn btn-sm"
                disabled={transition.isPending}
                onClick={() => transition.mutate('close')}
              >
                {t('resourceAccounting.worksheet.closePeriod')}
              </button>
            )}
          </div>
        </div>
      )}

      {!month ? (
        <Empty
          text={
            entryMode
              ? t('resourceAccounting.worksheet.emptyNoOpenPeriod')
              : t('resourceAccounting.worksheet.emptyNoPeriods')
          }
        />
      ) : worksheetQuery.isLoading ? (
        <Loading />
      ) : worksheetQuery.isError ? (
        <ErrorState error={worksheetQuery.error} onRetry={() => worksheetQuery.refetch()} />
      ) : filteredRows.length === 0 ? (
        <Empty
          text={
            debouncedSearch
              ? t('resourceAccounting.worksheet.emptyNotFound')
              : t('resourceAccounting.worksheet.emptyNoMeters')
          }
        />
      ) : (
        <div className="table-wrap">
          <table className="table table-worksheet">
            <thead>
              <tr>
                <th>{t('resourceAccounting.worksheet.colNumber')}</th>
                <th>{t('resourceAccounting.worksheet.colMeter')}</th>
                <th>{t('resourceAccounting.worksheet.colObject')}</th>
                <th>{t('resourceAccounting.worksheet.colConsumers')}</th>
                <th className="num">{t('resourceAccounting.worksheet.colPrevious')}</th>
                <th className="num">{t('resourceAccounting.worksheet.colCurrent')}</th>
                <th className="num">{t('resourceAccounting.worksheet.colConsumption')}</th>
                <th>{t('resourceAccounting.worksheet.colStatus')}</th>
                <th>{t('resourceAccounting.worksheet.colComment')}</th>
              </tr>
            </thead>
            <tbody>
              {filteredRows.map((row) => {
                const draft = drafts[row.meter_id];
                const inputValue =
                  draft !== undefined
                    ? draft.value
                    : row.reading?.value != null
                      ? formatNumber(row.reading.value)
                      : '';
                const commentValue =
                  draft !== undefined ? draft.comment : (row.reading?.comment ?? '');
                // Снятый прибор виден с последним показанием, но не правится (A15-17).
                const rowEditable = editable && (row.meter_status ?? 'active') === 'active';
                return (
                  <tr key={row.meter_id}>
                    <td className="mono">{row.meter_number}</td>
                    <td>
                      <div>{row.meter_name}</div>
                      <div className="muted small">
                        {t(`resourceAccounting.resourceTypes.${row.resource_type}`)}, {row.unit}
                      </div>
                    </td>
                    <td>{row.primary_object_name}</td>
                    <td className="small">{row.consumers.join(', ') || '—'}</td>
                    <td className="num mono">{formatNumber(row.previous_value)}</td>
                    <td className="num">
                      {rowEditable ? (
                        <input
                          className="input-reading"
                          inputMode="decimal"
                          aria-label={t('resourceAccounting.worksheet.readingAria', {
                            number: row.meter_number,
                          })}
                          value={inputValue}
                          onChange={(e) => setDraft(row.meter_id, { value: e.target.value }, row)}
                        />
                      ) : (
                        <span className="mono">{formatNumber(row.reading?.value)}</span>
                      )}
                    </td>
                    <td className="num mono">{formatNumber(row.reading?.consumption)}</td>
                    <td>
                      <ReadingStatusBadge status={row.reading?.status ?? null} />
                      {row.reading?.validation_message && (
                        <div className="muted small">{row.reading.validation_message}</div>
                      )}
                    </td>
                    <td>
                      {rowEditable ? (
                        <input
                          className="input-comment"
                          aria-label={t('resourceAccounting.worksheet.commentAria', {
                            number: row.meter_number,
                          })}
                          value={commentValue}
                          onChange={(e) => setDraft(row.meter_id, { comment: e.target.value }, row)}
                        />
                      ) : (
                        <span className="small">{row.reading?.comment ?? '—'}</span>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {createPeriodOpen && (
        <Modal
          title={t('resourceAccounting.worksheet.createPeriod')}
          onClose={() => setCreatePeriodOpen(false)}
        >
          <label className="field">
            <span>{t('resourceAccounting.worksheet.month')}</span>
            <input
              type="month"
              value={newMonth}
              onChange={(e) => setNewMonth(e.target.value)}
            />
          </label>
          <div className="modal-actions">
            <button className="btn" onClick={() => setCreatePeriodOpen(false)}>
              {t('resourceAccounting.worksheet.cancel')}
            </button>
            <button
              className="btn btn-primary"
              disabled={!/^\d{4}-\d{2}$/.test(newMonth) || createPeriod.isPending}
              onClick={() => createPeriod.mutate(newMonth)}
            >
              {t('resourceAccounting.worksheet.create')}
            </button>
          </div>
        </Modal>
      )}
    </div>
  );
}
