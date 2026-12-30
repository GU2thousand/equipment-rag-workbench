# 在本地对比 Milvus 的 FLAT 和 HNSW

## 运行条件

从仓库根目录运行下方命令。使用已安装项目依赖的 Python 3.12 虚拟环境。示例假设独立的 Milvus 测试服务已监听 `127.0.0.1:29539`。如端口不同，只替换端口号。

每次运行对比都会创建两个全新集合，每个集合写入 2,304 条合成向量。脚本关闭连接前释放集合占用的内存。集合和索引保留在磁盘上。请预留空间。重复运行时请指定新的 JSON 文件名。

```bash
PYTHONPATH=backend backend/.venv/bin/python tools/compare_indexes.py \
    --uri http://127.0.0.1:29539 --allow-create --output milvus-comparison.json
```

运行后先确认 `passed` 和 `released` 为真，`errors` 为空。成功表示所有查询均完成且符合输出校验。检查 `target_met` 可确认调参查询是否达到召回目标。若运行中断，保留已有文件和集合，换新文件名重新运行。

## 核对索引和查询记录

1. 在 `indexes` 中核对两个不同的集合名、服务器版本、实际字段和索引。检查 `chunk_id` 为主键，`vector` 为 1,024 维浮点向量。两个索引都采用 `COSINE`。对照 `verified_rows`、`index.indexed_rows`、`index.pending_index_rows` 和 `segments` 检查索引是否完成。
2. 在 `indexes.HNSW.index` 中读取服务端返回的 `M` 和 `efConstruction`。在 `calls[].ef` 中读取每次检索发送的参数。Milvus 将 [HNSW 的 ef](https://milvus.io/docs/hnsw.md) 用于查询。索引元数据不回显这个值。
3. 在 `pilot` 中核对 12 条调参查询。脚本依次尝试 16、32、64、128、256、512，选取相对 FLAT 的 Recall@10 首次达到 95% 的值。若均未达到，保留 512 并标记目标未达。调参查询不进入计时轮次。
4. 对照 `calls` 和 `per_round` 检查每条查询的名次、编号、余弦分数、Top 1 一致次数和前十名交集。NumPy 在同一授权范围内独立计算 FLAT 排名，并核对两路返回分数。每个查询仅允许 2,016 个编号。
5. 在 `latency_ms` 中读取六轮各自 p50 和 p95 的中位数、最小值与最大值。每轮用相同的 36 条查询，每条查询轮换两路先后顺序。共计 432 次单请求调用。计时覆盖客户端过滤参数构造、往返、服务端检索和结果校验。单独的 `profile` 阶段不参与统计。

这里只测预热后的本地向量检索。随机单位向量只能衡量近邻结果的一致性。不能据此估算语义召回、完整问答首字延迟、并发吞吐量或生产规模下的性能。

## 在检索流程中使用

先从应用的权限与版本规则得到可用片段范围。将每个快照独占的 `MilvusStore` 传给 `SearchIndex` 的 `vector_store`。在检索对象整个生命周期内保持连接。结束后调用 `close()`。

```python
from contextlib import closing

from rag_app.core.milvus import MilvusStore, fresh_collection
from rag_app.core.retrieval import SearchIndex

with closing(MilvusStore(
    "http://127.0.0.1:29539", fresh_collection(), index_type="HNSW",
    m=16, ef_construction=128, ef=64, allow_create=True,
)) as store:
    index = SearchIndex(chunks, vector_store=store)
    result = index.search(plan, allowed, options)
```

省略 `index_type` 时使用 FLAT。创建集合必须显式启用 `allow_create=True`。遇到已有集合、归属标识不同、索引参数不符或写入不完整时，构建会失败。存储层只写入片段编号和向量。检索使用 [Milvus 标量过滤](https://milvus.io/docs/filtered-search.md) 约束授权编号。空范围不发起请求。收到越权编号时拒绝整路结果。

## 运行保护测试

离线单测不连接 Milvus。下方第二条命令显式启用集成测试，会另外创建两个各含三条记录的集合。它检查高分的未授权片段是否在取第一名之前被排除，并验证重复集合名会被拒绝。

```bash
PYTHONPATH=backend backend/.venv/bin/python -m pytest -q backend/tests/test_milvus.py
CIVICKB_MILVUS_WRITE=1 CIVICKB_MILVUS_TEST_URI=http://127.0.0.1:29539 \
    PYTHONPATH=backend backend/.venv/bin/python -m pytest -q -s backend/integration/test_milvus.py
```
