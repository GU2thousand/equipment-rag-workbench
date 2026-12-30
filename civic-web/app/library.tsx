import { useEffect, useRef, useState, type FormEvent } from 'react'
import { request, message } from '../lib/api'
import { position } from '../lib/locator'
import { catalog, detail, type Detail, type DocumentSelection, type OpenDocument, type Policy, type Session, type Target } from '../lib/schema'
import { validityOn } from '../lib/validity'
import { Hero, Loading, Modal, Problem, demoDay, regions, useAction, useRead } from './controls'
import { Icon } from './icons'

const status = { ACTIVE: '已发布', EXPIRED: '已到期', DEPRECATED: '已替代', PENDING_REVIEW: '待复核' }
const limit = 10

function Version({ doc, asOf }: { doc: Policy, asOf: string }) {
  const label = validityOn(doc, asOf)
  return <span className={label === '有效' ? 'badge valid' : 'badge'}>{doc.document_version} · {label}</span>
}

function validity(doc: Policy) {
  if (!doc.effective_from) return '未标注生效日期'
  return doc.effective_from + (doc.effective_to ? ' 至 ' + doc.effective_to : ' 起施行')
}

type Listings = {
  session: Session, inspect: OpenDocument, query: string, page: number, paginate: (page: number) => void,
}

function Results({ session, query, inspect, page, paginate }: Listings) {
  const state = useRead('documents?' + query + '&offset=' + page * limit, session, catalog)
  if (state.kind === 'pending') return <Loading>正在检索政策…</Loading>
  if (state.kind === 'error') return <Problem>{state.error}</Problem>
  const { items, total } = state.value
  if (!total) return <section className="empty" role="status">
    <Icon name="search" size={30} />
    <h2>没有找到相关政策</h2>
    <p>尝试缩短关键词，或更改地区、版本和查询日期。</p>
  </section>
  const pages = Math.ceil(total / limit)
  const asOf = new URLSearchParams(query).get('as_of') || demoDay
  return <section aria-label="检索结果" className="listings">
    <div className="split">
      <h2>检索结果 <span>{total}</span></h2><small>查询日 {asOf} · 第 {page + 1} / {pages} 页</small>
    </div>
    <div className="panel records">
      {items.map(doc => <button className="record" key={doc.document_id} onClick={() => inspect({ target: doc, asOf })}>
        <span className="record-icon"><Icon name="document" size={23} /></span>
        <span className="record-main">
          <span><strong>{doc.title}</strong><Version doc={doc} asOf={asOf} /></span>
          <small><span>{doc.document_number}</span><span>{doc.applicable_object}</span><span>{validity(doc)}</span></small>
          {doc.visibility === 'restricted' && <small><Icon name="lock" size={13} />受限访问</small>}
        </span>
        <Icon name="next" />
      </button>)}
    </div>
    {pages > 1 && <div className="pagination">
      <button className="secondary" disabled={!page} onClick={() => paginate(page - 1)}>
        <Icon name="previous" />上一页</button>
      <span>{page + 1} / {pages}</span>
      <button className="secondary" disabled={page + 1 >= pages} onClick={() => paginate(page + 1)}>
        下一页<Icon name="next" /></button>
    </div>}
  </section>
}

export function Library({ session, inspect }: { session: Session, inspect: OpenDocument }) {
  const starter = 'domain=civic&version=current&as_of=' + demoDay + '&limit=' + limit
  const [query, setQuery] = useState({ params: starter, page: 0, revision: 0 })
  const top = useRef<HTMLFormElement>(null)

  function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const params = new URLSearchParams({ domain: 'civic', limit: String(limit), as_of: demoDay })
    for (const key of ['region', 'version', 'as_of', 'search']) {
      const value = String(form.get(key) || '').trim()
      if (value) params.set(key, value)
    }
    setQuery({ params: params.toString(), page: 0, revision: query.revision + 1 })
  }

  function paginate(page: number) {
    setQuery({ ...query, page })
    top.current?.scrollIntoView({ block: 'start' })
  }

  return <>
    <Hero title="政策检索" subtitle="按事项、文件标题或文号查找政策，也可回看指定日期的历史版本。" />
    <form className="filters panel" ref={top} onSubmit={search}>
      <label className="keyword">关键词<input type="search" name="search" placeholder="输入事项、标题或文号" maxLength={256} /></label>
      <label>所属地区<select aria-label="所属地区" name="region" onChange={e => e.target.form?.requestSubmit()}>
        <option value="">全部地区</option>
        {regions.map(r => <option key={r}>{r}</option>)}
      </select></label>
      <label>政策版本<select aria-label="政策版本" name="version" onChange={e => e.target.form?.requestSubmit()}>
        <option value="current">现行版本</option>
        <option value="history">历史版本</option>
        <option value="all">全部版本</option>
      </select></label>
      <label>查询日期<input type="date" name="as_of" defaultValue={demoDay} /></label>
      <button type="submit" className="primary"><Icon name="search" />搜索</button>
    </form>
    <Results key={query.revision + '-' + query.page} query={query.params} page={query.page}
      session={session} inspect={inspect} paginate={paginate} />
  </>
}

function Download({ doc, session }: { doc: Policy, session: Session }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const action = useAction()
  async function download() {
    setBusy(true)
    setError('')
    const signal = action.start()
    try {
      const result = await request('documents/' + encodeURIComponent(doc.document_id) + '/original', session, { signal })
      const blob = await result.blob()
      if (!blob.size || blob.type !== 'application/octet-stream') throw new Error('Invalid attachment')
      if (signal.aborted) return
      const link = document.createElement('a')
      link.href = URL.createObjectURL(blob)
      link.download = doc.filename || 'document.bin'
      link.click()
      setTimeout(() => URL.revokeObjectURL(link.href), 1000)
    } catch (error) {
      if (!signal.aborted) setError(message(error))
    } finally {
      if (!signal.aborted) setBusy(false)
    }
  }
  return <>
    <button className="secondary" disabled={busy} onClick={download}><Icon name="download" />
      {busy ? '正在下载…' : '下载原件'}</button>
    {error && <Problem>{error}</Problem>}
  </>
}

function Blocks({ blocks, target }: { blocks: Detail['blocks'], target: Target }) {
  const selected = 'block_id' in target ? target.block_id : null
  const pages = new Map<number, string>()
  for (const block of blocks) {
    const page = block.locator.page_number
    if (page && !pages.has(page)) pages.set(page, block.block_id)
  }
  function jump(blockId: string) {
    const block = document.getElementById('block-' + blockId)
    block?.focus({ preventScroll: true })
    block?.scrollIntoView({ block: 'center' })
  }
  useEffect(() => { if (selected) jump(selected) }, [selected])
  return <>
    <div className="split block-heading">
      <h3>解析原文 · {blocks.length} 段</h3>
      {pages.size > 0 && <label>跳转页码<select aria-label="跳转页码" value="" onChange={e => jump(e.target.value)}>
        <option value="" disabled>选择页码</option>
        {Array.from(pages, ([page, id]) => <option key={page} value={id}>第 {page} 页</option>)}
      </select></label>}
    </div>
    {selected && !blocks.some(b => b.block_id === selected) &&
      <Problem>无法匹配对应的原文片段，请核对文档与版本。</Problem>}
    {blocks.map(block => <article id={'block-' + block.block_id} tabIndex={-1} key={block.block_id}
      data-selected={block.block_id === selected} className="block">
      <div>{block.block_id === selected && <strong>引用位置</strong>}{position(block.locator)}</div>
      {block.heading_path.length > 0 && <small>{block.heading_path.join(' / ')}</small>}
      {block.kind === 'table_row' && !!block.headers?.length && <small>{block.headers.join(' · ')}</small>}
      <p className="prose">{block.original_text}</p>
      {block.footnotes?.map(note => <small key={note}>{note}</small>)}
    </article>)}
    {!blocks.length && <p>尚无可展示的原文片段。</p>}
  </>
}

type ReaderProps = DocumentSelection & { session: Session, close: () => void }

export function Reader({ target, asOf, session, close }: ReaderProps) {
  const state = useRead('documents/' + encodeURIComponent(target.document_id), session, detail)
  return <Modal name="政策详情" onClose={close}>
    {state.kind === 'pending' && <Loading>正在读取政策原文…</Loading>}
    {state.kind === 'error' && <Problem>{state.error}</Problem>}
    {state.kind === 'ready' && <DocumentView data={state.value} session={session} target={target} asOf={asOf} />}
  </Modal>
}

function DocumentView({ data, session, target, asOf }: DocumentSelection & { data: Detail, session: Session }) {
  const doc = data.document
  if (doc.document_id !== target.document_id) return <Problem>文档编号不一致，请重新检索。</Problem>
  return <div className="reader">
    <div className="split"><Version doc={doc} asOf={asOf} /><Download doc={doc} session={session} /></div>
    <h2>{doc.title}</h2>
    <p>{doc.document_number} · {validity(doc)}</p>
    <dl className="pairs">
      <dt>判定日期</dt><dd>{asOf}</dd>
      <dt>版本状态</dt><dd>{status[doc.status]}</dd>
      <dt>办理事项</dt><dd>{doc.service_item}</dd>
      <dt>适用范围</dt><dd>{doc.region} · {doc.applicable_object}</dd>
      <dt>系列编号</dt><dd>{doc.document_family_id}</dd>
      <dt>文档编号</dt><dd>{doc.document_id}</dd>
      {doc.supersedes && <><dt>替代文档</dt><dd>{doc.supersedes}</dd></>}
      <dt>文件名</dt><dd>{doc.filename}</dd>
      {doc.publisher && <><dt>发布机构</dt><dd>{doc.publisher}</dd></>}
    </dl>
    {doc.synthetic && <p className="notice">合成政策资料，仅供演示。</p>}
    <Blocks blocks={data.blocks} target={target} />
  </div>
}
