# 复现 CivicKB 浏览器验收

使用 Node.js 24、已安装的 Chrome 和带后端依赖的 Python 3.12。以下命令在仓库根目录执行。选择独立的本地合成演示环境。浏览器测试会写入两份受限测试文档，重跑时复用同一版本。

## 准备演示环境

按[离线实验说明](experiments.md)生成一份完整的开发集结果。已有完整结果时可直接复用。下例使用 `runs/dev`。测试会核对 S0 至 S4 各阶段的展示值，缺少完整汇总时会失败。

1. 在第一个终端发布汇总，生成临时令牌并启动 API。保留这个终端，稍后在同一个 shell 执行测试。

```bash
export PYTHONPATH=backend
python -m rag_app.core.server publish-evaluation --input runs/dev --root runtime/browser
export CIVIC_PUBLISH_TOKEN="$(node -p 'crypto.randomUUID()')"
export CIVIC_STAFF_TOKEN="$(node -p 'crypto.randomUUID()')"
python -m rag_app.core.server serve --root runtime/browser --port 28420 &
api_pid=$!
```

2. 在另一个终端构建并启动生产版前端。令牌只供 API 和浏览器测试使用。

```bash
export CIVIC_API_URL=http://127.0.0.1:28420
npm --prefix civic-web ci
npm --prefix civic-web run build
npm --prefix civic-web run start -- --hostname 127.0.0.1 --port 28421
```

3. 回到第一个终端，确认前端能转发 API 请求。检查返回的 `status` 为 `ok`，日期为 `2026-10-01`。

```bash
export CIVIC_WEB_URL=http://127.0.0.1:28421
curl --fail "$CIVIC_WEB_URL/v1/health"
```

## 运行 Chrome 测试

Chrome 安装在非默认位置时，将 `CHROME_PATH` 设为其可执行文件的绝对路径。测试只接受本机 HTTP 地址。每次运行都在 `CIVIC_EVIDENCE_DIR` 下新建目录。

```bash
export CIVIC_EVIDENCE_DIR="$PWD/runs/browser"
npm --prefix civic-web/e2e ci --ignore-scripts
npm --prefix civic-web/e2e test
```

只运行浏览器回归时，可以给 `ci` 加 `--omit=dev` 跳过 Lighthouse 依赖。测试使用 1440 × 900 桌面视口和 360 × 800 移动触控模拟。移动端结果只代表 Chrome 模拟环境。

查看 `browser-*/` 内的公开合成截图及每个用例的 JSON。检查 `issues` 为空。错误路径包括无效令牌返回 401，以及主动中断一次问答请求后重试。加载检查会暂缓发出请求。问答正文、引用和评测数据均由演示 API 提供。测试禁用自动截图、录屏和跟踪。只保留匿名页面截图。

重复提交同一个跨年问题，分别打开两版原文，核对日期和高亮。Redis 命中时，服务只返回重新核验过的引文。检索调试区仍可按日期打开这些引文，且没有本次请求未计算的融合分。无缓存模式会实际检索两次，调试区显示本次候选和分数。使用持久化模式时请按 [README](../README.md) 连接 Redis，再连续运行两次浏览器套件，检查已存在的上传不会改变这条路径。

## 测量公开首页的首次内容绘制

停止其他负载后运行以下命令。使用完整的测试依赖。

```bash
npm --prefix civic-web/e2e run lighthouse
```

脚本先比对 `/baseline` 和 `/` 的可见内容与缓存策略。前者按请求渲染，后者每 300 秒可重新生成。两页都应只包含公开内容。脚本预热服务，再交替测量五轮。Lighthouse 每次启动独立的 Chrome 临时配置，使用桌面预设和 `--throttling-method=provided`。数据反映本机首屏加载，不能据此推算公网延迟、问答耗时或移动真机性能。

打开 `lighthouse-*/summary.json`。在比较中位数前确认 `failures` 为空，`samples` 有十条记录。每条记录对应一个 `.json.gz` 原始报告。查看 `fcpMs`、`lcpMs`、`ttfbMs` 的中位数和最小、最大值。`isrMinusSsrMs` 为 ISR 的 FCP 中位数减去 SSR 的中位数。差值绝对值未超过组内最大极差时，记录为未测得明确差异。差距较大时，结合首字节等待时间和浏览器主线程耗时核实原因。

完成后，在第一个终端执行 `kill "$api_pid"` 并清除两个临时令牌。在第二个终端按 Ctrl+C 停止前端。
