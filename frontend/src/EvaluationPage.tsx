import { useTranslation } from './i18n'
import { useState } from 'react'

type Metric = { value: number | null; n: number; total: number; pending: number }
type Side = { manifest: { label: string }; metrics: Record<string, Metric>; usage: unknown; elapsed_ms: number }
type Detail = {
  correct: boolean | null
  record: { response: { status: string; answer: string; citations: unknown[] } | null; trace: unknown; execution: string } | null
  review: unknown
}
type CaseRow = { case_id: string; question: string; primary_task: string; change: string; a: Detail; b: Detail | null }
type Comparison = {
  schema_version: number; a: Side; b: Side | null; cases: CaseRow[]
  pairing: { n: number; total: number; pending: number; delta_percentage_points: number | null }
}

const labels: Record<string, string> = {
  answer_correctness: '回答正确率', behavior_correctness: '行为正确率', retrieval_recall: '候选证据组召回',
  context_recall: '上下文证据组召回', citation_support: '引用支持率', citation_completeness: '引用完整率',
  rag_success: '完整 RAG 成功率',
}
const changes: Record<string, string> = { gain: '改善', regression: '退步', unchanged: '无变化', pending: '待复核' }

export function MetricCell({ metric }: { metric: Metric }) {
  const t = useTranslation()
  return <span className="metric-cell"><strong>{metric.value === null ? '—' :
    `${(metric.value * 100).toFixed(1)}%`}</strong><span>{metric.n}/{metric.total}</span>
    <small>{t("待复核 {0}", metric.pending)}</small></span>
}

export function filterCases<T extends { change: string }>(rows: T[], change: string) {
  return change ? rows.filter((row) => row.change === change) : rows
}

function readComparison(content: string): Comparison {
  const data = JSON.parse(content)
  const validCount = (value: unknown) => Number.isInteger(value) && Number(value) >= 0
  const validSide = (side: Side) => typeof side?.manifest?.label === 'string' &&
    Object.keys(labels).every((key) => {
      const metric = side.metrics?.[key]
      return metric && validCount(metric.n) && validCount(metric.total) && validCount(metric.pending) &&
        metric.n + metric.pending === metric.total &&
        (metric.value === null || (Number.isFinite(metric.value) && metric.value >= 0 && metric.value <= 1))
    })
  if (data?.schema_version !== 1 || !validSide(data.a) || (data.b !== null && !validSide(data.b)) ||
    !Array.isArray(data.cases) || !data.pairing ||
    !['n', 'total', 'pending'].every((key) => validCount(data.pairing[key])) ||
    (data.pairing.delta_percentage_points !== null && !Number.isFinite(data.pairing.delta_percentage_points)) ||
    !data.cases.every((row: CaseRow) => typeof row?.case_id === 'string' && typeof row.question === 'string' &&
      typeof row.primary_task === 'string' && Object.hasOwn(changes, row.change) && row.a)) {
    throw new Error('比较文件格式不受支持')
  }
  return data
}

function JsonDetails({ label, value }: { label: string; value: unknown }) {
  return <details><summary>{label}</summary><pre>{JSON.stringify(value, null, 2)}</pre></details>
}

function CaseDetail({ label, detail }: { label: string; detail: Detail | null }) {
  const t = useTranslation()
  if (!detail) return <section><h3>{label}</h3><p>{t("无对照运行")}</p></section>
  const response = detail.record?.response
  return <section><h3>{label}</h3>
    <p>{response?.status ?? detail.record?.execution ?? t("未运行")}</p>
    {response?.answer && <p className="debug-content">{response.answer}</p>}
    <JsonDetails label={t("引用")} value={response?.citations ?? []} />
    <JsonDetails label={t("检索轨迹")} value={detail.record?.trace ?? null} />
    <JsonDetails label={t("各项评分")} value={detail.review} />
  </section>
}

export default function EvaluationPage() {
  const t = useTranslation()
  const [data, setData] = useState<Comparison>()
  const [error, setError] = useState('')
  const [change, setChange] = useState('')
  const [task, setTask] = useState('')
  const [search, setSearch] = useState('')
  const rows = filterCases(data?.cases ?? [], change).filter((row) =>
    (!task || row.primary_task === task) &&
    `${row.case_id} ${row.question}`.toLowerCase().includes(search.trim().toLowerCase()))
  return <section className="panel library diagnostic-page">
    <h1>{t("质量评估")}</h1>
    <label>{t("导入本地比较文件")} <input type="file" accept=".json,application/json" onChange={(event) => {
      const file = event.target.files?.[0]
      if (!file) return
      const reader = new FileReader()
      reader.onload = () => {
        try {
          setData(readComparison(String(reader.result)))
          setError('')
          setChange('')
          setTask('')
          setSearch('')
        } catch {
          setData(undefined)
          setError("无法读取比较文件，请选择运行器导出的 JSON。")
        }
      }
      reader.onerror = () => setError("无法读取本地文件")
      reader.readAsText(file)
    }} /></label>
    {error && <p role="alert" className="kb-error">{t(error)}</p>}
    {data && <>
      <div className="diagnostic-cards">
        <article><span>{t("两侧均已复核")}</span><strong>{data.pairing.n}/{data.pairing.total}</strong></article>
        <article><span>{t("尚不能配对")}</span><strong>{t("{0} 题", data.pairing.pending)}</strong></article>
        <article><span>{t("已配对子集正确率差值")}</span><strong>{data.pairing.delta_percentage_points === null ? '—' :
          t("{0} 个百分点", data.pairing.delta_percentage_points.toFixed(1))}</strong><small>{t("{0} 题", data.pairing.n)}</small></article>
      </div>
      <div className="kb-table-scroll"><table className="kb-table">
        <thead><tr><th>{t("指标")}</th><th>{data.a.manifest.label}</th><th>{data.b?.manifest.label ?? t("无对照运行")}</th></tr></thead>
        <tbody>{Object.entries(labels).map(([key, label]) => (
          <tr key={key}><th scope="row">{t(label)}</th><td><MetricCell metric={data.a.metrics[key]} /></td>
            <td>{data.b ? <MetricCell metric={data.b.metrics[key]} /> : '—'}</td></tr>
        ))}</tbody>
      </table></div>
      <JsonDetails label={t("两侧配置、执行状态、耗时与用量")} value={{ a: data.a, b: data.b }} />
      <h2>{t("逐题结果")} <small>{t("{0} 题", `${rows.length}/${data.cases.length}`)}</small></h2>
      <div className="indexing-controls">
        <label>{t("变化")} <select value={change} onChange={(e) => setChange(e.target.value)}>
          <option value="">{t("全部")}</option>{Object.entries(changes).map(([key, label]) =>
            <option key={key} value={key}>{t(label)}</option>)}</select></label>
        <label>{t("主任务")} <select value={task} onChange={(e) => setTask(e.target.value)}>
          <option value="">{t("全部")}</option>{[...new Set(data.cases.map((row) => row.primary_task))].sort().map((id) =>
            <option key={id}>{id}</option>)}</select></label>
        <label>{t("搜索")} <input value={search} onChange={(e) => setSearch(e.target.value)} /></label>
      </div>
      {rows.map((row) => <details key={row.case_id} className="evaluation-case">
        <summary>{row.case_id} · {row.primary_task} · {t(changes[row.change] ?? row.change)} · {row.question}</summary>
        <div className="audit-columns"><CaseDetail label={data.a.manifest.label} detail={row.a} />
          <CaseDetail label={data.b?.manifest.label ?? t("对照")} detail={row.b} /></div>
      </details>)}
    </>}
  </section>
}
