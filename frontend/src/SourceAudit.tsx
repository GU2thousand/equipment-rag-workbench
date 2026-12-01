import { useTranslation } from './i18n'
import { useEffect, useRef, useState } from 'react'

type AuditBlock = {
  text: string
  locator: Record<string, unknown>
  formula?: string
  cached_value_status?: string
  cached_value?: unknown
}

export type Audit = {
  primary_blocks: AuditBlock[]
  native_blocks: AuditBlock[]
  notes: string[]
  alignment: {
    counts: Record<string, number>
    rows: { primary_index: number; status: string; native_indices: number[] }[]
  }
}

export default function SourceAudit({ filename, data, onClose }: {
  filename: string
  data: Audit
  onClose: () => void
}) {
  const t = useTranslation()
  const dialog = useRef<HTMLDialogElement>(null)
  const [selected, setSelected] = useState<number>()
  const [floor, setFloor] = useState('')
  const match = data.alignment.rows.find((row) => row.primary_index === selected)
  const labels: Record<string, string> = { matched: t("匹配"), ambiguous: t("多处匹配"), unmatched: t("未匹配") }
  useEffect(() => { dialog.current?.showModal() }, [])

  return (
    <dialog className="blocks-drawer audit-drawer" ref={dialog} onClose={onClose} aria-label={t("核对原文件")}>
      <header><div><h2>{t("核对原文件")}</h2><p>{filename}</p></div>
        <button type="button" onClick={() => dialog.current?.close()}>{t("关闭")}</button></header>
      <p>{Object.entries(data.alignment.counts).map(([key, count]) => `${labels[key]} ${count}`).join(' · ')}</p>
      {data.notes.map((note) => <p key={note}>{note}</p>)}
      <div className="audit-columns">
        <section aria-label={t("解析块")}>
          <h3>{t("解析块")}</h3>
          {data.primary_blocks.map((item, index) => (
            <article key={index} className={selected === index ? 'audit-match' : ''}>
              <button type="button" aria-pressed={selected === index} onClick={() => {
                setSelected(index)
                setFloor('')
              }}>{t("块 {0}", index + 1)} · {labels[data.alignment.rows[index]?.status]}</button>
              <p>{item.text}</p><pre>{JSON.stringify(item.locator, null, 2)}</pre>
            </article>
          ))}
        </section>
        <section aria-label={t("原件定位")}>
          <h3>{t("原件定位")}</h3>
          <input aria-label={t("查找原件位置")} placeholder={t("查找段落、工作表或单元格")} value={floor}
            onChange={(event) => setFloor(event.target.value)} />
          {match && <p role="status">{labels[match.status]} · {t("{0} 个候选", match.native_indices.length)}</p>}
          {data.native_blocks.map((item, index) => ({ item, index })).filter(({ item, index }) =>
            (floor ? JSON.stringify(item).toLowerCase().includes(floor.toLowerCase()) : true)
            && (!match?.native_indices.length || match.native_indices.includes(index)),
          ).map(({ item, index }) => (
            <article key={index} className={match?.status === 'matched' ? 'audit-match' : ''}>
              <p>{item.text}</p>
              <pre>{JSON.stringify(item, null, 2)}</pre>
            </article>
          ))}
          {match && <button type="button" onClick={() => setSelected(undefined)}>{t("查看全部原件位置")}</button>}
        </section>
      </div>
    </dialog>
  )
}
