import { useRef, useState, type FormEvent } from 'react'
import { consult, message } from '../lib/api'
import type { Answer, OpenDocument, Session } from '../lib/schema'
import { Icon, type SymbolName } from './icons'
import { Loading, Problem, demoDay, recipients, regions, useAction } from './controls'
import AnswerPanel from './answer'

const examples: { icon: SymbolName, title: string, question: string }[] = [
  { icon: 'book', title: '申请材料', question: '云溪区社会组织首次申请社区书屋资助需要哪些材料？' },
  { icon: 'clock', title: '办理时限', question: '石桥区家庭申请绿色家电补贴的办理时限是多久？' },
  { icon: 'leaf', title: '受理条件', question: '云溪区企业申请雨水花园改造有哪些受理条件？' },
]

type Progress =
  | { kind: 'idle' }
  | { kind: 'streaming', text: string }
  | { kind: 'done', result: Answer, question: string, asOf: string }
  | { kind: 'error', error: string }

export default function Consultation({ session, inspect }: { session: Session, inspect: OpenDocument }) {
  const [progress, setProgress] = useState<Progress>({ kind: 'idle' })
  const [question, setQuestion] = useState('')
  const [region, setRegion] = useState('')
  const [recipient, setRecipient] = useState('')
  const [day, setDay] = useState('')
  const [expanded, setExpanded] = useState(false)
  const input = useRef<HTMLTextAreaElement>(null)
  const action = useAction()
  const busy = progress.kind === 'streaming'
  const home = progress.kind === 'idle'

  function reset(value: string) {
    action.cancel()
    setProgress({ kind: 'idle' })
    setQuestion(value)
    setRegion('')
    setRecipient('')
    setDay('')
    setExpanded(false)
    input.current?.focus()
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const prompt = question.trim()
    if (!prompt || busy) return
    const signal = action.start()
    setProgress({ kind: 'streaming', text: '' })
    const query = { question: prompt, region, applicable_object: recipient, as_of: day || null }
    try {
      const result = await consult(query, session, signal, part => {
        if (!signal.aborted) setProgress(old => old.kind === 'streaming' ? { ...old, text: old.text + part } : old)
      })
      if (!signal.aborted) setProgress({ kind: 'done', result, question: prompt, asOf: day || demoDay })
    } catch (error) {
      if (!signal.aborted) setProgress({ kind: 'error', error: message(error) })
    }
  }

  return <div className={'consult' + (home ? '' : ' active')}>
    {home ? <div className="welcome">
      <div className="eyebrow"><span />岚川市 · 政务知识库</div>
      <h1>想了解哪项政策？</h1>
      <p>查申请材料、办理时限和受理条件，<wbr />每条解答都可追溯原文。</p>
    </div> : <div className="compact-title">
      <h1>问答咨询</h1>
      <button className="text-button" onClick={() => reset('')}><Icon name="plus" />新咨询</button>
    </div>}
    <form className="composer" onSubmit={submit}>
      <textarea aria-label="咨询问题" ref={input} required maxLength={2000}
        value={question} disabled={busy} placeholder="输入办事问题，写明地区和事项…"
        onChange={e => setQuestion(e.target.value)}
        onKeyDown={e => {
          if (e.key === 'Enter' && !e.nativeEvent.isComposing && (e.ctrlKey || e.metaKey)) {
            e.preventDefault()
            e.currentTarget.form?.requestSubmit()
          }
        }} />
      <div id="additional" className="extra" hidden={!expanded}>
        <label>适用对象<select aria-label="适用对象" disabled={busy} value={recipient} onChange={e => setRecipient(e.target.value)}>
          <option value="">按问题判断</option>
          {recipients.filter(r => r !== '不限').map(r => <option key={r}>{r}</option>)}
        </select></label>
        <label>政策适用日期<input type="date" disabled={busy} value={day} onChange={e => setDay(e.target.value)} /></label>
        <button type="button" className="text-button" disabled={busy}
          onClick={() => { setDay(''); setRecipient('') }}>清除条件</button>
      </div>
      <div className="composer-bar">
        <label className="region">
          <Icon name="pin" />
          <select aria-label="咨询地区" value={region} disabled={busy} onChange={e => setRegion(e.target.value)}>
            <option value="">全部地区</option>
            {regions.map(item => <option key={item}>{item}</option>)}
          </select>
          <Icon name="down" size={15} />
        </label>
        <button type="button" className="conditions" aria-expanded={expanded} aria-controls="additional"
          onClick={() => setExpanded(!expanded)}>
          <Icon name="filter" />更多条件{(recipient || day) && ' ' + (Number(!!recipient) + Number(!!day))}
        </button>
        <span className="count">{question.length} / 2000</span>
        {busy ? <button type="button" className="secondary" onClick={() => { action.cancel(); setProgress({ kind: 'idle' }) }}>
          <Icon name="stop" />停止</button> :
          <button type="submit" className="primary" disabled={!question.trim()}>提交问题<Icon name="send" size={19} /></button>}
      </div>
    </form>
    {progress.kind === 'streaming' && <div className="result panel" aria-busy="true">
      <Loading>{progress.text ? '正在接收回答…' : '正在检索政策并核对引用…'}</Loading>
      <p className="prose">{progress.text}</p>
    </div>}
    {progress.kind === 'error' && <Problem>{progress.error}</Problem>}
    {progress.kind === 'done' && <AnswerPanel {...progress} session={session} inspect={inspect}
      edit={() => { setExpanded(true); input.current?.focus() }} />}
    {home && <section className="examples" aria-label="示例问题">
      <h2>试试这些问题</h2>
      <div>{examples.map(({ icon, title, question: prompt }) => <button key={title} onClick={() => reset(prompt)}>
        <span className="example-title"><Icon name={icon} size={20} />{title}<Icon name="arrow" /></span>
        <span>{prompt}</span>
      </button>)}</div>
    </section>}
  </div>
}
