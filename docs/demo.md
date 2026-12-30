# 在本机启动 CivicKB 合成演示

请在仓库根目录操作，使用 Python 3.12 和 uv。演示使用虚构的岚川市资料和日历，基准日固定为 2026-10-01。服务只监听本机，使用本地检索与抽取式回答。它不读取设备项目的 `.env`，不启动 Milvus，也不调用云模型。

## 运行匿名演示

首次运行时安装锁定的依赖。请在没有设置 `CIVIC_*` 连接参数或令牌的终端执行。

```sh
uv sync --project backend --frozen
export PYTHONPATH=backend
backend/.venv/bin/python -m rag_app.core.server --help
backend/.venv/bin/python -m rag_app.core.server serve \
  --root runtime/demo --host 127.0.0.1 --port 28420
```

首次启动会在 `runtime/demo/corpus` 生成 420 份文档，在 `runtime/demo/parsed` 保存解析缓存。请使用单独的目录，不要把它作为静态网站目录。没有配置 PostgreSQL 时，上传只在本次进程中有效，GraphQL 返回 503。按 Ctrl+C 停止服务。

在第二个终端检查公开文档数量和一条带引用的回答。

```sh
curl --fail --silent --show-error http://127.0.0.1:28420/v1/health
curl --fail --silent --show-error http://127.0.0.1:28420/v1/ask \
  -H 'Content-Type: application/json' \
  --data '{"question":"云溪区社会组织首次申请社区书屋资助需要哪些材料？"}'
```

初始目录中有 400 份公开文档，健康检查只统计公开份数。问答结果应包含 `"status":"answered"`、`"verified":true` 和非空的 `citations`。

## 启用数据库与缓存

仅在需要持久化或 GraphQL 时配置 PostgreSQL。使用 Redis 可启用带权限隔离的查询和回答缓存。连接参数只接受回环地址。启用 PostgreSQL 后，连接失败会中止启动。运行时 Redis 不可用时，问答继续执行权限检查与检索。

使用仓库的 Compose 文件时，先通过本机的密码管理工具注入 `CIVIC_DB_PASSWORD`。以下示例假设密码只含 URL 安全字符。同一数据卷重启时沿用原密码。需要并行运行时，请更换项目名，以及 `CIVIC_PG_PORT` 和 `CIVIC_CACHE_PORT`。

```sh
export PYTHONPATH=backend
docker compose -p civic-demo -f infra/civic.yaml up -d --wait postgres redis
export CIVIC_PG_DSN="postgresql://civic:${CIVIC_DB_PASSWORD}@127.0.0.1:${CIVIC_PG_PORT:-25439}/civic"
export CIVIC_PG_SCHEMA=civic_demo
export CIVIC_REDIS_URL="redis://127.0.0.1:${CIVIC_CACHE_PORT:-26389}/0"
backend/.venv/bin/python -m rag_app.core.server migrate
backend/.venv/bin/python -m rag_app.core.server seed --root runtime/demo
```

用同一终端执行上面的 `serve` 命令。`serve` 也会自动执行迁移和空库初始化。首次导入只写空目录，后续启动直接加载数据库的版本和权限。已有上传、旧版截止日期和审核状态都会保留。参见[数据库验证步骤](postgres.md)。

## 启用演示身份和本地 OCR

在服务端进程中按需设置下列环境变量。通过本机密码管理工具生成两个不同的随机令牌。未设置的身份保持禁用。

| 环境变量 | 权限范围 |
| --- | --- |
| `CIVIC_STAFF_TOKEN` | 杉浦县便民中心工作人员，可查该范围内授权的受限资料 |
| `CIVIC_PUBLISH_TOKEN` | 云溪区、石桥区、杉浦县和市级便民中心的发布者，可上传和复核，也能处理无地区的设备样例 |

重启 API 后，将令牌填入本地演示页，或将 `Authorization: Bearer <token>` 放在请求头中。通过 `GET /v1/me` 检查登录状态和发布权限。不要把令牌放入 URL、前端构建配置或公开截图。

如需识别扫描件，在 macOS 上完成[本地 OCR 自测](ocr.md)，再给 `serve` 追加 `--local-ocr`。未启用时，需识别的材料进入复核流程。

## 发布已完成的离线评测

先按[实验步骤](experiments.md)生成完整的 `runs/dev`。若要展示锁定后的测试结果，改用完整的 `runs/test`。只有测试集要求清单包含冻结配置摘要。烟测不能发布。

```sh
PYTHONPATH=backend backend/.venv/bin/python -m rag_app.core.server \
  publish-evaluation --root runtime/demo --input runs/dev
```

命令只读取 `manifest.json`、`summary.json` 和 `publication.json`。它校验文件摘要和 S0 至 S4 的逐条状态计数。每阶段必须有完整的 80 条开发记录或 160 条测试记录。文件摘要仅检查一致性，请使用自己已复核的实验目录。

配置 PostgreSQL 后，命令按阶段保存运行参数、匿名序号、状态、排名指标和耗时。相同结果可重复导入。同一运行编号下的不同结果会被拒绝。验证和写入成功后，命令原子替换 `runtime/demo/approved-evaluation.json`，保留原实验文件。未配置 PostgreSQL 时仅保存公开汇总。

以相同的 `--root` 重启 API，再访问 `GET /v1/evaluation`。该接口只返回阶段汇总。未发布时返回 `{"mode":"unavailable","stages":[]}`。

## 复查启动流程

在仓库根目录运行离线测试。第二条命令要求上述本地 PostgreSQL 和 Redis，测试会使用单独的随机 schema 并保留其数据。

```sh
PYTHONPATH=backend backend/.venv/bin/python -m pytest -q backend/tests/test_server.py
PYTHONPATH=backend backend/.venv/bin/python -m pytest -q backend/integration/test_server.py
```
