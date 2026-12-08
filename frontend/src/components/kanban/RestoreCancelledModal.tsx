import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { invalidateRequestViews, patchRequest } from '../../hooks/useRequestMutations'
import { safeErrorMessage } from '@/utils/errorMessage'
import ExecutorPicker, { type ExecutorChoice } from './ExecutorPicker'
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogFooter,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'

interface Props {
  requestNumber: string
  /** Категория заявки — сервер сузит список до подходящих специалистов. */
  category: string | null
  /** Исполнитель на момент отмены — выбран по умолчанию. */
  previousExecutorId: number | null
  onClose: () => void
}

/**
 * Возврат отменённой заявки в работу (только суперадмин, решение владельца
 * 2026-11-23). «В работе» без исполнителя канон не допускает, поэтому
 * исполнителя выбирают здесь; по умолчанию — тот, кто был на заявке.
 *
 * Пишет обычным `PATCH {status: «В работе», executor_id}`: движок сам выбирает
 * ADMIN_RESTORE (единственный выход из «Отменена») — назначение, журнал,
 * уведомления исполнителю и жителю, как при назначении менеджером. Вариант
 * «дежурному» не предлагается: он идёт другим действием, из «Отменена» закрытым.
 */
export default function RestoreCancelledModal({ requestNumber, category, previousExecutorId, onClose }: Props) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const [choice, setChoice] = useState<ExecutorChoice>(previousExecutorId ?? '')
  const [error, setError] = useState<string | null>(null)

  const mutation = useMutation({
    mutationFn: (executorId: number) =>
      patchRequest(requestNumber, { status: 'В работе', executor_id: executorId }),
    onSuccess: () => {
      invalidateRequestViews(queryClient, requestNumber)
      toast.success(t('kanban.restoreDone'))
      onClose()
    },
    onError: (err: unknown) => {
      const message = safeErrorMessage(err, t('errors.saveFailed'))
      toast.error(message)
      setError(message)
    },
  })

  return (
    <Dialog open onOpenChange={open => { if (!open) onClose() }}>
      <DialogContent className="max-w-[460px]">
        <DialogHeader>
          <DialogTitle>{t('kanban.restoreTitle')}</DialogTitle>
          <p className="text-[13px] text-text-muted mt-0.5">{t('kanban.restoreHint')}</p>
        </DialogHeader>

        <ExecutorPicker
          value={choice}
          onChange={value => { setChoice(value); setError(null) }}
          forCategory={category}
          showDuty={false}
        />

        {error && <p className="text-xs text-red m-0">{error}</p>}

        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button
            onClick={() => typeof choice === 'number' && mutation.mutate(choice)}
            disabled={typeof choice !== 'number' || mutation.isPending}
          >
            {t('kanban.restoreConfirm')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
