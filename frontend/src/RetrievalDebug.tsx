import { useTranslation } from './i18n'
import { useEffect, useState } from 'react'

type Doc = { doc_id: string; filename: string; status: string }
type Result = {
  elapsed_ms: number
  candidates: { chunk_id: string; score: number; doc_id: string; locator: unknown; text: string; lanes?: Record<string, { rank: number; score: number }>; rerank_score?: number; pre_rerank_rank?: number }[]
}

export default function RetrievalDebug() {
  const t = useTranslation()
  const [docs, setDocs] = useState<Doc[]>([])
  const [question, setQuestion] = useState('')
  const [topK, setTopK] = useState(10)
  const [mode, setMode] = useState<'dense' | 'bm25' | 'hybrid'>('dense')
  const [rerank, setRerank] = useState(false)
  const [rerankAvailable, setRerankAvailable] = useState(false)
  const [docIds, setDocIds] = useState<string[]>([])
  const [result, setResult] = useState<Result>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    fetch('/api/documents', { signal: controller.signal }).then(async (response) => {
      if (!response.ok) throw new Error(t("无法加载文件列表"))
      setDocs(await response.json())
    }).catch(() => { if (!controller.signal.aborted) setError("无法加载文件列表") })
    fetch('/api/services/retrieval', { signal: controller.signal }).then(async (response) => {
      if (response.ok) setRerankAvailable(Boolean((await response.json()).rerank_configured))
    }).catch(() => {})
    return () => controller.abort()
  }, [])

  async function retrieve() {
    if (busy || !question.trim()) return
    setBusy(true)
    setError('')
    setResult(undefined)
    try {
      const response = await fetch('/api/retrieve', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question, top_k: topK, mode, rerank, ...(docIds.length && { doc_ids: docIds }) }),
      })
      const data = await response.json()
      if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${response.status}`)
      setResult(data)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "检索请求失败")
    } finally {
      setBusy(false)
    }
  }

  return <section className="panel library diagnostic-page">
    <h1>{t("检索调试")}</h1>
    <form className="debug-form" onSubmit={(event) => { event.preventDefault(); void retrieve() }}>
      <label>{t("问题")}<input required value={question} onChange={(e) => setQuestion(e.target.value)} /></label>
      <label>top_k<input required type="number" min={1} max={50} value={topK}
        onChange={(e) => setTopK(e.target.valueAsNumber)} /></label>
      <label>{t("限定已入库文档（可多选）")}<select multiple value={docIds}
        onChange={(e) => setDocIds(Array.from(e.target.selectedOptions, (item) => item.value))}>
        {docs.filter((doc) => doc.status === 'ready').map((doc) =>
          <option key={doc.doc_id} value={doc.doc_id}>{doc.filename}</option>)}
      </select></label>
      <label>{t("检索模式")}<select value={mode} onChange={(event) => {
        const next = event.target.value as typeof mode
        setMode(next)
        if (next !== 'hybrid') setRerank(false)
      }}><option value="dense">{t("向量")}</option><option value="bm25">{t("关键词 BM25")}</option>
        <option value="hybrid">{t("融合 RRF")}</option></select></label>
      <label>{t("排序")}<select value={rerank ? 'rerank' : 'original'} onChange={(event) => setRerank(event.target.value === 'rerank')}>
        <option value="original">{t("原始")}</option><option value="rerank" disabled={!rerankAvailable || mode !== 'hybrid'}>{t("重排")}</option>
        </select>{!rerankAvailable && <small>{t("重排地址未配置")}</small>}</label>
      <button className="kb-button" type="submit" disabled={busy || !question.trim()}>
        {busy ? t("检索中") : t("仅检索候选")}
      </button>
    </form>
    {error && <p className="kb-error" role="alert">{t(error)}</p>}
    {result && <>
      <p role="status">{t("{0} 条候选", result.candidates.length)} · {result.elapsed_ms} ms</p>
      <div className="kb-table-scroll"><table className="kb-table">
        <thead><tr><th>{t("排名")}</th><th>{t("分数")}</th><th>{t("来源")}</th><th>{t("正文")}</th></tr></thead>
        <tbody>{result.candidates.map((row, index) => <tr key={row.chunk_id}>
          <td>{index + 1}</td><td>{row.score.toFixed(4)}
            {row.lanes && Object.entries(row.lanes).map(([lane, info]) =>
              <div key={lane}><small>{lane} #{info.rank} · {info.score.toFixed(4)}</small></div>)}
            {row.rerank_score !== undefined && <small>{t("重排 {0} · 原第 {1}", row.rerank_score.toFixed(4), row.pre_rerank_rank ?? "—")}</small>}</td>
          <td>{docs.find((doc) => doc.doc_id === row.doc_id)?.filename ?? row.doc_id}
            <div><code>{JSON.stringify(row.locator)}</code></div></td>
          <td className="debug-content">{row.text}</td>
        </tr>)}</tbody>
      </table></div>
    </>}
  </section>
}
