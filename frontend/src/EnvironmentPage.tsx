import { useTranslation } from './i18n'
import { useEffect, useState } from 'react'
import { fetchHealth } from './api/health'

type Service = { configured: boolean; last_call: { status: string; detail: string; at: string } | null }
type Cloud = { bailian: Service; docmind: Service; config: Record<string, string | number> }
type Milvus = { reachable: boolean; collection_exists: boolean; count: number }

export default function EnvironmentPage() {
  const t = useTranslation()
  const [health, setHealth] = useState<boolean>()
  const [milvus, setMilvus] = useState<Milvus>()
  const [cloud, setCloud] = useState<Cloud>()
  const [errors, setErrors] = useState<string[]>([])
  useEffect(() => {
    let active = true
    async function read<T>(url: string, apply: (value: T) => void, label: string) {
      try {
        const response = await fetch(url)
        if (!response.ok) throw new Error(String(response.status))
        const data = await response.json()
        if (active) apply(data)
      } catch {
        if (active) setErrors((items) => [...items, label])
      }
    }
    fetchHealth().then(() => { if (active) setHealth(true) },
      () => { if (active) setHealth(false) })
    void read('/api/services/milvus', setMilvus, 'Milvus')
    void read('/api/services/cloud', setCloud, "云服务")
    return () => { active = false }
  }, [])

  const cards = [
    { name: t("后端"), configured: true, result: health === undefined ? t("等待检查") : health ? t("可响应（仅进程）") : t("请求失败") },
    { name: 'Milvus', configured: milvus?.reachable ? true : undefined,
      result: milvus ? t("可连接 · {0} 条向量", milvus.count) : t("暂无验证结果") },
    ...([{ name: t("百炼"), service: cloud?.bailian }, { name: 'DocMind', service: cloud?.docmind }].map(({ name, service }) => ({
      name, configured: service?.configured,
      result: service?.last_call ? `${service.last_call.detail} · ${new Date(service.last_call.at).toLocaleString()}` : t("暂无调用记录"),
    }))),
  ]

  return <section className="panel library diagnostic-page">
    <h1>{t("环境检查")}</h1>
    <div className="diagnostic-cards environment-cards">{cards.map((card) => <article key={card.name}>
      <h2>{card.name}</h2>
      <dl><dt>{t("配置存在")}</dt><dd>{card.configured === undefined ? t("未知") : card.configured ? t("是") : t("否")}</dd>
        <dt>{t("最近一次调用")}</dt><dd>{card.result}</dd></dl>
    </article>)}</div>
    {errors.length > 0 && <p role="alert" className="kb-error">{errors.map((label) => t("{0}状态读取失败", t(label))).join(' · ')}</p>}
    {cloud && <><h2>{t("生效配置")}</h2><table className="kb-table"><tbody>
      {Object.entries(cloud.config).map(([key, value]) => <tr key={key}><th scope="row">{key}</th><td>{value}</td></tr>)}
    </tbody></table></>}
  </section>
}
