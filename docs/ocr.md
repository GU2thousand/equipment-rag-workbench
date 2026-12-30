# 在 macOS 上启用本地 OCR

图片和扫描页默认进入人工复核。要在本机识别简体中文、英文和数字，请显式启用 Apple Vision。适配器不调用云服务或收费 API，不下载模型。安装 Python 桥接包时需要访问软件包源，识别时使用本机计算资源。

## 安装可选依赖并运行自测

从仓库根目录开始，先按项目说明准备好 `backend/.venv`。下面的命令把可选依赖装到单独的临时目录，在当前终端生效。

```sh
OCR_TARGET="$(mktemp -d)"
uv pip install --only-binary :all: --python backend/.venv/bin/python \
  --target "$OCR_TARGET" pyobjc-framework-Vision==13.1
export PYTHONPATH="backend:$OCR_TARGET"
backend/.venv/bin/python tools/verify_ocr.py
CIVIC_TEST_APPLE_VISION=1 backend/.venv/bin/python -m pytest -q backend/tests/test_local_ocr.py
```

自测使用系统字体 `STHeiti Medium.ttc` 生成图片和三页 PDF。它不读取用户文档，不使用解析缓存，也不重试。请检查输出的 `expected`、`actual`、`missed` 和 `extra`。每个预期行只能匹配同页的一个识别行，比较时只去掉行首和行尾的空白。

macOS 15.6、Apple Silicon、Python 3.12.12、Vision 请求修订版 3 上，五次独立进程运行均得到 **8/10 行完全匹配**。原生 PDF 对照页另计。样本均为合成内容，结果不能推断政务材料的总体准确率。

| 样本 | 完全匹配 | 最低置信度 | 处理结果 |
| --- | ---: | ---: | --- |
| PNG | 2/2 | 1.0 | 正常 |
| JPEG | 2/2 | 1.0 | 正常 |
| PDF 第 1 页，原生文字 | 1/1 | 无 | 走原生解析 |
| PDF 第 2 页，整页扫描 | 2/2 | 1.0 | 定位到第 2 页 |
| PDF 第 3 页，图像加短文本 | 2/2 | 0.5 | 触发整份 PDF 复核 |
| 低清 JPEG | 0/2 | 约 0.3 | 进入复核 |

低清图片先缩到 96 × 23 像素，再放大压缩。“维修补贴标准”和“核定金额8264元”均未正确识别，金额行被误读为“北金銀西264%”。置信度反映引擎对候选文本的判断。即使文字正确，低分仍触发复核。

## 启用和关闭

在已初始化的演示目录上启动服务。使用上一步的终端，以便 Python 找到可选依赖。

```sh
backend/.venv/bin/python -m rag_app.core.server serve \
  --root runtime/demo --host 127.0.0.1 --port 28420 --local-ocr
```

如需关闭识别，重启时去掉 `--local-ocr`。程序调用时，仅在需要 OCR 时传入适配器。

```python
from rag_app.core.local_ocr import AppleVisionOCR
from rag_app.core.parsing import parse_document, review_queue

parsed = parse_document(document, original_bytes, provider=AppleVisionOCR())
if parsed.needs_review:
    pending = review_queue([parsed])
```

## 处理异常和限制

- 系统缺少可选依赖或简体中文支持时，构造器抛出 `RuntimeError`。部分沙盒能列出支持语言，实际识别仍会失败。请在允许使用本机 Vision 的 macOS 环境运行自测。
- 解析器按页决定是否调用 OCR。缺少引擎时记录 `ocr_unavailable`，识别失败且重试耗尽时记录 `ocr_failed`。默认最多重试一次。
- PDF 仅渲染指定页，按每点 3 像素渲染，长边上限为 4096 像素。带较长原生文字的混合页可能只做原生解析，图中内容可能遗漏。
- 每页或每张图返回一个文字块，换行分隔各行。页级置信度取各行首选结果的最低值。低于 0.8 时记录 `low_confidence`。任何待复核文档都应先核对原件，再决定能否入库。
- 适配器不重建扫描表格的单元格、图表数据或多栏阅读顺序。启用解析缓存时，缓存内容可能包含识别出的原文。请只使用受控的本地目录。
