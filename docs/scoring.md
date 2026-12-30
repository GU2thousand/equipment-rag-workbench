# CivicKB 判分与标注参考

`evaluation.civic_scoring` 只读取运行结束后的题目与输出。运行者向引擎提交原始问题，随后调用 `score(case, result, chunks=index)`。其中 `index` 是本阶段的 `chunk_id` 到 `Chunk` 映射。调用失败时传入 `None`。没有进入最终候选的检索片段需要这份索引才能复核。

## 逐题记录

`score` 返回可保存为 JSON 的记录。每题保留 `case_id`、题目与标签的 `case_hash`、`status`、`reason_code`、各证据组首个命中排名、检查结果与 `failures`。题目摘要使用键排序、紧凑分隔符和 UTF-8 JSON 的 SHA-256。

| 状态 | 判定 |
| --- | --- |
| `pass` | 行为、理由与全部适用规则通过 |
| `fail` | 已收到业务响应，至少一项判定失败 |
| `error` | 未收到结果、问题串错、检索致命错误或 `system_error`。全对率记错 |
| `pending` | 标签缺失或互相矛盾，无法依据本规则判定 |

`annotation_status` 原样保留。生成题可以得到规则分。`semantic_review=not_performed` 表示本工具没有独立完成语义审查。规则会漏掉部分改写、隐含条件和跨句矛盾。自由文本 `critical_errors` 供复核者参考。工具不会从中猜测新的评分规则。

## 证据和回答

- 每组 `any_of` 中任一来源满足即可。各组都要满足。每个来源必须同时匹配版本唯一的 `document_id`、非空 `quote` 和标签提供的所有位置字段。原文匹配用 Unicode NFKC 规范化并去除空白。检索只检查该候选的正文，排除检索辅助文本和预存父块文本。
- 上下文按实际可见内容判定。父块可补回同一文档、同一父块的可见子块。引文需回到对应的子块。重复引用编号造成歧义时，两条都不能用。
- 每个事实须绑定上下文、允许引用的文档、文号、版本、定位、原文和行内引用。评分器检查注明的生效日是否在文档生效区间内。禁用来源不能支持事实。表格另核对行对象、列、单元格值和单位。
- 金额末尾的小数零可省略，`5个工作日` 与 `5工作日` 等价。数值边界、单位、常见否定词和限定条件分别核对。答案要点必须出现在用户可见文本和通过检查的主张中。遗漏必需的例外条款会失分。
- 应拒答或应澄清时需同时匹配行为和原因码。文本须给出相应原因或询问缺失字段。带有数值、引用、计算结果、额外政策断言或办理指令的回复会触发规则检查。

### 规则版本与兼容性

`score` 输出的 `scoring_method` 从 `deterministic_rules_v1` 更新为 `deterministic_rules_v2`。输入题目、接口、指标字段和分母定义保持不变。下表列出会改变判定的规则。

| 场景 | v1 | v2 |
| --- | --- | --- |
| 计算结果 | 任一有依据的主张出现答案要点即可命中 | 仅核验通过的计算主张能提供金额或办结日期 |
| 对比限定语 | 只处理生效日前缀 | 还可按地区、事项、适用对象的顺序核对多值比较前缀。明确标出的对象与文档对象冲突时判错 |
| 跨页表头 | “表头为……”不能直接匹配物理引文 | 单独检查原始表头、对应列和续页数值主张的绑定 |

应答题的 `tags` 或 `task_type` 含 `calculation` 时，答案要点为带“元”的结果或 ISO 日期。只有 `subsidy` 或 `working_day` 主题时仍可查规则。澄清题保留原有判定。例如，补贴封顶 120 元且本次实发也为 120 元时，单独引用上限可获得引用分，计算要点仍记错。

评分器用原问题、通过来源检查的规则主张和 `rag_app.core.calculations.compute` 复算一次。题目标签和标准答案不会传给计算器。规则主张编号必须唯一。计算主张、日志和规则必须对应同一来源，日志中的操作、输入、步骤、结果和单位必须与复算一致。金额按分舍入后可省略末尾零。工作日复算沿用日志逐日给出的工作标记，核对受理日、逐日计数和最终日期。此检查复用业务算法，不能独立证明节假日数据正确。`answer.verified` 不决定得分。

比较维度须包含原问题中明确出现的至少两个不同实体，且未被单值过滤器限定。评分器按当前引用文档的元数据核对完整前缀，再检查原有正文或表格条件。未在原问题中出现的别名展开可能无法通过此项。

跨页引用的 `表头单位` 主张须逐字绑定该表起始页的物理表头。续页必须有同文档、同父块、同表、同生效日且通过核验的数值主张。表头列位置、列名、单位和续页单元格都须吻合。多级表头核对实际打印的子列。表头和数据行可共用行内引用号，每条主张分别计入引用支持率分母。

比较历史结果时保留原始记录。用同一版评分器对两侧完整的 `Result`、对应阶段索引及原始标签重新判分。缺少原始证据或运算日志时，旧汇总无法转换为 v2。请分开汇总不同版本。`paired` 拒绝配对评分版本不同的同一道题。

## 汇总口径

`summarize(rows)` 拒绝重复题号。每项比率包含分子 `numerator`、分母 `denominator`、待判数量 `pending` 和小数值 `value`。分母为零时返回 `null`。只在适用样本上汇总，先累加分子与分母。

`retrieval` 分别报告 `dense`、`bm25`、`fused`、`reranked` 和 `final`。最后一项使用真实候选顺序。单路全程没有候选时无可观测排名，显示为空。已出结果的路径计入同批无命中的题。未解析的片段编号会使受影响的排名指标待判。没有必需证据组的题不进入检索分母。

| 字段 | 分子 | 分母 |
| --- | --- | --- |
| `recall@k` | 前 k 名已命中的必需证据组数 | 可判定的必需证据组数 |
| `case_recall@k` | 前 k 名覆盖全部证据组的题数 | 可判定且有组的题数 |
| `mrr@k` | 每题第一个命中排名的倒数之和，未命中取零 | 可判定且有组的题数 |
| `group_mrr@k` | 每组第一个命中排名的倒数之和，未命中取零 | 可判定的组数 |

召回率取 k 为 1、3、5、10。倒数排名取 5、10。`metrics` 里的 `colloquial_recall@5` 仅对口语题计算最终候选的组召回率。

| 字段 | 分子 | 分母 |
| --- | --- | --- |
| `all_correct` | 通过题数 | 已判题数，含运行失败 |
| `planned_success` | 通过题数 | 所有记录，含待判与运行失败 |
| `table_accuracy` | 全部通过的表格题数 | 表格题数 |
| `behavior_accuracy` | 行为与原因码均正确的题数 | 已判题数 |
| `answer_accuracy` | 行为和全部答案要点通过的题数 | 应答题数 |
| `fact_recall` | 有依据且在回复中出现的要点数 | 必需要点数 |
| `context_recall` | 实际上下文中的必需组数 | 必需组数 |
| `evidence_completeness` | 上下文覆盖全部必需组的题数 | 有组的题数 |
| `object_mismatch_rate` | 所引来源或明确标出的对象与目标冲突的题数 | 指定适用对象或标为对象错配的题数 |
| `citation_support` | 通过来源和内容检查的主张绑定数 | 主张绑定数加上没有主张的引用编号数 |
| `citation_completeness` | 被有效原文引用覆盖的必需组数 | 必需组数 |
| `correct_refusal_rate` | 正确拒答的题数 | 应拒题数 |
| `false_refusal_rate` | 服务正常但拒绝回答的应答题数 | 应答题数 |
| `clarification_accuracy` | 正确澄清的题数 | 应澄清题数 |

`paired(before, after)` 按题号并集配对。同一题的内容摘要或评分方法变更时拒绝比较。错误转正确计为 `gain`，反向计为 `regression`，正确性相同计为 `unchanged`。缺侧或未判计为 `pending`。每类保留题号。P50、P95、首字时间、词元与成本由实验运行程序另记。

## 双人盲标与裁决

命令在仓库根目录执行。`cases.json` 是题库 JSON 数组。每次新建目录，原始题库、已有标注和报告都不会被覆盖。

```bash
PYTHONPATH=backend python -m evaluation.annotations prepare --cases cases.json --directory runs/ballots
```

`first.json` 与 `second.json` 各含独立的随机编号、打乱顺序的原始问题和空表。每位标注者只接收自己的一份以及同一份授权语料。`manifest.json` 含原始题号与摘要，由协调者保管。表头填写不同的 `reviewer_id` 与 `source`。后者只能取 `human_declared` 或 `ai_assisted`。工具不会核验真实身份，报告始终保留 `identity_verified=false`。

每题保留原 `item_id`、`question`，填写 `notes` 与 `label`。未完成的题保留 `label: null`。下例是单个标签的完整结构。

```json
{
  "expected_behavior": "answered",
  "reason_code": "OK",
  "gold_answer_points": ["5个工作日"],
  "required_evidence_groups": [
    {"any_of": [{"document_id": "rain-v2", "quote": "首次申请", "page_number": 2, "row": 4}]}
  ],
  "allowed_sources": ["rain-v2"],
  "forbidden_sources": ["rain-v1"],
  "critical_errors": ["使用过期版本"]
}
```

应拒题填 `refused`，应澄清题填 `clarify`。两者填写相应原因码，答案要点和证据组均为空数组。

```bash
PYTHONPATH=backend python -m evaluation.annotations reconcile --directory runs/ballots \
  --out runs/initial.json --ballot runs/disputes.json
```

程序忽略列表顺序，保留原票。双方一致为 `agreement`，意见不同为 `disagreement`，缺少意见为 `pending`。第三位裁决者只接收 `disputes.json` 和授权语料。裁决表含两种匿名意见。裁决者填写自己的标识、来源、最终标签以及 `notes` 中的理由。

```bash
PYTHONPATH=backend python -m evaluation.annotations reconcile --directory runs/ballots \
  --adjudication runs/disputes.json --out runs/final.json
PYTHONPATH=backend python -m pytest -q evaluation/tests/test_civic_scoring.py
```

裁决完成的记录为 `adjudicated`。标注或裁决来源均为填写者自报。流程测试仅使用构造数据，不能用于证明真实人工复核。
