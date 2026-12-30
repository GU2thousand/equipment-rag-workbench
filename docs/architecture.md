# Architecture

## CivicKB and shared retrieval

The [server](../backend/rag_app/core/server.py) accepts local synthetic documents. The API binds each request to a server-defined principal. The [catalog](../backend/rag_app/core/catalog.py) holds an immutable view for a request, backed by memory or a [PostgreSQL revision](postgres.md). The revision, day, access scope and algorithm profile separate Redis entries. The public ISR page contains no user data.

1. Verify the source fingerprint. Parse native pages and route unreadable regions to optional [OCR](ocr.md). Preserve sheet, row, heading, effective interval and physical block identity. Keep incomplete items in review.
2. Resolve accessible versions before retrieval. Normalize the question and preserve hard document and page filters. Dispatch dense and BM25 searches over the same authorized subset. Combine ranks with RRF. Reserve requested sources and fill within count and character budgets. Reranking is optional.
3. The [answer gate](../backend/rag_app/core/answer.py) reconstructs cited facts, checks applicability and recomputes supported amounts or deadlines. Only a verified answer can stream body text. Refusal, requests for missing parameters and service errors are distinct.
4. Recheck cached citations against the current view. The [client](../civic-web/app/answer.tsx) can open each at its own effective date without inventing a ranking for a cache hit. Read-only GraphQL uses the same access boundaries. The [benchmark](results.md) separates service behavior from answer quality.

The new [Workbench](../backend/rag_app/core/pipeline.py) also accepts equipment requests with their own vocabulary and rules. It does not replace the separate equipment HTTP service.

## Original equipment service

1. Parse each document and keep source positions such as page, slide, or cell range.
2. Chunk and embed the parsed text, then store vectors and provenance in Milvus.
3. Retrieve candidates via dense or hybrid retrieval, apply the context budget, and send the selected evidence to the answer model.
4. Validate citation IDs against the selected context. The answer carries the original source metadata.
5. Diagnose failures across original, parsing, chunking, candidate ranking, context selection, and generation. Compare the same questions when testing one change.

The workspace interface uses a React language context backed by localStorage. Its language setting is separate from the backend answer prompt.
