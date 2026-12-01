import json
from html import escape

from .runtime import dump, jsonl, load, summarize

LABELS = {
    "answer_correctness": "回答正确率",
    "behavior_correctness": "行为正确率",
    "retrieval_recall": "候选证据组召回",
    "context_recall": "上下文证据组召回",
    "citation_support": "引用支持率",
    "citation_completeness": "引用完整率",
    "rag_success": "完整 RAG 成功率",
}


def json_text(value):
    return escape(json.dumps(value, ensure_ascii=False, indent=2))


def write_report(directory):
    manifest = load(directory / "manifest.json")
    cases = load(directory / "cases.json")
    reviews = load(directory / "reviews.json")
    records = jsonl(directory / "records.jsonl")
    summary = summarize(cases, reviews, records)
    dump(directory / "summary.json", summary)
    rows = []
    for name, item in summary["metrics"].items():
        value = "待复核" if item["value"] is None and item["total"] else (
            "不适用" if item["value"] is None else f"{item['value']:.1%}"
        )
        rows.append(f"<tr><th scope='row'>{LABELS[name]}</th><td>{value}</td>"
                    f"<td>{item['n']}/{item['total']}</td><td>{item['pending']}</td></tr>")
    by_record = {row["case_id"]: row for row in records}
    by_review = {row["case_id"]: row for row in reviews}
    details = []
    for case in cases:
        case_id = case["case_id"]
        details.append(
            f"<details><summary>{escape(case_id)} · {escape(case['question'])}</summary>"
            f"<h3>答卷与追踪</h3><pre>{json_text(by_record.get(case_id))}</pre>"
            f"<h3>本地评分标准</h3><pre>{json_text(case)}</pre>"
            f"<h3>复核</h3><pre>{json_text(by_review[case_id])}</pre></details>"
        )
    banner = ("<p class='banner'>固定响应演练，不代表模型能力。</p>"
              if manifest["mode"] == "fixed_response" else "")
    page = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(manifest['label'])} · RAG 评估</title>
<style>
:root {{ font: 16px system-ui,sans-serif; color:#172b45; background:#effbfd }}
body {{ max-width:1100px; margin:32px auto; padding:0 18px }}
table,details {{ background:white; border:1px solid #dbe6f5; border-radius:12px }}
table {{ width:100%; border-spacing:0 }}
td,th {{ padding:12px; text-align:left; border-bottom:1px solid #dbe6f5 }}
details {{ margin-block:8px; padding:12px }}
summary {{ cursor:pointer }}
pre {{ white-space:pre-wrap; overflow-wrap:anywhere; max-height:36em; overflow:auto; background:#f5f8fd; padding:12px }}
.banner {{ padding:12px; background:#fff2c8; border-radius:8px }}
</style></head>
<body><h1>{escape(manifest['label'])} · RAG 评估</h1>{banner}
<p>计划 {manifest['case_count']} 题，记录 {len(records)} 题。n/total 表示已判项数与适用项总数。</p>
<p>证据组按可比较的块编号核对，编号或定位缺失的组待复核。</p>
<table><thead><tr><th>指标</th><th>结果</th><th>n/total</th><th>待复核</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>
<h2>题型样本数</h2><pre>{json_text(summary['primary_task_counts'])}</pre>
<h2>逐题记录</h2>{''.join(details)}</body></html>"""
    (directory / "report.html").write_text(page, encoding="utf-8")
    return summary
