# Equipment RAG Workbench

A local retrieval-augmented generation workbench for equipment documents. It includes React, FastAPI, Milvus, a retrieval debugger, and a local evaluation runner. The upper-right language menu switches between 中文 and English. The answer prompt requests Simplified Chinese in both UI languages.

## Run locally

Install Docker with Compose, uv with Python 3.12, and Node.js 24. From the repository root, create a local `.env` with `DASHSCOPE_API_KEY` and the compatible-mode `BAILIAN_BASE_URL` from Alibaba Cloud Model Studio. For cloud document parsing, also configure `ALIBABA_CLOUD_ACCESS_KEY_ID`, `ALIBABA_CLOUD_ACCESS_KEY_SECRET`, and `DOCMIND_ENDPOINT` as needed.

1. Start Milvus with `docker compose -f infra/compose.yaml up -d --wait`.
2. From the repository root, run `cd backend`, then `uv run uvicorn rag_app.main:app --host 127.0.0.1 --port 8000`.
3. In a second terminal from the repository root, run `cd frontend`, `npm ci`, and `npm run dev`.
4. Open [the local workspace](http://127.0.0.1:5173/chat). Upload `examples/demo-equipment.csv`, parse it, and index it. Try asking “DEMO-01 的额定功率是多少？”.

The example is synthetic. Use your own documents to populate the knowledge base.

## Retrieval and evaluation

The default setup uses dense retrieval. To try hybrid retrieval, start the backend with `RETRIEVAL_MODE=hybrid` and `MILVUS_COLLECTION=rag_chunks_r1` in its process environment, then index your documents into that collection. The pipeline combines vector and BM25 ranks through reciprocal rank fusion.

The evaluation runner accepts your own JSONL cases and expects a local `reports/corpus-manifest.json` snapshot. Keep the same cases and snapshot when comparing runs. See `tools/run_evaluation.py --help`.

Backend checks run with `uv run python -m pytest -q` from `backend`. Frontend checks run with `npx vitest run` and `npm run build` from `frontend`.

[Project architecture](docs/architecture.md)
