import { useTranslation } from 'react-i18next'
import { fmtNumber, notLoaded, useSignals } from '../../features/accounting/api'
import { LoadState } from './Loaded'
import { tCategory } from '../../i18n/apiMaps'

const cell = 'px-2 py-1 text-right tabular-nums'
const pct = (part: number, whole: number) => (whole > 0 ? `${Math.round((100 * Math.max(part, 0)) / whole)}%` : '—')

/** Контрольные сигналы H2 (5.2) — повод посмотреть, не вывод. */
export default function SignalsSection({ from, to }: { from: string; to: string }) {
  const { t } = useTranslation()
  const signals = useSignals(from, to)
  if (notLoaded(signals)) return <LoadState queries={[signals]} />
  const data = signals.data
  if (!data) return null
  const empty = <p className="text-sm text-text-secondary">{t('accounting.reports.signals.none')}</p>
  return (
    <section className="flex flex-col gap-3">
      <h2 className="font-semibold text-text-primary">{t('accounting.reports.signals.title')}</h2>
      <p className="text-sm text-text-secondary">{t('accounting.reports.signals.hint')}</p>
      <h3 className="text-sm font-medium text-text-primary">{t('accounting.reports.signals.noMaterials')}</h3>
      {data.no_materials.length === 0 ? empty : (
        <ul className="text-sm text-text-primary">
          {data.no_materials.map((s) => (
            <li key={s.request_number}>
              {s.request_number} · {tCategory(s.category, t)} · {s.executor ?? '—'}
              <span className="text-text-secondary"> — {t('accounting.reports.signals.share', { pct: Math.round(s.share * 100) })}</span>
            </li>
          ))}
        </ul>
      )}
      <h3 className="text-sm font-medium text-text-primary">{t('accounting.reports.signals.aboveTypical')}</h3>
      {data.above_typical.length === 0 ? empty : (
        <ul className="text-sm text-text-primary">
          {data.above_typical.map((s) => (
            <li key={s.request_number}>
              {s.request_number} · {tCategory(s.category, t)} · {s.executor ?? '—'} — {fmtNumber(s.amount)}
              <span className="text-text-secondary"> ({t('accounting.reports.signals.typical', { amount: fmtNumber(s.typical) })})</span>
            </li>
          ))}
        </ul>
      )}
      <h3 className="text-sm font-medium text-text-primary">{t('accounting.reports.signals.byExecutor')}</h3>
      {data.executors.length === 0 ? empty : (
        <table className="max-w-2xl text-sm text-text-primary">
          <thead className="text-text-secondary">
            <tr>
              <th className="px-2 py-1 text-left">{t('accounting.reports.groups.executor')}</th>
              <th className={cell}>{t('accounting.amount')}</th>
              <th className={cell}>{t('accounting.reports.signals.wasteShare')}</th>
              <th className={cell}>{t('accounting.reports.signals.noPhotoShare')}</th>
            </tr>
          </thead>
          <tbody>
            {data.executors.map((r) => (
              <tr key={r.executor} className="border-t border-border">
                <td className="px-2 py-1">{r.executor}</td>
                <td className={cell}>{fmtNumber(r.amount)}</td>
                <td className={cell}>{pct(Number(r.waste_amount), Number(r.amount))}</td>
                <td className={cell}>{pct(r.no_photo_issues, r.own_issues)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <h3 className="text-sm font-medium text-text-primary">{t('accounting.reports.signals.similarPhotos')}</h3>
      {data.similar_photos === null
        ? <p className="text-sm text-text-secondary">{t('accounting.reports.signals.photosUnavailable')}</p>
        : !data.similar_photos.enabled
          ? <p className="text-sm text-text-secondary">{t('accounting.reports.signals.photosOff')}</p>
          : data.similar_photos.pairs.length === 0 ? empty : (
          <ul className="text-sm text-text-primary">
            {data.similar_photos.pairs.map((p) => (
              <li key={`${p.a.id}-${p.b.id}`}>
                {p.a.request_number} ({t(`accounting.reports.signals.photoGroups.${p.a.category}`, p.a.category)})
                {' ↔ '}
                {p.b.request_number} ({t(`accounting.reports.signals.photoGroups.${p.b.category}`, p.b.category)})
              </li>
            ))}
          </ul>
        )}
      {data.similar_photos?.truncated && (
        <p className="text-sm text-text-secondary">{t('accounting.reports.signals.photosTruncated')}</p>
      )}
    </section>
  )
}
