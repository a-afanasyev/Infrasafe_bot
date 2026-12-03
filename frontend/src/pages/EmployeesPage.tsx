import { useEffect, useMemo, useState, useCallback } from 'react'
import { useTranslation } from 'react-i18next'
import { usePersonName } from '../hooks/usePersonName'
import { useTopbar } from '../contexts/topbar'
import {
  useEmployeesPage,
  usePendingStaff,
  useActivateEmployee,
  useDeclineEmployee,
  useBlockEmployee,
  useUnblockEmployee,
  useApproveEmployee,
} from '../hooks/useEmployees'
import type { EmployeeBrief } from '../hooks/useEmployees'
import StaffCard from '../components/employees/StaffCard'
import StaffTable from '../components/employees/StaffTable'
import DeletedEmployeesList from '../components/employees/DeletedEmployeesList'
import DeleteEmployeeModal from '../components/employees/DeleteEmployeeModal'
import AddEmployeeModal from '../components/employees/AddEmployeeModal'
import PendingApprovalCard from '../components/employees/PendingApprovalCard'
import EmptyState from '../components/shared/EmptyState'
import LoadingSpinner from '../components/shared/LoadingSpinner'
import AssignRequestModal from '../components/employees/AssignRequestModal'
import { SPEC_COLORS, getSpecDisplay } from '../utils/employeeUtils'
import { SPECIALIZATIONS } from '@/constants/specializations'
import ConfirmDialog from '../components/shared/ConfirmDialog'
import { usePageTitle } from '../hooks/usePageTitle'
import { Button } from '@/components/ui/button'
import TopbarSearch from '../components/shared/TopbarSearch'
import { cn } from '@/lib/utils'
import AccessPagination from '../components/access/AccessPagination'
import { useTableSort } from '../hooks/useTableSort'
import {
  EMPLOYEE_COLUMNS,
  EMPLOYEES_SORT_STORAGE_KEY,
} from '../components/employees/employeeSortColumns'

const PAGE_SIZE = 50
/** Плиткам нужен только размер выборки — строки не забираем. */
const COUNT_ONLY = { limit: 1, offset: 0 }

export default function EmployeesPage() {
  const { t } = useTranslation()
  const { full: fullName } = usePersonName()
  usePageTitle(t('nav.employees'))
  const { setActions, clearActions } = useTopbar()
  const [roleFilter, setRoleFilter] = useState<string>('all')
  const [statusFilter, setStatusFilter] = useState<string>('all')
  const [specFilter, setSpecFilter] = useState<string>('all')
  const [search, setSearch] = useState<string>('')
  const [viewMode, setViewMode] = useState<'tile' | 'table'>(() => {
    try {
      const stored = localStorage.getItem('employees_view_mode')
      return (stored === 'tile' || stored === 'table') ? stored : 'tile'
    } catch { return 'tile' }
  })

  useEffect(() => {
    try { localStorage.setItem('employees_view_mode', viewMode) } catch { /* localStorage недоступен — режим отображения не персистим */ }
  }, [viewMode])

  const apiFilters: Record<string, string | boolean | undefined> = {
    ...(roleFilter !== 'all' ? { role: roleFilter } : {}),
    ...(statusFilter === 'on_shift' ? { has_active_shift: true } : {}),
    ...(statusFilter === 'verified' || statusFilter === 'rejected' ? { verification_status: statusFilter } : {}),
    ...(specFilter !== 'all' ? { specialization: specFilter } : {}),
  }

  const [offset, setOffset] = useState(0)
  // Любое сужение выборки возвращает на первую страницу: иначе третья страница
  // прежней выдачи попадает в новую, и менеджер видит пустой экран при непустом
  // результате. Сброс — в обработчиках, не в эффекте (каскадный ререндер).
  // Обработчики написаны по одному, без обобщённой обёртки: компилятор React
  // на дженерик-стрелке в теле компонента перестаёт разбирать мемоизацию
  // соседнего useMemo и валит сборку.
  const onRoleChange = (value: string) => { setRoleFilter(value); setOffset(0) }
  const onStatusChange = (value: string) => { setStatusFilter(value); setOffset(0) }
  const onSpecChange = (value: string) => { setSpecFilter(value); setOffset(0) }
  // Поиск сбрасывает страницу иначе: его узел мемоизирован БЕЗ зависимости от
  // текста (иначе поле теряет символы, см. ниже), поэтому подменять там
  // обработчик нельзя. Правим состояние при смене входа — штатный приём React.
  const [searchAtPage, setSearchAtPage] = useState(search)
  if (searchAtPage !== search) {
    setSearchAtPage(search)
    setOffset(0)
  }

  const sort = useTableSort<EmployeeBrief>(EMPLOYEE_COLUMNS, EMPLOYEES_SORT_STORAGE_KEY)
  const { data: page, isLoading, isError } = useEmployeesPage(
    apiFilters,
    search || undefined,
    { limit: PAGE_SIZE, offset },
    sort.queryParams,
  )
  const employees = page?.items ?? []
  // Смена сортировки возвращает на первую страницу: иначе пользователь остался
  // бы на «странице 3» уже другого списка.
  const sortWithReset = {
    ...sort,
    toggle: (columnId: string) => {
      sort.toggle(columnId)
      setOffset(0)
    },
  }

  const [addModalOpen, setAddModalOpen] = useState(false)
  const [assignTarget, setAssignTarget] = useState<EmployeeBrief | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<EmployeeBrief | null>(null)
  const [confirmState, setConfirmState] = useState<{
    open: boolean
    title: string
    description: string
    onConfirm: () => void
  }>({ open: false, title: '', description: '', onConfirm: () => {} })

  // Очередь активации: pending-стафф (менеджеры + исполнители) по status,
  // отдельным фидом — основной список /employees остаётся executor-scoped.
  const { data: pendingStaff = [] } = usePendingStaff()
  const activateEmployee = useActivateEmployee()
  const declineEmployee = useDeclineEmployee()
  const blockEmployee = useBlockEmployee()
  const unblockEmployee = useUnblockEmployee()
  // Верификация личности сотрудника (verification_status). Кнопка живёт в
  // StaffCard и звала `onVerify?.(employee)` — проп сюда не был проброшен, и
  // опциональная цепочка делала клик пустым: ни запроса, ни ошибки.
  const approveEmployee = useApproveEmployee()

  // AUD8-FE-03: `t` в зависимостях обязателен — иначе после смены языка диалог
  // блокировки открывался на прежнем языке (замыкание держало старый `t`).
  const handleBlockToggle = useCallback((e: EmployeeBrief) => {
    const empName = fullName(e, `#${e.id}`)
    const isBlocked = e.status === 'blocked'
    setConfirmState({
      open: true,
      title: isBlocked ? t('employees.unblockConfirm') : t('employees.blockConfirm'),
      description: isBlocked
        ? t('employees.unblockConfirmDesc', { name: empName })
        : t('employees.blockConfirmDesc', { name: empName }),
      onConfirm: () => {
        if (isBlocked) {
          unblockEmployee.mutate(e.id)
        } else {
          blockEmployee.mutate(e.id)
        }
      },
    })
  }, [blockEmployee, unblockEmployee, fullName, t])

  // Все плитки считаются по ВСЕЙ выборке, а не по загруженной странице.
  // Раньше здесь стояло `employees.length`, и при упёршемся в лимит списке
  // «Всего» показывало размер страницы. Считать по странице только часть плиток
  // ещё хуже: рядом с честным «Всего 137» соседнее «На смене 4» читалось бы как
  // факт обо всех 137 и менялось бы от клика по заголовку таблицы.
  const onShiftPage = useEmployeesPage({ ...apiFilters, has_active_shift: true }, search || undefined, COUNT_ONLY)
  const verifiedPage = useEmployeesPage({ ...apiFilters, verification_status: 'verified' }, search || undefined, COUNT_ONLY)
  const total = page?.total ?? 0
  const onShift = onShiftPage.data?.total ?? 0
  const pending = pendingStaff.length
  const verified = verifiedPage.data?.total ?? 0

  // Поле поиска — НЕконтролируемое (TopbarSearch), и узел мемоизирован БЕЗ
  // зависимости от `search`: контролируемое поле в топбаре теряет символы
  // («админ» → «амн»), потому что узел приезжает сюда вторым коммитом —
  // см. докстринг TopbarSearch и `docs/bugs-2026-07-28.md`, BUG-2.
  const actionsNode = useMemo(() => (
    <div className="flex items-center gap-2">
      <TopbarSearch
        placeholder={t('employees.searchPlaceholder')}
        onSearch={setSearch}
        className="w-[200px]"
      />
      <Button variant="outline" size="sm">{t('employees.export')}</Button>
      <Button size="sm" onClick={() => setAddModalOpen(true)}>{t('employees.add')}</Button>
    </div>
  ), [t])

  useEffect(() => {
    setActions(actionsNode)
    return clearActions
  }, [setActions, clearActions, actionsNode])

  const STATS = [
    { label: t('employees.statsTotal'), value: total, iconBg: 'var(--blue)', icon: '👥' },
    { label: t('employees.statsOnShift'), value: onShift, iconBg: 'var(--emerald)', icon: '🟢' },
    { label: t('employees.statsPending'), value: pending, iconBg: 'var(--amber)', icon: '⏳' },
    { label: t('employees.statsVerified'), value: verified, iconBg: 'var(--violet)', icon: '✓' },
  ]

  const pendingEmployees = pendingStaff

  if (isLoading) return <LoadingSpinner />

  if (isError) return (
    <div className="flex-1 flex items-center justify-center text-text-muted">
      {t('common.error')}
    </div>
  )

  return (
    <div className="p-5 px-6 flex flex-col gap-5">
      {/* Stats bar */}
      {/* На телефоне 4 плитки в ряд обрезали числа и подписи — 2 в ряд до lg. */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        {STATS.map(card => (
          <div
            key={card.label}
            className="bg-bg-card border border-border-default rounded-default p-4 flex items-center gap-3.5"
          >
            <div
              className="w-12 h-12 rounded-[12px] flex items-center justify-center text-[22px] shrink-0"
              style={{ background: card.iconBg + '22' }}
            >
              {card.icon}
            </div>
            <div className="min-w-0">
              <div className="font-[var(--font-mono)] text-[22px] font-semibold text-text-primary">
                {card.value}
              </div>
              <div className="text-[11px] text-text-muted mt-0.5">
                {card.label}
              </div>
            </div>
          </div>
        ))}
      </div>

      {/* Pending approvals */}
      {pendingEmployees.length > 0 && (
        <div className="bg-bg-card border border-border-default rounded-default p-5">
          <div className="flex items-center gap-2 mb-4">
            <span className="font-[var(--font-display)] font-semibold text-sm text-text-primary">
              {t('employees.pendingApproval')}
            </span>
            <span className="bg-amber/20 text-amber rounded-full px-2 py-0.5 text-[11px] font-semibold">
              {pendingEmployees.length}
            </span>
          </div>
          <div className="flex flex-col gap-2">
            {pendingEmployees.map(e => (
              <PendingApprovalCard
                key={e.id}
                employee={e}
                onApprove={(id) => activateEmployee.mutate(id)}
                onReject={(id) => declineEmployee.mutate(id)}
                isPending={activateEmployee.isPending || declineEmployee.isPending}
              />
            ))}
          </div>
        </div>
      )}

      {/* Filters + view toggle */}
      <div className="flex flex-col gap-2">
        {/* Row 1: Role + Status + View toggle */}
        <div className="flex flex-wrap items-center gap-1.5">
          {/* Role */}
          {[
            { key: 'all', label: t('employees.filterRole') },
            { key: 'executor', label: t('role.executor') },
            { key: 'manager', label: t('role.manager') },
            { key: 'dispatcher', label: t('role.dispatcher') },
            { key: 'deleted', label: t('employees.deleted.tab') },
          ].map(f => (
            <button
              key={f.key}
              onClick={() => onRoleChange(f.key)}
              className={cn(
                'rounded-full cursor-pointer text-xs px-3 py-1.5 font-[var(--font-display)] transition-all duration-150 border',
                roleFilter === f.key
                  ? 'bg-accent border-accent text-white font-semibold'
                  : 'bg-bg-card border-border-default text-text-secondary font-normal'
              )}
            >
              {f.label}
            </button>
          ))}
          <div className="w-px h-6 bg-border-default mx-0.5" />
          {/* Status */}
          {[
            { key: 'all', label: t('employees.filterStatus') },
            { key: 'on_shift', label: t('employees.activeShift') },
            { key: 'verified', label: t('employees.statsVerified') },
            { key: 'rejected', label: t('employees.filterRejected') },
          ].map(f => (
            <button
              key={f.key}
              onClick={() => onStatusChange(f.key)}
              className={cn(
                'rounded-full cursor-pointer text-xs px-3 py-1.5 font-[var(--font-display)] transition-all duration-150 border',
                statusFilter === f.key
                  ? 'bg-accent border-accent text-white font-semibold'
                  : 'bg-bg-card border-border-default text-text-secondary font-normal'
              )}
            >
              {f.label}
            </button>
          ))}
          <div className="flex-1" />
          {/* View toggle */}
          <div className="flex bg-bg-card border border-border-default rounded-sm overflow-hidden shrink-0">
            {(['tile', 'table'] as const).map((mode) => (
              <button
                key={mode}
                onClick={() => setViewMode(mode)}
                title={mode === 'tile' ? t('employees.viewTile') : t('employees.viewTable')}
                className={cn(
                  'px-3 py-1.5 border-none cursor-pointer text-base flex items-center transition-all duration-150',
                  viewMode === mode
                    ? 'bg-accent text-white'
                    : 'bg-transparent text-text-muted'
                )}
              >
                {mode === 'tile' ? '⊞' : '☰'}
              </button>
            ))}
          </div>
        </div>
        {/* Row 2: Specialization */}
        <div className="flex items-center gap-1.5 flex-wrap">
          <button
            onClick={() => onSpecChange('all')}
            className={cn(
              'rounded-full cursor-pointer text-xs px-3 py-1.5 font-[var(--font-display)] transition-all duration-150 border',
              specFilter === 'all'
                ? 'bg-accent border-accent text-white font-semibold'
                : 'bg-bg-card border-border-default text-text-secondary font-normal'
            )}
          >
            {t('employees.filterSpec')}
          </button>
          {/* Источник — канон, а не ключи карты оформления: иначе новая
              специализация не попадала бы в фильтр. */}
          {SPECIALIZATIONS.map((key) => {
            const isActive = specFilter === key
            const color = SPEC_COLORS[key] ?? 'var(--text-muted)'
            return (
              <button
                key={key}
                onClick={() => onSpecChange(isActive ? 'all' : key)}
                className={cn(
                  'rounded-full cursor-pointer text-xs px-3 py-1.5 font-[var(--font-display)] transition-all duration-150 border',
                  !isActive && 'bg-bg-card border-border-default text-text-secondary font-normal'
                )}
                style={isActive ? {
                  background: `color-mix(in srgb, ${color} 13%, transparent)`,
                  border: `1px solid color-mix(in srgb, ${color} 33%, transparent)`,
                  color,
                  fontWeight: 600,
                } : undefined}
              >
                {getSpecDisplay(key, t)}
              </button>
            )
          })}
        </div>
      </div>

      {/* Staff -- tile or table; «Удалённые» — отдельный журнал только для чтения */}
      {roleFilter === 'deleted' ? (
        <DeletedEmployeesList />
      ) : viewMode === 'table' ? (
        <StaffTable
          employees={employees}
          onAssign={(e) => setAssignTarget(e)}
          onBlock={handleBlockToggle}
          onDelete={(e) => setDeleteTarget(e)}
          isBlockPending={blockEmployee.isPending || unblockEmployee.isPending}
          sort={sortWithReset}
        />
      ) : employees.length === 0 ? (
        <EmptyState icon="👥" title={t('employees.notFound')} subtitle={t('employees.notFoundDesc')} />
      ) : (
        <div className="grid grid-cols-[repeat(auto-fill,minmax(340px,1fr))] gap-4">
          {employees.map(emp => (
            <StaffCard
              key={emp.id}
              employee={emp}
              onAssign={(e) => setAssignTarget(e)}
              onBlock={handleBlockToggle}
              onDelete={(e) => setDeleteTarget(e)}
              onVerify={(e) => approveEmployee.mutate(e.id)}
              isBlockPending={blockEmployee.isPending || unblockEmployee.isPending}
            />
          ))}
        </div>
      )}

      {/* Раньше список молча обрезался пятьюдесятью строками без всякого
          указателя: ни страниц, ни честного «показано N из M». */}
      {roleFilter !== 'deleted' && (
        <AccessPagination total={total} limit={PAGE_SIZE} offset={offset} onOffsetChange={setOffset} />
      )}

      <AddEmployeeModal open={addModalOpen} onClose={() => setAddModalOpen(false)} />

      {assignTarget && (
        <AssignRequestModal
          employee={assignTarget}
          onClose={() => setAssignTarget(null)}
        />
      )}

      <ConfirmDialog
        open={confirmState.open}
        onOpenChange={(open) => setConfirmState(prev => ({ ...prev, open }))}
        title={confirmState.title}
        description={confirmState.description}
        confirmLabel={t('common.confirm')}
        onConfirm={confirmState.onConfirm}
        variant="warning"
        loading={blockEmployee.isPending || unblockEmployee.isPending}
      />

      {deleteTarget && (
        <DeleteEmployeeModal
          employee={deleteTarget}
          onClose={() => setDeleteTarget(null)}
        />
      )}
    </div>
  )
}
