import type { ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Button } from '@/components/ui/button'
import LoadingSpinner from '../../components/shared/LoadingSpinner'
import { accountingError, notLoaded, type LoadedQuery } from '../../features/accounting/api'

/** Пока `notLoaded(...)`: спиннер либо текст ошибки и «Повторить» — а не «Склад пуст» (A15-14). */
export function LoadState({ queries }: { queries: LoadedQuery[] }) {
  const { t } = useTranslation()
  const failed = queries.filter((q) => q.isError && q.data === undefined)
  if (failed.length === 0) return <LoadingSpinner />
  return (
    <div role="alert" className="flex items-center gap-3 text-sm text-text-secondary">
      {accountingError(failed[0].error, t('accounting.errors.generic'), t)}
      <Button size="sm" variant="outline" onClick={() => failed.forEach((q) => void q.refetch())}>{t('twa.retry')}</Button>
    </div>
  )
}

export default function Loaded<T>({ query, children }: { query: LoadedQuery<T>; children: (data: T) => ReactNode }) {
  if (notLoaded(query)) return <LoadState queries={[query]} />
  return query.data === undefined ? null : <>{children(query.data)}</>
}
