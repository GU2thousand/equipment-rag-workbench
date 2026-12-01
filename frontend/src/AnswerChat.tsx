import { useTranslation } from './i18n'
import { Fragment, useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { allowedMarkers, applyDraft, streamEvents } from './api/answering'

type Source = {
  citation_id: string
  doc_id: string
  filename: string
  locator: Record<string, unknown>
  text: string
  metadata?: { source_kind?: string; unverified?: boolean }
}
type Answer = {
  status: 'answered' | 'refused' | 'clarify'
  answer: string
  citations: Source[]
  missing: string
  run_id: string
  ledger?: { text: string; evidence: { citation_id: string; quote: string; matched: boolean }[] }[]
  condition?: { state: string; note: string }
  calc?: { id: string; formula: string; result: string }[]
}
type Turn = {
  question: string
  draft: string
  runId?: string
  answer?: Answer
  error?: string
  stopped?: boolean
}
type Phase = 'idle' | 'sending' | 'streaming' | 'done' | 'stopped' | 'error'
type Trace = {
  candidates: Source[]
  context: Source[]
  selection: { excluded: { chunk_id: string; reason: string }[]; max_chars?: number; text_chars?: number }
  timing: Record<string, number>
  parameters: Record<string, number>
}

function draftAnswer(text: string) {
  const content = text.match(/"answer"\s*:\s*"((?:\\.|[^"\\])*)/)?.[1]
  if (!content) return ''
  try {
    return JSON.parse('"' + content + '"') as string
  } catch {
    return content.replace(/\\n/g, '\n')
  }
}

function AnswerText({ answer, select }: { answer: Answer; select: (source: Source) => void }) {
  const ids = allowedMarkers(answer.answer, answer.citations.map((source) => source.citation_id))
  return answer.answer.split(/(\[c\d+\])/g).map((part, index) => {
    const id = part.slice(1, -1)
    const source = ids.includes(id) && answer.citations.find((item) => item.citation_id === id)
    return source
      ? <sup key={index}><button type="button" onClick={() => select(source)}>{id}</button></sup>
      : <Fragment key={index}>{part}</Fragment>
  })
}

function SearchTrace({ runId }: { runId: string }) {
  const t = useTranslation()
  const [trace, setTrace] = useState<Trace>()
  const [error, setError] = useState('')
  return (
    <details className="search-trace" onToggle={(event) => {
      if (!event.currentTarget.open || trace) return
      fetch(`/api/traces/${runId}`).then(async (response) => {
        if (!response.ok) throw new Error(t("读取追踪失败"))
        setTrace(await response.json())
      }).catch(() => setError("读取追踪失败，请重新展开"))
    }}>
      <summary>{t("查看检索过程与上下文预算")}</summary>
      {error && <p role="alert">{t(error)}</p>}
      {trace && <>
        <p>{t("{0} 条候选 · {1} 条上下文 · {2} 条排除", trace.candidates.length, trace.context.length, trace.selection.excluded.length)}</p>
        {trace.selection.max_chars !== undefined && <p>
          {t("正文 {0} / {1} 字符", trace.selection.text_chars ?? 0, trace.selection.max_chars)}
        </p>}
        <pre>{JSON.stringify({
          candidates: trace.candidates, context: trace.context, excluded: trace.selection.excluded,
          parameters: trace.parameters, timing: trace.timing,
        }, null, 2)}</pre>
      </>}
    </details>
  )
}

function VisualTranscriptNotice({ source }: { source: Source }) {
  const t = useTranslation()
  if (source.metadata?.source_kind !== 'vision_transcript' || !source.metadata.unverified) return null
  return <small>{t("视觉转写，未经人工核验")}</small>
}

function SourceDialog({ source, close }: { source: Source; close: () => void }) {
  const t = useTranslation()
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    if (!dialog.current?.open) dialog.current?.showModal()
  }, [])
  return (
    <dialog ref={dialog} className="blocks-drawer" aria-label={t("引用原文")} onClose={close}>
      <header><div><h2>{t("引用原文")} {source.citation_id}</h2><p>{source.filename}</p></div>
        <button type="button" onClick={() => dialog.current?.close()}>{t("关闭")}</button></header>
      <pre>{JSON.stringify(source.locator, null, 2)}</pre>
      <article><VisualTranscriptNotice source={source} /><p>{source.text}</p></article>
      <p><a href={`/api/documents/${source.doc_id}/source`}>{t("下载原件")}</a></p>
    </dialog>
  )
}

export default function AnswerChat({ question, setQuestion, children }: {
  question: string
  setQuestion: (text: string) => void
  children: ReactNode
}) {
  const t = useTranslation()
  const [turns, setTurns] = useState<Turn[]>([])
  const [phase, setPhase] = useState<Phase>('idle')
  const [mode, setMode] = useState('single')
  const [source, setSource] = useState<Source>()
  const [activeSources, setActiveSources] = useState<Source[]>([])
  const request = useRef<AbortController | null>(null)
  const pending = phase === 'sending' || phase === 'streaming'

  useEffect(() => () => request.current?.abort(), [])

  function changeTurn(index: number, change: (turn: Turn) => Turn) {
    setTurns((current) => current.map((turn, i) => i === index ? change(turn) : turn))
  }

  async function send() {
    const text = question.trim()
    if (!text || request.current) return
    const controller = new AbortController()
    request.current = controller
    const index = turns.length
    const history = mode === 'history' ? turns.flatMap((turn) => turn.answer ? [
      { role: 'user', content: turn.question }, { role: 'assistant', content: turn.answer.answer },
    ] : []).slice(-6) : []
    setTurns((current) => [...current, { question: text, draft: '' }])
    setQuestion('')
    setPhase('sending')
    setActiveSources([])
    try {
      await streamEvents(text, history, controller.signal, (event, payload) => {
        if (controller.signal.aborted || request.current !== controller) return
        if (event === 'run') {
          changeTurn(index, (turn) => ({ ...turn, runId: (payload as { run_id: string }).run_id }))
        } else if (event === 'draft') {
          setPhase('streaming')
          changeTurn(index, (turn) => turn.stopped ? turn : ({
            ...turn, draft: applyDraft(turn.draft, (payload as { text: string }).text, 'streaming'),
          }))
        } else if (event === 'answer') {
          const answer = payload as Answer
          setPhase('done')
          setActiveSources(answer.citations)
          changeTurn(index, (turn) => ({ ...turn, answer, draft: '', runId: answer.run_id }))
        } else if (event === 'error') {
          const error = payload as { message: string; run_id: string }
          setPhase('error')
          changeTurn(index, (turn) => ({ ...turn, draft: '', error: error.message, runId: error.run_id }))
        }
      })
    } catch (error) {
      if (!controller.signal.aborted) {
        setPhase('error')
        changeTurn(index, (turn) => ({ ...turn, draft: '',
          error: error instanceof Error ? error.message : "问答请求失败" }))
      }
    } finally {
      if (request.current === controller) request.current = null
    }
  }

  function stop() {
    if (!request.current) return
    request.current.abort()
    request.current = null
    setPhase('stopped')
    changeTurn(turns.length - 1, (turn) => ({ ...turn, stopped: true }))
  }

  return (
    <section className="panel chat answer-chat">
      {!turns.length ? children : <div className="answer-layout">
        <div className="turn-list">
          {turns.map((turn, index) => (
            <section className="answer-turn" key={index}>
              <p className="question-bubble">{turn.question}</p>
              <div className={`answer-card ${turn.answer?.status ?? ''}`}>
                {turn.answer ? <>
                  {turn.answer.status !== 'answered' && <strong>{turn.answer.status === 'refused' ? t("资料不足") : t("需要补充信息")}</strong>}
                  <p><AnswerText answer={turn.answer} select={(item) => {
                    setSource(item)
                    setActiveSources(turn.answer?.citations ?? [])
                  }} /></p>
                  {turn.answer.missing && <p className="answer-missing">{turn.answer.missing}</p>}
                  {turn.answer.condition && <details className="search-trace">
                    <summary>{t("生成核验")}</summary>
                    <p>{t("条件状态：")}{turn.answer.condition.state} · {turn.answer.condition.note}</p>
                    {turn.answer.ledger?.map((entry, i) => <div key={i}>
                      <strong>{entry.text}</strong>
                      {entry.evidence.map((source, j) => <blockquote key={j}>
                        {source.citation_id} · {source.matched ? t("摘录命中") : t("摘录未命中")}<br />{source.quote}
                      </blockquote>)}
                    </div>)}
                    {turn.answer.calc?.map((step) => <p key={step.id}>{t("后端计算：")}{step.formula} = {step.result}</p>)}
                  </details>}
                  <SearchTrace runId={turn.answer.run_id} />
                </> : <>
                  {turn.stopped ? <strong>{t("已停止接收")}</strong> : turn.error ? <p role="alert">{t(turn.error)}</p> : <strong>{t("草稿 · 等待校验")}</strong>}
                  {turn.draft && <p>{draftAnswer(turn.draft)}</p>}
                </>}
                {turn.runId && <small className="run-id">{t("运行编号")} <code>{turn.runId}</code></small>}
              </div>
            </section>
          ))}
        </div>
        <aside className="reference-sources">
          <h2>{t("参考来源")}</h2>
          {activeSources.map((item) => (
            <button type="button" key={item.citation_id} onClick={() => setSource(item)}>
              <strong>{item.citation_id} · {item.filename}</strong>
              <code>{JSON.stringify(item.locator)}</code>
              <VisualTranscriptNotice source={item} />
              <span>{item.text.slice(0, 110)}</span>
            </button>
          ))}
        </aside>
      </div>}
      <form className="composer" onSubmit={(event) => { event.preventDefault(); void send() }}>
        <label className="chat-mode">{t("对话设置")} <select value={mode} onChange={(event) => setMode(event.target.value)}>
          <option value="single">{t("单轮问答")}</option><option value="history">{t("带历史")}</option>
        </select></label>
        <textarea aria-label={t("向知识库提问")} placeholder={t("向知识库提问，答案可以回到原文核对…")}
          value={question} onChange={(event) => setQuestion(event.target.value)} onKeyDown={(event) => {
            if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.nativeEvent.isComposing) {
              event.preventDefault()
              void send()
            }
          }} />
        <div className="composer-bar"><span>{t("知识库资料")}</span>
          {pending ? <button type="button" className="kb-button" onClick={stop}>{t("停止接收")}</button>
            : <button type="submit" className="kb-button" disabled={!question.trim()}>{t("发送")}</button>}
        </div>
      </form>
      {source && <SourceDialog source={source} close={() => setSource(undefined)} />}
    </section>
  )
}
