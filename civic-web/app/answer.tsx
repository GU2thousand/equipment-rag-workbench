import { useState } from 'react'
import { position } from '../lib/locator'
import { candidateDates, citationSelection } from '../lib/validity'
import { traceReport, type Answer, type OpenDocument, type Session } from '../lib/schema'
import { Loading, Problem, useRead } from './controls'
import { Icon } from './icons'

const titles = {
  answered: '政策解答',
  refused: '暂无法作答',
  clarify: '请补充信息',
  system_error: '服务暂时不可用',
}

function Trace({ id, session }: { id: string, session: Session }) {
  const report = useRead('traces/' + encodeURIComponent(id), session, traceReport)
  if (report.kind === 'pending') return <Loading>正在读取追踪记录…</Loading>
  if (report.kind === 'error') return <Problem>{report.error}</Problem>
  const usage = Object.entries(report.value.usage)
  return <p>请求编号 {report.value.request_id}<br />
    运行编号 {report.value.run_id}<br />
    {usage.map(([key, value]) => <span key={key}>{key} {String(value)}　</span>)}
  </p>
}

function Debug({ result, session, inspect, asOf }: Pick<Props, 'result' | 'session' | 'inspect' | 'asOf'>) {
  const [open, toggle] = useState(false)
  return <details className="debug panel">
    <summary>检索调试</summary>
    <dl className="pairs">
      <dt>状态</dt><dd>{result.status} · {result.reason_code}</dd>
      <dt>查询改写</dt><dd>{result.debug.variants.join(' ／ ') || '无'}</dd>
      <dt>检索意图</dt><dd>{result.debug.intents.join(' · ') || '无'}</dd>
      <dt>缓存状态</dt><dd>{result.cache_status}</dd>
      <dt>阶段耗时</dt><dd>{Object.entries(result.timings_ms).map(([name, ms]) =>
        <span className="metric" key={name}>{name} {ms.toFixed(1)} ms</span>)}</dd>
      <dt>追踪编号</dt><dd>{result.trace_id}</dd>
    </dl>
    {session && <button className="text-button" aria-expanded={open} onClick={() => toggle(!open)}>
      {open ? '收起追踪记录' : '查看追踪记录'}</button>}
    {session && open && <Trace session={session} id={result.trace_id} />}
    <h3>候选片段 · {result.candidates.length}</h3>
    {result.cache_status === 'hit' && <>
      <p>缓存命中，已重新核验引用。本次未重新检索，可按适用日期查看原文。</p>
      {result.citations.map((source, index) => {
        const selection = citationSelection(result, index, asOf)
        return selection && <button key={index} className="candidate"
          onClick={() => inspect(selection)}>
          <span>[{source.citation_id}] {source.title} · {position(source.locator)} · {selection.asOf}</span>
          <small>已核验引文 · {source.document_version}</small>
        </button>
      })}
    </>}
    {result.candidates.flatMap((hit, i) => candidateDates(result, hit, asOf).map(day =>
      <button key={hit.chunk_id + day} className="candidate" onClick={() => inspect({ target: hit, asOf: day })}>
      <span>{i + 1}. {hit.title} · {position(hit.locator)} · {day}</span>
      <small>融合分 {hit.score.toFixed(4)}　{hit.rerank_score != null && '重排分 ' + hit.rerank_score.toFixed(4)}
        {Object.entries(hit.lanes).map(([lane, scores]) =>
          <span key={lane}>　{lane} {Object.entries(scores).map(([k, v]) => k + ' ' + v.toFixed(3)).join(' · ')}</span>)}
      </small>
    </button>))}
    {result.debug.exclusions.length > 0 && <details>
      <summary>已排除的片段 · {result.debug.exclusions.length}</summary>
      <ul>{result.debug.exclusions.map((exclusion, index) =>
        <li key={index}>{exclusion.reason}　{exclusion.chunk_id}</li>)}</ul>
    </details>}
  </details>
}

type Props = {
  result: Answer, question: string, asOf: string, session: Session, inspect: OpenDocument, edit: () => void,
}

export default function AnswerPanel({ result, question, asOf, session, inspect, edit }: Props) {
  const [selected, choose] = useState<number | null>(null)
  function open(index: number) {
    const item = citationSelection(result, index, asOf)
    if (item) {
      choose(index)
      inspect(item)
    }
  }
  return <section aria-label="问答结果" className="result" data-status={result.status}>
    <div className="panel response">
      <div className="split">
        <h2 aria-live="polite">{titles[result.status]}</h2>
        {result.status === 'answered' && <span className="verified"><Icon name="verify" />引用已核验</span>}
      </div>
      <p className="asked">问题 · {question}</p>
      {result.degraded.length > 0 && <Problem>部分服务已降级，涉及 {result.degraded.join('、')}。</Problem>}
      {result.status === 'answered' ? <>
        {result.claims.map((fact, i) => <p className="prose" key={fact.claim_id}>
          {fact.text} <button className="reference" onClick={() => open(i)}
            aria-label={'定位引文 ' + (i + 1)}>[{fact.citation_id}]</button>
        </p>)}
        <h3>引用依据 · {result.citations.length}</h3>
        <div className="sources">{result.citations.map((source, index) => <button key={index}
          className="source" aria-label={'查看原文 ' + (index + 1) + ' ' + source.title + ' ' + position(source.locator)}
          data-active={index === selected} onClick={() => open(index)}>
          <strong>[{source.citation_id}] {source.title}</strong>
          <span>{source.document_number} · {source.document_version} · {position(source.locator)}</span>
          <q>{source.quote}</q>
          <span className="source-action">查看原文 <Icon name="arrow" size={15} /></span>
        </button>)}</div>
      </> : <>
        <p className="prose">{result.answer}</p>
        <p className="reason">原因代码 · {result.reason_code}</p>
        <button className="text-button" onClick={edit}>
          {result.status === 'clarify' ? '补充咨询条件' : '修改问题'}<Icon name="arrow" />
        </button>
      </>}
    </div>
    <Debug result={result} session={session} inspect={inspect} asOf={asOf} />
  </section>
}
