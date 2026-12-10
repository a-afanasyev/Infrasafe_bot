import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { twaClient } from '../../twaClient'
import { hasAction } from '../../../authz/actions'
import AccountingPage from '../../../pages/accounting/AccountingPage'
import QueryErrorState from '../../components/QueryErrorState'

/** Склад в TWA (3.4): кладовщику/инженеру/бухгалтеру — та же учётная панель, права из профиля. */
export default function StockPage() {
  const { t } = useTranslation()
  const { data, isLoading, isError, refetch } = useQuery<{ actions?: string[] }>({
    queryKey: ['twa', 'profile'],
    queryFn: () => twaClient.get('/api/v2/profile').then((r) => r.data),
    staleTime: 60_000,
  })
  if (isLoading) return <p className="p-6 text-center text-gray-400 text-[14px]">{t('common.loading')}</p>
  if (isError) return <QueryErrorState onRetry={() => void refetch()} />
  if (!hasAction(data?.actions, 'accounting.panel')) {
    return <p className="p-6 text-center text-gray-500 text-[14px]">{t('twa.roleLanding.unavailable')}</p>
  }
  return <div className="p-3 overflow-x-auto"><AccountingPage actions={data?.actions ?? []} /></div>
}
