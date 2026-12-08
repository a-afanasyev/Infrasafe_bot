import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import {
  type DeletionRequest,
  useApproveDeletion,
  useDeletionRequests,
  useRejectDeletion,
} from '../../hooks/useDeletionRequests'

/**
 * A12-03: запросы жителей на удаление своих данных (из бота). Подтверждение
 * необратимо обезличивает профиль — заявки остаются с автором «Удалённый
 * житель». Видно только с правом `residents.anonymize` и только когда есть запросы.
 */
export default function DeletionRequestsPanel() {
  const { t, i18n } = useTranslation()
  const { data: items = [] } = useDeletionRequests()
  const approve = useApproveDeletion()
  const reject = useRejectDeletion()
  const [confirming, setConfirming] = useState<DeletionRequest | null>(null)
  const [rejecting, setRejecting] = useState<DeletionRequest | null>(null)
  const [reason, setReason] = useState('')
  // «Сейчас» для подсветки просрочки — один раз при монтировании (рендер чистый).
  const [now] = useState(() => Date.now())

  if (items.length === 0) return null

  const fmt = (iso: string | null) =>
    iso ? new Date(iso).toLocaleDateString(i18n.language === 'uz' ? 'uz-UZ' : 'ru-RU') : '—'
  const overdue = (iso: string | null) => !!iso && new Date(iso).getTime() < now

  return (
    <section className="bg-bg-card border border-border-default rounded-default p-4 flex flex-col gap-3">
      <div>
        <h2 className="text-[15px] font-semibold m-0">{t('residents.deletion.title', { count: items.length })}</h2>
        <p className="text-[13px] text-text-muted mt-0.5 mb-0">{t('residents.deletion.hint')}</p>
      </div>
      <ul className="flex flex-col gap-2 m-0 p-0 list-none">
        {items.map(item => (
          <li
            key={item.id}
            className="flex flex-wrap items-center gap-x-4 gap-y-2 border border-border-default rounded-lg px-3 py-2"
          >
            <div className="min-w-0 flex-1">
              <div className="font-semibold truncate">{item.name || `#${item.user_id}`}</div>
              <div className="text-xs text-text-muted">
                {item.phone ?? '—'} · {t('residents.deletion.requestedAt', { date: fmt(item.requested_at) })} ·{' '}
                <span className={overdue(item.due_at) ? 'text-red font-semibold' : undefined}>
                  {t('residents.deletion.dueAt', { date: fmt(item.due_at) })}
                </span>
              </div>
              {item.open_requests > 0 && (
                <div className="text-xs text-amber mt-0.5">
                  {t('residents.deletion.openRequests', { count: item.open_requests })}
                </div>
              )}
            </div>
            <div className="flex gap-2">
              <Button variant="outline" size="sm" onClick={() => { setRejecting(item); setReason('') }}>
                {t('residents.deletion.reject')}
              </Button>
              <Button
                variant="destructive"
                size="sm"
                disabled={item.open_requests > 0}
                onClick={() => setConfirming(item)}
              >
                {t('residents.deletion.approve')}
              </Button>
            </div>
          </li>
        ))}
      </ul>

      <Dialog open={!!confirming} onOpenChange={open => { if (!open) setConfirming(null) }}>
        <DialogContent className="max-w-[460px]">
          <DialogHeader>
            <DialogTitle>{t('residents.deletion.approveTitle')}</DialogTitle>
            <DialogDescription>
              {t('residents.deletion.approveText', { name: confirming?.name || `#${confirming?.user_id}` })}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirming(null)}>{t('common.cancel')}</Button>
            <Button
              variant="destructive"
              disabled={approve.isPending}
              onClick={() => confirming && approve.mutate(confirming.id, { onSettled: () => setConfirming(null) })}
            >
              {t('residents.deletion.approve')}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={!!rejecting} onOpenChange={open => { if (!open) setRejecting(null) }}>
        <DialogContent className="max-w-[460px]">
          <DialogHeader>
            <DialogTitle>{t('residents.deletion.rejectTitle')}</DialogTitle>
            <DialogDescription>{t('residents.deletion.rejectText')}</DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="deletion-reject-reason">{t('residents.deletion.reasonLabel')}</Label>
            <Textarea
              id="deletion-reject-reason"
              value={reason}
              maxLength={500}
              onChange={e => setReason(e.target.value)}
            />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setRejecting(null)}>{t('common.cancel')}</Button>
            <Button
              disabled={!reason.trim() || reject.isPending}
              onClick={() => rejecting && reject.mutate(
                { id: rejecting.id, reason: reason.trim() },
                { onSettled: () => setRejecting(null) },
              )}
            >
              {t('residents.deletion.reject')}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </section>
  )
}
