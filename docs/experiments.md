# 复现 CivicKB 离线消融实验

在仓库根目录运行以下命令。使用已安装后端依赖的 Python 3.12 环境。每次选择一个尚不存在的输出目录。

## 先验证开发集流程

```bash
export PYTHONPATH=backend
python -m pytest -q evaluation/tests/test_civic_eval.py
python -m evaluation.civic_eval dev --limit 5 --out runs/smoke
```

检查 `runs/smoke/manifest.json` 的 `smoke` 为 true。5 道开发题各执行 29 次，分别对应 29 组不同配置。小样本只能验证命令、跟踪和计数，不能生成测试锁。

## 运行开发集并选定阈值

```bash
python -m evaluation.civic_eval dev --out runs/dev
```

打开 `runs/dev/summary.json`。核对每组的 `attempts` 和 `total` 都为 80。检查 `error`、`pending`、`degraded` 和 `restricted_results`。后者只检查匿名请求返回的候选、上下文、父块成员和主张中是否含有限制访问的文档，完整权限验收还需要独立测试。

| 组 | 本阶段的改动 |
| --- | --- |
| S0 | 使用原始物理块的固定窗口。单路本地向量召回，固定最多 5 条，基础抽取。 |
| S1 | 使用带标题和元数据的父子分块。按表格继承表头、单位、页码及脚注，并回取父块成员。 |
| S2 | 启用问题理解、原问与改写融合及来源优先。缺少范围信息时，查询计划可以要求澄清。 |
| S3 | 并行运行向量与 BM25，使用 RRF 融合和本地词项 F1 重排。按分数落差和证据覆盖动态选择，最多 6 条。 |
| S4 | 加入逐主张核验、数值与单位检查、受控计算、版本再核验和具体政策拒答原因。 |

每组用同一份合成文档和原生解析结果。S0 只取原始文本与物理定位。S0 和 S1 的差异度量结构化信息是否进入检索和回答，无法独立估计解析器自身的准确率。全程保留权限、领域、版本有效期与输入检查。未启用核验的组仅供离线分析。不要把它们用作对外回答配置。

| 单变量对照 | 对应配置 |
| --- | --- |
| 分块 A、B、C、D | S0、S1_row、S1_parent、S1 |
| 模板摘要与模板问句 | S1_summary、S1_questions，对照 S1 |
| 改写 | S2_no_rewrite 对照 S2 |
| 检索模式 | S3 和 S4 各自比较后缀 _dense、_bm25 与无后缀的混合检索 |
| 重排与阈值 | S3 和 S4 各自比较 _no_rerank、无后缀的阈值 0、_t10、_t25、_t40、_t60 |
| 上下文选择 | S4_fixed5、S4_fixed6、S4_fixed7、S4_dynamic6、S4_priority6、S4 |

开发集 S3 和 S4 的无后缀组使用阈值 0。其余四个阈值分别为 0.10、0.25、0.40、0.60。模式和上下文对照固定阈值 0。固定条数是上限，仍受父块去重和 6,000 字符预算约束。来源优先和覆盖策略还会调整候选顺序。查看 `prediction.trace.selection` 和 `prediction.trace.excluded` 确认裁剪原因。

在开发集比较全部 80 题的通过数。核对对象错配、安全问题和错误拒答是否增加，再比较无支持引用数、上下文召回率及输入字符数。只差一道题不足以切换默认配置。持平时保留简单策略。产品默认值与五阶段实验配置分别记录。

## 锁定设置后执行一次测试

以下命令用 0.10 举例。将参数换成开发集确定的值。锁定前记录取舍和回退样本。锁定后保持代码与依赖不变。

```bash
python -m evaluation.civic_eval freeze --dev runs/dev --threshold 0.10
python -m evaluation.civic_eval test --lock runs/dev/freeze.json --confirm-test --out runs/test
```

锁定命令检查开发集题数、冻结哈希、各组配置和记录文件摘要。测试命令复核同一份锁和原文，显式加载测试分区并检查 160 道题和 36 道应拒题。S3 和 S4 使用同一锁定阈值。每组对每题调用一次。命令不接受测试子集或阈值覆盖。

首次测试调用前，程序独占创建 `runs/dev/test-started.json`。同一开发目录不能二次启动测试。该文件只能防止本地重复操作。它无法约束复制目录、修改证据或另一台机器上的运行。如果测试中断，保留已生成的记录和启动标记，并将本次结果标为未完成。只在测试分区未参与参数选择时报告独立测试成绩。

## 复核记录

1. 核对 `plan.json` 和 `manifest.json` 中的时间、执行顺序、计划次数与实际次数。记录使用 UTC。程序按题号排序，每组独立建索引。文档生成、解析与建索引单独计时。
2. 在 `manifest.json` 检查 `protocol` 里的代码、配置、依赖和语料摘要。文件摘要基于原始字节。结构化摘要使用键排序、紧凑分隔符、UTF-8 编码的 JSON 和 SHA-256。时间和运行编号会随执行改变。
3. 在 `summary.json` 查看 `stages` 和 `paired`。例如 `S2->S3` 同时列出进步、退步、未变和待判的题号。按题号回查对应的 `S2.jsonl.gz`、`S3.jsonl.gz`。各组 `rows_sha256` 对应压缩文件。指标分母见[判分说明](scoring.md)。
4. 在逐题文件核对 `question`、`prediction.plan`、`prediction.trace`、`prediction.context`、`prediction.answer` 和 `failures`。正文按文档、片段和位置回查 `corpus/`，上下文另存摘要及成员标识。评测器只向匿名 `Workbench.ask` 传递原始问题。调用完成后才使用标签判分。超时、异常、拒答与澄清均保留。
5. 导入数据库时仅使用 `publication.json` 的五组脱敏逐题行。它只含组内顺序号、判分状态、单题 Recall@5、单题倒数排名及耗时。没有适用证据组时排名指标为空。全组召回率以 `summary.json` 的证据组分母计算。不要公开 `cases.json`、原始运行记录或整份结果目录。

离线配置使用合成日历、基准日 2026-10-01、本地 1,024 维特征哈希、精确余弦检索和 `extractive-v1`。未调用付费服务。费用字段只计提供商调用，不含本机算力。问题、上下文和回答的字符数分别见 `usage.question_chars`、`usage.input_chars` 和 `usage.output_chars`。词元计数和流式首字时间均为空。P50 与 P95 使用所有调用的完整返回耗时，按最近秩法计算，包含失败。一次顺序运行无法证明性能提升，也不能代表线上模型、生产流量或真实政策的效果。
