# CivicKB 的 GitHub Actions 检查

[工作流](../.github/workflows/civic.yml)在拉取请求和手动触发时运行。四个任务使用独立的 Ubuntu 24.04 运行器。依赖安装和容器镜像拉取需要网络。问答和评测只使用公开合成数据与本地算法，不需要模型、向量、OCR 或重排服务的密钥。

## 各任务检查的内容

| 任务 | 检查 |
| --- | --- |
| `backend` | 对后端、测试、评测和工具执行 Ruff。分别运行 `backend/tests` 与 `evaluation/tests`，包括检索、引用、拒答、权限隔离与判分回归。 |
| `integration` | 按 [Compose 配置](../infra/civic.yaml) 启用 `vectors`，等待 PostgreSQL 17、Redis 7 和 Milvus 3.0.1 就绪。运行整个 `backend/integration`，覆盖迁移、GraphQL、持久化、缓存以及 FLAT 和 HNSW 新集合。 |
| `equipment-web` | 运行原设备前端的 lint 和单元测试。`npm run build` 先用 `tsc -b` 检查类型，再用 Vite 构建。 |
| `civic-demo` | 运行 CivicKB 前端的 lint、类型检查、单元测试和 Next.js 生产构建。执行完整开发集评测，迁移数据库，导入合成文档，发布汇总。运行 HTTP、GraphQL 和 [Chrome 桌面及移动模拟测试](browser.md)。 |

后端使用 Python 3.12 和 uv 0.9.27，按 `backend/uv.lock` 执行 `uv sync --frozen`。前端使用 Node.js 24，各目录分别按锁文件执行 `npm ci`。工作流固定了 [checkout](https://github.com/actions/checkout/releases/tag/v7.0.1)、[setup-uv](https://github.com/astral-sh/setup-uv/releases/tag/v10.4.2) 和 [setup-node](https://github.com/actions/setup-node/releases/tag/v7.2.0) 的提交。浏览器测试使用[运行器自带的 Chrome](https://github.com/actions/runner-images/blob/main/images/ubuntu/Ubuntu2404-Readme.md)。

## 冒烟检查的前提

[`tools/smoke.py`](../tools/smoke.py) 只访问本机回环地址，使用匿名身份。它要求[演示服务](demo.md)启用 PostgreSQL 和 Redis，按 `2026-10-01` 的基准日加载合成文档，并从同一个 `--root` 读取已发布的[完整开发集结果](experiments.md)。`--limit 5` 只验证评测流程，无法发布。CI 不执行保留测试集评测。

在已启动 API 的仓库根目录运行以下命令。

```sh
backend/.venv/bin/python tools/smoke.py --port 28420
```

脚本检查云溪区社区书屋资助的现行申请材料、重复请求命中 Redis、仅指定旧版时拒答，以及匿名用户看不到受限资料。GraphQL 返回的文档版本、片段和引文必须与 REST 的已核验引用一致。评测接口须返回 S0 至 S4，每阶段保留全部 80 题。生产版 Next.js 使用端口 28421，通过同源路径 `/v1` 访问 API。

## 权限与结果边界

工作流只申请 `contents: read`，不保留检出凭据，不共享依赖缓存。数据库密码和两个演示身份的令牌在对应任务内随机生成并掩码。令牌只传给 API 和浏览器测试，不传给前端构建。运行器结束后不保留数据库、评测明细、浏览器截图或登录状态。

Ubuntu 不运行依赖 Apple Vision 的本机 OCR 用例，pytest 会显示跳过原因。[macOS OCR](ocr.md) 和 [Lighthouse 测量](browser.md) 单独验收。CI 通过只表示该次运行的自动检查通过，不能证明所有开发题均答对、付费模型效果或生产部署状态。
