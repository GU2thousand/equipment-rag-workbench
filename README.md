# RAG Workbench · Equipment and CivicKB

Choose a local workspace. [CivicKB](#civickb-offline-demo) runs on synthetic Chinese service guides with no API key. The [equipment application](#equipment-rag-workbench) keeps its original React interface and provider configuration. Its hosted model calls can incur charges.

## CivicKB offline demo

Use Python 3.12, uv and Node.js 24. Run these commands from the repository root. Package installation requires network access. The demo uses 420 fictional files, a fixed date of 2026-10-01 and a synthetic working-day calendar. It uses local feature hashing, BM25 and extractive answers. Do not use the examples for policy decisions.

Start the API in one terminal with no `CIVIC_*` settings. The first start generates the sources and indexes eligible versions.

```sh
uv sync --frozen --project backend --python 3.12
export PYTHONPATH=backend
backend/.venv/bin/python -m rag_app.core.server serve --root runtime/demo --host 127.0.0.1 --port 28420
```

Build and run the web application in a second terminal. Set `CIVIC_API_URL` before building if you changed the API port.

```sh
export CIVIC_API_URL=http://127.0.0.1:28420
npm --prefix civic-web ci --ignore-scripts --no-fund --no-audit
npm --prefix civic-web run build
npm --prefix civic-web run start -- --hostname 127.0.0.1 --port 28421
```

Open [CivicKB](http://127.0.0.1:28421/). Ask “云溪区社会组织首次申请社区书屋资助需要哪些材料？” Open the citation to check the source version and the line containing “开馆排班表”. The [health check](http://127.0.0.1:28420/v1/health) should report 400 public documents on first startup. Anonymous users cannot upload files. GraphQL requires PostgreSQL. The evaluation tab stays empty until you publish a complete run.

### Verify the demo with persistence

Use an isolated Docker Compose project. Stop the in-memory API before starting the service below. Use a fresh directory and database. Keep the database password in a local secret store if you need to restart the same volume. Generate new credentials only for a new installation.

```sh
export PYTHONPATH=backend
export CIVIC_DB_PASSWORD="$(openssl rand -hex 32)"
export CIVIC_PG_PORT=25439 CIVIC_CACHE_PORT=26389
export CIVIC_PG_SCHEMA=civic_demo
export CIVIC_PG_DSN="postgresql://civic@127.0.0.1:${CIVIC_PG_PORT}/civic"
export PGPASSWORD="$CIVIC_DB_PASSWORD"
export CIVIC_REDIS_URL="redis://127.0.0.1:${CIVIC_CACHE_PORT}/0"
docker compose -p civic-demo -f infra/civic.yaml up -d --wait postgres redis
backend/.venv/bin/python -m rag_app.core.server migrate
backend/.venv/bin/python -m rag_app.core.server seed --root runtime/persistent
backend/.venv/bin/python -m evaluation.civic_eval dev --out runs/dev
backend/.venv/bin/python -m rag_app.core.server publish-evaluation --root runtime/persistent --input runs/dev
export CIVIC_STAFF_TOKEN="$(openssl rand -hex 32)"
export CIVIC_PUBLISH_TOKEN="$(openssl rand -hex 32)"
backend/.venv/bin/python -m rag_app.core.server serve --root runtime/persistent --host 127.0.0.1 --port 28420 &
api_pid=$!
```

Wait until the API health check succeeds. Keep the web server running. Use the same API terminal for these checks. Chrome is required for browser tests. Use a new results directory on each evaluation run.

```sh
backend/.venv/bin/python tools/smoke.py --port 28420
backend/.venv/bin/python -m pytest -q backend/tests evaluation/tests
backend/.venv/bin/python -m pytest -q backend/integration -rs
unset PGPASSWORD CIVIC_PG_DSN CIVIC_REDIS_URL
npm --prefix civic-web run lint
npm --prefix civic-web run typecheck
npm --prefix civic-web test
npm --prefix civic-web/e2e ci --ignore-scripts --no-fund --no-audit
export CIVIC_WEB_URL=http://127.0.0.1:28421
export CIVIC_EVIDENCE_DIR="$PWD/runs/browser"
npm --prefix civic-web/e2e test
```

The smoke check exercises Redis, a current answer, a stale source refusal, access controls, GraphQL and the five development summaries. The browser tests add two restricted synthetic documents. See [local OCR](docs/ocr.md) and [Milvus](docs/milvus.md) for optional integration checks. [CI](docs/ci.md) runs all database and vector checks on isolated services. Stop the API with `kill "$api_pid"`, stop the web server with Ctrl+C and use `docker compose -p civic-demo -f infra/civic.yaml stop` to preserve your data.

### Data and verification

See [measured results and limitations](docs/results.md) for the stage-by-stage study and [architecture](docs/architecture.md) for access and evidence boundaries. The frozen evaluation used a different reranking setting from the demo. Its results apply only to the recorded revision.

- [Startup, identities and publication](docs/demo.md) · [PostgreSQL and GraphQL](docs/postgres.md) · [Browser and Lighthouse](docs/browser.md)
- [Synthetic sources](docs/corpus.md) · [Frozen experiments](docs/experiments.md) · [Scoring and annotation](docs/scoring.md) · [Evidence mapping](docs/evidence.md)
- [Streaming and failure injection](docs/streaming.md) · [Original baseline](docs/audit/BASELINE.md) · [Requirements](docs/audit/REQUIREMENTS_MATRIX.md)

Keep source bytes, database files, tokens and raw outputs private. Only the aggregate evaluation summary is public. The generated test labels have no human adjudication. The default local generator emits verified text after checking the complete draft. It has no model token timing.


## Equipment RAG Workbench

A local retrieval-augmented generation workbench for equipment documents. It includes React, FastAPI, Milvus, a retrieval debugger, and a local evaluation runner. The upper-right language menu switches between 中文 and English. The answer prompt requests Simplified Chinese in both UI languages.

### Run locally

Install Docker with Compose, uv with Python 3.12, and Node.js 24. From the repository root, create a local `.env` with `DASHSCOPE_API_KEY` and the compatible-mode `BAILIAN_BASE_URL` from Alibaba Cloud Model Studio. For cloud document parsing, also configure `ALIBABA_CLOUD_ACCESS_KEY_ID`, `ALIBABA_CLOUD_ACCESS_KEY_SECRET`, and `DOCMIND_ENDPOINT` as needed.

1. Start Milvus with `docker compose -f infra/compose.yaml up -d --wait`.
2. From the repository root, run `cd backend`, then `uv run uvicorn rag_app.main:app --host 127.0.0.1 --port 8000`.
3. In a second terminal from the repository root, run `cd frontend`, `npm ci`, and `npm run dev`.
4. Open [the local workspace](http://127.0.0.1:5173/chat). Upload `examples/demo-equipment.csv`, parse it, and index it. Try asking “DEMO-01 的额定功率是多少？”.

The example is synthetic. Use your own documents to populate the knowledge base.

### Retrieval and evaluation

The default setup uses dense retrieval. To try hybrid retrieval, start the backend with `RETRIEVAL_MODE=hybrid` and `MILVUS_COLLECTION=rag_chunks_r1` in its process environment, then index your documents into that collection. The pipeline combines vector and BM25 ranks through reciprocal rank fusion.

The evaluation runner accepts your own JSONL cases and expects a local `reports/corpus-manifest.json` snapshot. Keep the same cases and snapshot when comparing runs. See `tools/run_evaluation.py --help`.

Backend unit and regression checks run with `uv run python -m pytest -q` from `backend`. The separate `backend/integration` suite uses the dedicated services described in [the persistence guide](#verify-the-demo-with-persistence). Frontend checks run with `npx vitest run` and `npm run build` from `frontend`.

[Project architecture](docs/architecture.md)
