import { useTranslation } from './i18n'
import { useState } from 'react'

type DocumentChoice = {
  doc_id: string
  filename: string
  status: string
  stage?: string | null
  chunk_count: number
}

type Chunk = {
  chunk_id: string
  char_range: [number, number]
  locator: Record<string, unknown>
  text: string
}

type Candidate = {
  chunk_id: string
  doc_id: string
  score: number
  locator: Record<string, unknown>
  text: string
}

export default function IndexingPanel({ documents, busy, request, act, refresh }: {
  documents: DocumentChoice[]
  busy: boolean
  request: (path: string, options?: RequestInit) => Promise<Response>
  act: (action: () => Promise<void>) => Promise<void>
  refresh: () => Promise<void>
}) {
  const t = useTranslation()
  const [docId, setDocId] = useState('')
  const [chunks, setChunks] = useState<Chunk[]>()
  const [question, setQuestion] = useState('')
  const [topK, setTopK] = useState(5)
  const [results, setResults] = useState<{ candidates: Candidate[]; elapsed_ms: number }>()
  const choices = documents.filter((row) =>
    ['parsed', 'indexing', 'ready'].includes(row.status) || row.stage === 'index')
  const selected = choices.find((row) => row.doc_id === docId)
  const endpoint = `/api/documents/${docId}`

  return (
    <section className="indexing-panel" aria-label={t("预览切块、入库与检索")}>
      <h2>{t("下一步：预览切块、入库与检索")}</h2>
      <div className="indexing-controls">
        <label>{t("已解析文件")} <select value={docId} onChange={(event) => {
          setDocId(event.target.value)
          setChunks(undefined)
        }}>
          <option value="">{t("选择文件")}</option>
          {choices.map((row) => <option key={row.doc_id} value={row.doc_id}>{row.filename}</option>)}
        </select></label>
        <button className="kb-button" type="button" disabled={busy || !selected}
          onClick={() => void act(async () => setChunks(await (await request(`${endpoint}/chunks`)).json()))}>
          {t("预览切块")}
        </button>
        <button className="kb-button" type="button" disabled={busy || !selected || !['parsed', 'failed'].includes(selected.status)}
          onClick={() => void act(async () => {
            await request(`${endpoint}/index`, { method: 'POST' })
            await refresh()
          })}>{t("开始入库")}</button>
      </div>
      {selected?.status === 'indexing' && <p role="status">{t("入库中")}</p>}
      {selected?.status === 'ready' && <p role="status">{t("已入库 · {0} 个片段", selected.chunk_count)}</p>}
      {chunks && <details open>
        <summary>{t("切块预览 · {0} 片", chunks.length)}</summary>
        <ol className="chunk-list">{chunks.map((chunk) => (
          <li key={chunk.chunk_id}>
            <strong>{JSON.stringify(chunk.char_range).replace(']', ')')}</strong>
            <p>{chunk.text}</p><code>{JSON.stringify(chunk.locator)}</code>
          </li>
        ))}</ol>
      </details>}
      <form className="indexing-controls" onSubmit={(event) => {
        event.preventDefault()
        void act(async () => {
          const response = await request('/api/retrieve', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ question, top_k: topK }),
          })
          setResults(await response.json())
        })
      }}>
        <label>{t("问题")} <input value={question} onChange={(event) => setQuestion(event.target.value)} required /></label>
        <label>top_k <input type="number" min={1} max={50} required value={topK}
          onChange={(event) => setTopK(event.target.valueAsNumber)} /></label>
        <button type="submit" className="kb-button" disabled={busy || !question.trim()}>{t("仅检索")}</button>
      </form>
      {results && <>
        <p role="status">{t("{0} 条候选", results.candidates.length)} · {results.elapsed_ms} ms</p>
        <div className="kb-table-scroll"><table className="kb-table">
          <thead><tr><th>{t("排名")}</th><th>{t("分数")}</th><th>{t("来源")}</th><th>{t("文本")}</th></tr></thead>
          <tbody>{results.candidates.map((row, index) => (
            <tr key={row.chunk_id}><td>{index + 1}</td><td>{row.score.toFixed(4)}</td>
              <td>{documents.find((doc) => doc.doc_id === row.doc_id)?.filename ?? row.doc_id}
                <div><code>{JSON.stringify(row.locator)}</code></div></td><td>{row.text}</td></tr>
          ))}</tbody>
        </table></div>
      </>}
    </section>
  )
}
