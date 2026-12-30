# Equipment baseline

The feature branch starts at `21cf0bdb441498663bb6cf34f639bdc650d3d7fe` on `main`. The clean public checkout contained 80 tracked files and no CI workflow. A separate comparison covered application Python, Python tests and evaluation code, and frontend TypeScript. All 20 backend application files matched the local equipment project. Of 56 common source and test paths, 53 matched byte for byte. A separate teaching reference shared 21 paths and no matching bytes in this comparison. No reference implementation or course material is required for the public build.

## Original checks

Run the following commands from the repository root at the base commit with Python 3.12 and Node 24.

```sh
(cd backend && uv sync --frozen)
PYTHONPATH=backend backend/.venv/bin/python -m pytest backend/tests evaluation/tests -q
(cd frontend && npm ci && npm test && npm run lint && npm run build)
```

The local checkout passed 80 Python tests and 13 frontend tests. The original lint and production build passed. Python reported a TestClient deprecation warning. No cloud model ran in these checks.

## Profiles

The equipment app in `backend/rag_app/main.py` owns the existing document, retrieval, chat, trace, and service routes. `storage.py` keeps local state. `indexing.chunk_blocks` uses a 600 character window and 100 characters of overlap. `indexing.retrieval_profile` defaults to dense. `answering.select_context` applies count and character limits in rank order. `hybrid.reciprocal_rank_fusion` records both ranks. `ledger.py` and `source_claims.py` check calculations and attribution. The Vite interface in `frontend` consumes these routes.

[Archived equipment profile](../../config/equipment-final.json) records a distinct hybrid run. Its environment table defines the non-secret process overrides. The run used text-embedding-v4 at 1,024 dimensions, BM25, RRF with k of 60, 10 candidates, 5 context passages and 6,000 characters. Reranking was off. FLAT and COSINE describe index creation settings. A private replay verified 36 synthetic originals, 2,091 parsed blocks, 2,143 chunks and their window boundaries. The repeated checks read archived responses without making API calls. Recreating the original answers requires the original data and authorized providers.

## Comparison rules

A private 24-question replay held the candidate lists fixed. Top 10 covered 27 of 35 necessary groups. Selecting 5, 6 and 7 passages covered 22, 24 and 27 groups, respectively. This isolates selection loss. It does not measure answer improvement. The new public experiments use a separate corpus and evaluator. Keep their denominators separate from these historical observations.
