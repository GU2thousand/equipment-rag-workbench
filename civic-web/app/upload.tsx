import { useRef, useState, type FormEvent } from 'react'
import { data, message } from '../lib/api'
import { catalog, submission, type OpenDocument, type Session, type Submission } from '../lib/schema'
import { Hero, Loading, Problem, demoDay, recipients, regions, useAction, useRead } from './controls'
import { Icon } from './icons'

type PublishSession = NonNullable<Session>
type Operation = { kind: 'idle' } | { kind: 'working', label: string } |
  { kind: 'error', error: string } | { kind: 'done', result: Submission }

function Receipt({ result, inspect }: { result: Submission, inspect: OpenDocument }) {
  return <section className="receipt" role="status">
    <h2>{result.needs_review ? '等待复核' : '解析完成'}</h2>
    <p>{result.document.title} · {result.document.document_version} · 已解析 {result.blocks} 段</p>
    {result.duplicate && <p>此版本已存在，已复用原记录。</p>}
    {result.warnings.map(warning => <p key={warning}>{warning}</p>)}
    {result.needs_review
      ? <p>文档尚未进入检索。请检查原件，待解析问题解决后重新解析。</p>
      : <button className="secondary" onClick={() => inspect({ target: result.document, asOf: demoDay })}>
        查看解析结果<Icon name="arrow" /></button>}
  </section>
}

type ReviewProps = { session: PublishSession, busy: boolean, reparse: (id: string) => void }

function ReviewQueue({ session, busy, reparse }: ReviewProps) {
  const queue = useRead('review', session, catalog)
  if (queue.kind === 'pending') return <Loading>正在读取复核队列…</Loading>
  if (queue.kind === 'error') return <Problem>{queue.error}</Problem>
  return <section className="review">
    <h2>待复核文档 · {queue.value.total}</h2>
    {!queue.value.total && <p>暂无待复核文档。</p>}
    {queue.value.items.map(doc => <div className="split" key={doc.document_id}>
      <span>{doc.title} · {doc.document_version}</span>
      <button className="secondary" disabled={busy} onClick={() => reparse(doc.document_id)}>
        <Icon name="reload" />重新解析</button>
    </div>)}
  </section>
}

export default function Upload({ session, inspect }: { session: PublishSession, inspect: OpenDocument }) {
  const [operation, setOperation] = useState<Operation>({ kind: 'idle' })
  const [revision, refresh] = useState(0)
  const consent = useRef<HTMLInputElement>(null)
  const action = useAction()
  const busy = operation.kind === 'working'

  async function processFile(path: string, body?: FormData) {
    if (busy) return
    const signal = action.start()
    setOperation({ kind: 'working', label: body ? '正在上传并解析…' : '正在重新解析原件…' })
    try {
      const result = await data(path, session, submission, { method: 'POST', body, signal })
      if (!signal.aborted) {
        if (body && consent.current) consent.current.checked = false
        setOperation({ kind: 'done', result })
        refresh(value => value + 1)
      }
    } catch (error) {
      if (!signal.aborted) setOperation({ kind: 'error', error: message(error) })
    }
  }

  function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const values = new FormData(event.currentTarget)
    const file = values.get('file')
    if (!(file instanceof File) || !file.size || file.size > 5 * 1024 * 1024) {
      setOperation({ kind: 'error', error: '请选择非空文件，最大为 5 MiB。' })
      return
    }
    const metadata: Record<string, string> = {
      domain: 'civic', visibility: values.has('public') ? 'public' : 'restricted',
    }
    for (const key of ['title', 'document_number', 'document_version', 'document_family_id', 'region',
      'applicable_object', 'service_item', 'effective_from', 'effective_to', 'supersedes']) {
      const value = String(values.get(key) || '').trim()
      if (value) metadata[key] = value
    }
    const body = new FormData()
    body.set('file', file)
    body.set('metadata', JSON.stringify(metadata))
    void processFile('documents', body)
  }

  return <>
    <Hero title="上传文档" subtitle="仅上传有权使用的合成样本。解析通过后，文档将按所选范围发布。" />
    <form className="panel ingest" onSubmit={upload}>
      <fieldset disabled={busy} onChange={event => {
        if (consent.current && event.nativeEvent.target !== consent.current) consent.current.checked = false
      }}>
        <label className="full">选择文件
          <input type="file" name="file" required accept=".pdf,.docx,.xlsx,.pptx,.html,.csv,.txt,.md,.jpg,.jpeg,.png" />
        </label>
        <small className="full">最大 5 MiB，支持 PDF、DOCX、XLSX、PPTX、HTML、CSV、TXT、MD 和 JPEG、PNG 图片。</small>
        <label>标题<input required name="title" maxLength={256} /></label>
        <label>办理事项<input required name="service_item" maxLength={256} /></label>
        <label>文号<input required name="document_number" maxLength={256} /></label>
        <label>版本号<input required name="document_version" placeholder="例如 v1" maxLength={256} /></label>
        <label>政策系列编号<input required name="document_family_id" maxLength={256} placeholder="同一政策的不同版本共用此编号" /></label>
        <label>替代文档编号<input name="supersedes" maxLength={256} placeholder="修订时填写旧版文档编号" /></label>
        <label>所属地区<select aria-label="所属地区" name="region">{regions.map(item => <option key={item}>{item}</option>)}</select></label>
        <label>适用对象<select aria-label="适用对象" name="applicable_object">{recipients.map(item => <option key={item}>{item}</option>)}</select></label>
        <label>生效日期<input required name="effective_from" type="date" defaultValue={demoDay} /></label>
        <label>截止日期<input name="effective_to" type="date" /></label>
        <div className="full permission">
          <label><input type="checkbox" name="public" ref={consent} />允许公开访问</label>
          <small>默认只对授权人员开放。勾选后，所有访客均可查阅、下载此版本。</small>
        </div>
        <button className="primary" type="submit"><Icon name="upload" />上传并解析</button>
      </fieldset>
    </form>
    {operation.kind === 'working' && <Loading>{operation.label}</Loading>}
    {operation.kind === 'error' && <Problem>{operation.error}</Problem>}
    {operation.kind === 'done' && <Receipt result={operation.result} inspect={inspect} />}
    <ReviewQueue session={session} key={revision} busy={busy}
      reparse={id => void processFile('review/' + encodeURIComponent(id) + '/reparse')} />
  </>
}
