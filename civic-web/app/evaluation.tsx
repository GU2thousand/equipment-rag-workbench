import { passRate } from '../lib/metrics'
import { evaluation, type Session } from '../lib/schema'
import { Hero, Loading, Problem, useRead } from './controls'
import { Icon } from './icons'

const names: Record<string, string> = {
  S0: '基线', S1: '解析与分块', S2: '理解与改写', S3: '混合检索与重排', S4: '引用校验与拒答',
}

function ratio(value: number | null) {
  return value == null ? '未测' : (value * 100).toFixed(1) + '%'
}

export default function Evaluation({ session }: { session: Session }) {
  const state = useRead('evaluation', session, evaluation)
  return <>
    <Hero title="评测结果" subtitle="查看离线合成数据的分阶段汇总。所有通过率均保留待判与错误样本。" />
    {state.kind === 'pending' && <Loading>正在读取评测结果…</Loading>}
    {state.kind === 'error' && <Problem>{state.error}</Problem>}
    {state.kind === 'ready' && (!state.value.stages.length
      ? <section className="empty" role="status">
          <Icon name="chart" size={30} /><h2>暂无评测结果</h2><p>导入评测汇总后，可在这里查看各阶段指标。</p>
        </section>
      : <section aria-label="阶段评测">
          <div className="split evaluation-title">
            <h2>{state.value.mode === 'offline-synthetic-dev' ? '开发集' : '测试集'}</h2>
            <small>{state.value.mode}</small>
          </div>
          <div className="panel evaluation">
            {state.value.stages.map(row => {
              const rate = passRate(row.passed, row.total)
              return <article key={row.stage}>
                <h3><span>{row.stage}</span>{names[row.stage]}</h3>
                <div className="rate">
                  <strong>{rate}</strong><span>通过 {row.passed} / {row.total}</span>
                  {row.total > 0 && <progress aria-label={row.stage + ' 通过率'} max={row.total} value={row.passed} />}
                </div>
                <dl>
                  <div><dt>Recall@5</dt><dd>{ratio(row.recall5)}</dd></div>
                  <div><dt>MRR@5</dt><dd>{row.mrr5?.toFixed(3) ?? '未测'}</dd></div>
                  <div><dt>P95 耗时</dt><dd>{row.p95_ms == null ? '未测' : row.p95_ms.toFixed(1) + ' ms'}</dd></div>
                  <div><dt>待判</dt><dd>{row.pending}</dd></div>
                  <div><dt>错误</dt><dd>{row.errors}</dd></div>
                </dl>
              </article>
            })}
          </div>
          <p className="note">Recall@5 表示前五条结果中的召回率，MRR@5 衡量正确结果的排名。P95 为第 95 百分位耗时。</p>
        </section>)}
  </>
}
