# CivicKB stream measurements

The benchmark sends real HTTP requests to the CivicKB streaming endpoint on an ephemeral loopback port. It checks what a client receives when a stage fails. It uses the local hash embedder, BM25, the token overlap ranker and the extractive answer generator. No model credentials, document files, held-out questions or paid requests are involved.

## Reproduce the run

Install the backend dependencies and start the project's local test Redis. Set `CIVIC_REDIS_URL` to its Redis URL on `127.0.0.1`. In the repository root, run the following commands with the backend virtual environment.

```sh
PYTHONPATH=backend backend/.venv/bin/python -m pytest -q backend/tests/test_stream_benchmark.py
PYTHONPATH=backend backend/.venv/bin/python tools/stream_benchmark.py --rounds 10 --output stream-results.json
```

Use a fresh output path on each run. The command accepts 5 to 100 rounds. Exit code 1 indicates a failed check. Inspect `samples[].error` in the JSON, including when the HTTP status is 200. Each invocation uses random cache namespaces. Keys expire by TTL. The benchmark never flushes Redis.

## Workload

The fixture has 420 synthetic, single-block documents. A public guide and a restricted guide cover the same repair service. The other 418 cover unrelated services. Anonymous requests ask which material the public guide requires. The benchmark checks the returned text and citation, scans events for the restricted marker and rejects a mismatch between streamed text and the final answer.

The client and a single Uvicorn worker run in separate threads of one Python process on the same host. Four health requests exercise the connection pool before measurement. Each round tests all seven scenarios with one request and with four simultaneous requests. The order of these widths alternates. An individual request is one sample. The four requests in a batch share the server, so their timings can be correlated.

| Scenario | Condition checked |
| --- | --- |
| `normal` | The answer cache is disabled. Both retrieval branches and the ranker run. |
| `cold` | Each request has a fresh effective date within the public guide's validity window. Redis must miss. The application and indexes are already running. |
| `hot` | The same batch repeats immediately. Redis must hit. The server rechecks access and citations. No retrieval timings may be replayed. |
| `dense_timeout` | Query embedding sleeps for 500 ms after index construction. BM25 supplies the answer. |
| `rerank_timeout` | The ranker sleeps for 500 ms. The answer uses the fused ranking without a rerank score. |
| `redis_down` | A reserved, non-listening loopback port refuses the Redis connection. The normal retrieval path still returns the public citation. |
| `generator_failure` | The injected generator raises an exception. The final error code must be `GENERATION_FAILED` with no streamed draft, claims or citations. |

## Clock and counts

The client starts its monotonic clock just before sending each POST. Startup and index construction are outside that interval.

| JSON field | Client observation |
| --- | --- |
| `ttft_ms` | Always null in this run. Time to first token requires a token emitted by a model. The extractive generator produces no model token stream. |
| `first_event_ms` | The client parses the first complete SSE event, `meta`. |
| `first_body_ms` | The first `delta.text` that contains a non-whitespace character. |
| `first_verified_ms` | The client receives the complete `final` event with `status=answered` and `verified=true`. |
| `total_ms` | The response stream closes, or the attempt fails. |

A final error has no body delta or verified answer. Missing measurements stay null. Each metric reports its own observed count, median, nearest-rank p95, minimum and maximum. The denominator for availability includes every attempted request, including timeouts and the expected generator failures. A correctly handled generation failure passes the failure check and contributes zero available answers.

The server reports stage timings under `phases_ms`. Its timestamps precede socket delivery. Parallel retrieval stages overlap. On timeout the affected lane records its configured budget. The independent client clock and the server's enclosing `retrieval` duration show how long the request actually waited. A timed-out worker can finish after the response.

## Local results

All 350 requests completed with HTTP 200. The final events contained 300 verified answers and 50 expected generation errors. All 50 cold requests missed and all 50 replays hit Redis. The independent outage client recorded 50 failed reads and 50 successful fallbacks. The benchmark observed no unexpected outcomes.

The 10-round run used macOS on arm64 with 10 logical CPUs, Python 3.12.12, Uvicorn 0.54.0 and HTTPX 0.29.0. One-minute load averages were 5.52 before the run and 5.16 afterward. The process used 4.30 CPU seconds during 17.46 wall seconds, including client startup and connection warmup. This test measures one local process and one eligible guide per query. It does not establish production throughput or remote model latency.

Times are client p50 / p95 in milliseconds. Each row names the scenario and concurrency. With ten observations, the nearest-rank p95 equals the maximum. TTFT was null for all 350 requests.

| Scenario / concurrency | Verified / attempts | First SSE | First body | Verified final | Total | Total range |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `normal` / 1 | 10/10 | 7.51 / 13.17 | 8.76 / 21.36 | 8.94 / 21.98 | 9.39 / 22.80 | 8.01 to 22.80 |
| `normal` / 4 | 40/40 | 23.40 / 58.23 | 24.27 / 61.68 | 30.55 / 61.75 | 31.99 / 64.77 | 16.34 to 86.47 |
| `cold` / 1 | 10/10 | 1.21 / 3.20 | 12.43 / 18.83 | 12.58 / 19.26 | 13.03 / 20.22 | 10.95 to 20.22 |
| `cold` / 4 | 40/40 | 16.44 / 41.78 | 35.61 / 76.79 | 35.83 / 76.87 | 36.43 / 78.74 | 13.97 to 82.18 |
| `hot` / 1 | 10/10 | 1.14 / 3.68 | 9.02 / 19.99 | 9.15 / 20.28 | 9.52 / 21.15 | 8.28 to 21.15 |
| `hot` / 4 | 40/40 | 13.95 / 40.93 | 29.83 / 45.72 | 29.95 / 45.86 | 30.80 / 54.99 | 10.34 to 71.93 |
| `dense_timeout` / 1 | 10/10 | 7.07 / 9.22 | 318.30 / 320.11 | 318.59 / 320.42 | 319.05 / 320.85 | 310.26 to 320.85 |
| `dense_timeout` / 4 | 40/40 | 21.40 / 55.34 | 328.00 / 372.09 | 328.53 / 372.39 | 330.17 / 372.76 | 312.00 to 396.52 |
| `rerank_timeout` / 1 | 10/10 | 7.83 / 16.07 | 319.07 / 325.68 | 319.26 / 326.19 | 319.73 / 327.01 | 311.16 to 327.01 |
| `rerank_timeout` / 4 | 40/40 | 24.18 / 58.18 | 333.24 / 361.47 | 333.98 / 361.55 | 334.68 / 362.45 | 316.91 to 377.11 |
| `redis_down` / 1 | 10/10 | 1.30 / 3.45 | 61.07 / 78.47 | 61.44 / 78.91 | 61.80 / 79.74 | 61.16 to 79.74 |
| `redis_down` / 4 | 40/40 | 6.14 / 11.20 | 99.94 / 109.58 | 101.51 / 113.06 | 102.29 / 114.24 | 81.58 to 115.49 |
| `generator_failure` / 1 | 0/10 | 7.91 / 13.93 | null | null | 8.69 / 15.47 | 8.34 to 15.47 |
| `generator_failure` / 4 | 0/40 | 26.09 / 66.21 | null | null | 33.74 / 70.10 | 16.16 to 82.41 |

### Interpreting the budgets

An ordinary single request spent a median 6.31 ms in query understanding, 0.51 ms in retrieval and 0.18 ms in generation with verification. A separate profile of the same fixture identified repeated catalog normalization as the main cost in query understanding. The median single hot cache read, including authorization and evidence checks, took 7.67 ms. Cold and hot ranges overlapped at both concurrency levels. These samples confirm cache use but do not establish a stable speedup.

The configured budgets are 300 ms for dense retrieval, 180 ms for BM25, 300 ms for reranking and 2,500 ms for generation. In ordinary single requests the respective stage p95 values were 0.69, 0.57, 0.10 and 0.71 ms. The fixture exercises local providers and leaves most of each budget unused.

With 500 ms of injected delay, median enclosing retrieval time reached 310.36 ms for a single dense timeout and 310.56 ms for a single rerank timeout. All 100 affected requests delivered metadata within 300 ms, switched to fallback before the slow provider returned and produced a verified answer. Scheduling and the remaining work took the total beyond 300 ms. The measurements support a 300 ms cutoff for the tested stages. They cannot determine the best cutoff for a hosted provider.
