import { useTranslation } from './i18n'
import { useEffect, useRef, useState } from 'react'
import IndexingPanel from './IndexingPanel'
import SourceAudit from './SourceAudit'
import type { Audit } from './SourceAudit'

type DocumentRow = {
  doc_id: string
  filename: string
  format: string
  status: string
  block_count: number
  chunk_count: number
  error: string | null
  stage?: string | null
}

type Block = {
  block_id: string
  text: string
  locator: Record<string, unknown>
}

const endpoint = '/api/documents'
const labels: Record<string, string> = {
  uploaded: '已上传', parsing: '解析中', parsed: '已解析',
  indexing: '入库中', ready: '已入库', failed: '失败',
}

async function request(path: string, options?: RequestInit) {
  const response = await fetch(path, options)
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    const detail = body?.detail
    throw new Error(typeof detail === 'string' ? detail :
      detail === undefined ? `HTTP ${response.status}` : JSON.stringify(detail))
  }
  return response
}

async function loadDocuments(): Promise<DocumentRow[]> {
  return (await request(endpoint)).json()
}

export default function KnowledgeBase() {
  const t = useTranslation()
  const [documents, setDocuments] = useState<DocumentRow[]>([])
  const [file, setFile] = useState<File>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [inspection, setInspection] = useState<{ filename: string; blocks: Block[] }>()
  const [audit, setAudit] = useState<{ filename: string; data: Audit }>()
  const input = useRef<HTMLInputElement>(null)
  const dialog = useRef<HTMLDialogElement>(null)

  useEffect(() => {
    let active = true
    loadDocuments().then(
      (rows) => { if (active) setDocuments(rows) },
      (cause: Error) => { if (active) setError(cause.message) },
    )
    return () => { active = false }
  }, [])

  const hasActiveParsing = documents.some((row) => row.status === 'indexing' ||
    (row.status === 'parsing' && row.stage !== 'poll_timeout'))
  useEffect(() => {
    if (!hasActiveParsing) return
    let active = true
    let timer: number
    async function refresh() {
      try {
        const rows = await loadDocuments()
        if (active) setDocuments(rows)
      } catch (cause) {
        if (active) setError(cause instanceof Error ? cause.message : String(cause))
      } finally {
        if (active) timer = window.setTimeout(refresh, 2500)
      }
    }
    timer = window.setTimeout(refresh, 2500)
    return () => { active = false; window.clearTimeout(timer) }
  }, [hasActiveParsing])

  useEffect(() => {
    if (inspection && !dialog.current?.open) dialog.current?.showModal()
  }, [inspection])

  async function act(action: () => Promise<void>) {
    setBusy(true)
    setError('')
    try {
      await action()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setBusy(false)
    }
  }

  async function upload(selected: File) {
    const data = new FormData()
    data.set('file', selected)
    await request(endpoint, { method: 'POST', body: data })
    setFile(undefined)
    if (input.current) input.current.value = ''
    setDocuments(await loadDocuments())
  }

  async function parse(row: DocumentRow) {
    try {
      await request(`${endpoint}/${row.doc_id}/parse`, { method: 'POST' })
    } catch (cause) {
      const refreshed = await loadDocuments().catch(() => null)
      if (refreshed) setDocuments(refreshed)
      throw cause
    }
    setDocuments(await loadDocuments())
  }

  return (
    <section className="panel library">
      <h1>{t("知识库")}</h1>
      <form className="upload" onSubmit={(event) => {
        event.preventDefault()
        if (file) void act(() => upload(file))
      }}>
        <label htmlFor="document-file">{t("选择资料文件")}</label>
        <input id="document-file" ref={input} type="file" disabled={busy}
          onChange={(event) => setFile(event.target.files?.[0])} />
        <button className="kb-button" type="submit" disabled={!file || busy}>{t("上传")}</button>
      </form>
      {error && <p className="kb-error" role="alert">{t(error)}</p>}
      <div className="kb-table-scroll">
        <table className="kb-table">
          <thead><tr><th>{t("文件")}</th><th>{t("格式")}</th><th>{t("状态")}</th><th>{t("块数")}</th><th>{t("操作")}</th></tr></thead>
          <tbody>
            {documents.map((row) => (
              <tr key={row.doc_id}>
                <td>{row.filename}</td>
                <td>{row.format.toUpperCase()}</td>
                <td><span className={`doc-status ${row.status}`}>{t(labels[row.status] ?? row.status)}</span>
                  {row.error && <div className="kb-error">{t(row.error)}</div>}</td>
                <td>{row.block_count}</td>
                <td className="kb-actions">
                  <button type="button" disabled={busy || (!['uploaded', 'failed'].includes(row.status) && row.stage !== 'poll_timeout')}
                    onClick={() => void act(() => parse(row))}>{row.stage === 'poll_timeout' ? t("恢复查询") : t("仅解析")}</button>
                  <button type="button" disabled={busy || !['parsed', 'indexing', 'ready'].includes(row.status)}
                    onClick={() => void act(async () => {
                      const response = await request(`${endpoint}/${row.doc_id}/blocks`)
                      setInspection({ filename: row.filename, blocks: await response.json() })
                    })}>{t("查看解析")}</button>
                  <button type="button" disabled={busy || !['parsed', 'indexing', 'ready'].includes(row.status)}
                    onClick={() => void act(async () => {
                      const response = await request(`${endpoint}/${row.doc_id}/audit`)
                      setAudit({ filename: row.filename, data: await response.json() })
                    })}>{t("核对原文件")}</button>
                  <a href={`${endpoint}/${row.doc_id}/source`}>{t("下载原件")}</a>
                  <button type="button" disabled={busy || ['parsing', 'indexing', 'ready'].includes(row.status)}
                    onClick={() => {
                      if (window.confirm(t("删除「{0}」？", row.filename))) void act(async () => {
                        await request(`${endpoint}/${row.doc_id}`, { method: 'DELETE' })
                        setDocuments(await loadDocuments())
                      })
                    }}>{t("删除")}</button>
                </td>
              </tr>
            ))}
            {!documents.length && <tr><td colSpan={5}>{t("暂无资料")}</td></tr>}
          </tbody>
        </table>
      </div>
      <IndexingPanel documents={documents} busy={busy} request={request} act={act}
        refresh={async () => setDocuments(await loadDocuments())} />
      <dialog className="blocks-drawer" ref={dialog} aria-label={t("查看解析")}
        onClose={() => setInspection(undefined)}>
        {inspection && <>
          <header>
            <div><h2>{t("查看解析")}</h2><p>{inspection.filename} · {t("{0} 块", inspection.blocks.length)}</p></div>
            <button type="button" onClick={() => dialog.current?.close()}>{t("关闭")}</button>
          </header>
          {inspection.blocks.map((block) => (
            <article key={block.block_id}>
              <strong>{block.block_id}</strong>
              <p>{block.text}</p>
              <pre>{JSON.stringify(block.locator, null, 2)}</pre>
            </article>
          ))}
        </>}
      </dialog>
      {audit && <SourceAudit filename={audit.filename} data={audit.data} onClose={() => setAudit(undefined)} />}
    </section>
  )
}
