# 验证 PostgreSQL 版本管理与 GraphQL 查询

## 运行集成测试

使用独立测试数据库。测试会创建随机命名的 schema，保留每次运行的数据。
将连接参数放在进程环境变量 `CIVIC_PG_DSN`，使用有权创建 schema 的测试账号。
安装后端依赖后，在仓库根目录运行以下命令。

```sh
PYTHONPATH=backend backend/.venv/bin/python -m pytest -q -s \
  backend/tests/test_graphql.py backend/integration/test_postgres.py
```

检查 `test_nested_sql_counts_and_query_plan` 的 JSON 输出。
它在同一个 GraphQL 查询上交替运行两种加载方式，每种五次。两边都核对 12 份文档、块编号和页码。
测试通过驱动返回的完成状态计数。只统计实际成功执行的 SELECT，排除建表、写入、事务控制与 EXPLAIN。

| 加载方式 | 元数据查询 | 关联块查询 | 每轮 SELECT 总数 |
| --- | ---: | ---: | ---: |
| 逐文档读取，测试用对照 | 1 | 12 | 13 |
| 批量读取，服务端默认 | 1 | 1 | 2 |

在本地 PostgreSQL 17.11 上，两边的五轮计数均与表中一致。
测试用 `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` 检查同一批量读取语句，实测返回 12 行。
本次计划为 `Bitmap Heap Scan`，其他数据规模或统计信息可能产生不同计划。
查询次数不能推导出端到端延迟。元数据读取仍覆盖所选领域，全部授权、版本和适用范围判断都先于分页。
只有选中的文档会加载关联块。

## 初始化和发布版本

1. 用服务端配置构建 `PostgresStore(dsn, schema="civic")`。只使用专用 schema。
2. 调用 `migrate()`。迁移在事务中按文件名执行。修改或缺失已应用的 SQL 会中止初始化。
3. 初次启动调用 `seed(items, if_empty=True)`。它在事务锁内确认目录仍为空，多个启动进程只会导入第一批资料。可先调用 `is_empty()` 以免重复解析。补录资料用 `seed(items)`，每一项是可信来源的 `(Parsed, bytes)`。重复导入不重置已发布版本的状态、替代关系和截止日期。
4. 调用 `load()` 创建服务端工作台。返回的快照包含受限文档，不得直接返回给客户端。
5. 普通上传调用 `save(parsed, data, actor, review=False)`，复核通过后调用 `save(parsed, data, actor, review=True)`。服务端在写锁内复查文档编号、版本身份和前序文档权限。新版本、旧版本截止日、索引状态和发布审计在同一事务中写入。
6. 提供原件时调用 `original(document_id, principal)`。无权限或文档不存在均返回 `None`。只有具备发布权限的用户能读取待审原件。

`save` 在提交变更时返回 `True`，识别到重复提交时返回 `False`。用返回值计算 `duplicate`，避免并发实例按各自的旧快照判断。
普通上传不能将待审文档转为有效版本。复核要求文档仍处于待审状态，且身份和内容保持一致。
省略 `review` 时沿用内部发布流程，允许已授权的发布者提交复核后的材料。HTTP 调用方应显式指定操作。
同一编号或版本对应不同内容会触发冲突。无权访问的文档不能作为重复上传结果返回。

`index_status(document_id)` 是后端诊断接口。它返回可建索引的 `READY`、历史版本的 `HISTORICAL`、待审的 `REVIEW` 或未登记的 `None`。
状态描述关系库中解析材料的可用性。向量库写入状态需单独核验。
查询和引文复核都按指定日期及身份重新判断合法版本。

用 `record_evaluation(run_id, config, results)` 保存评测。每条结果需有 `case_id`、`status` 和 `metrics`。
同一运行可以原样重试，修改参数或结果后必须使用新运行编号。
只传入可存档的配置和指标，勿传入凭据、问题正文或模型原始输出。
`audit(principal, request_id, action, details)` 保存身份和请求编号摘要及允许的诊断字段。
单次 `execute` 达到 250 毫秒时记录 `db_slow_query` 和耗时，日志省略 SQL 及参数。

## 在多个进程间同步快照

1. 运行 `migrate()` 应用 `002_revision.sql`。迁移保留原有文档。数据库会在版本、权限或解析索引写入时一起更新目录标记。回滚会同时撤销标记变更。审计和评测写入不会影响标记。
2. 用 `revision, parsed = store.load_snapshot()` 同时读取版本标记和文档。两次查询共享一个可重复读快照。分别调用 `revision()` 和 `load()` 时，其他进程可能在两次调用之间发布文档。
3. 用 `parsed` 构建索引。把 `revision` 视作不可解析的内部标记。将它与日期、身份权限、查询条件和模型配置一起纳入缓存键。
4. 在复用缓存、发布新索引或返回生成结果前，检查 `store.revision() == revision`。这条查询只读一行。若不一致，丢弃旧结果并重新加载快照。无法确认当前标记时，停止返回旧数据。

## 查询文档和引用

调用 `execute_query(store, principal, query, variables, search=search, today=today)`。
服务端用同一身份绑定函数 `search(query: Query) -> Result`。
文档查询支持 `document(id, domain, asOf)`、`documents` 和限于政务域的 `policies`。
日期使用 ISO 格式，例如 `2026-10-01`。默认领域为 `civic`，设备资料使用 `equipment`。

```graphql
query Guides($area: String!, $day: String!) {
  policies(region: $area, asOf: $day, first: 10, offset: 0) {
    documentId title documentNumber documentVersion region serviceItem
    applicableObject effectiveFrom effectiveTo sourceReference
    blocks { blockId pageNumber slideNumber row }
  }
}
```

```graphql
query Sources($question: String!) {
  search(question: $question) {
    status reasonCode
    hits { chunkId score document { id title } }
    citations { citationId quote document { id title sourceReference } }
  }
}
```

每次请求仅支持一条只读查询，最多 4 个根字段、1 次检索、5 层嵌套和 64 个字段。
查询限 8,192 个字符、512 个令牌。最多 16 个标量变量，名称和值合计不超过 8,192 个字符。
不支持片段和自省查询。每页默认 20 份文档，最多 50 份，偏移量上限为 10,000。
每份文档最多展示前 20 个块的位置。检索结果和已核验引文各最多返回 20 条。
