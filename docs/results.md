# CivicKB evidence and limits

The shared [Workbench](../backend/rag_app/core/pipeline.py) supports equipment and civic inputs. The original equipment app remains available. The [offline demo](../README.md#civickb-offline-demo) uses generated documents and runs without a model account.

## Frozen study

Run revision [8e8b0f7](https://github.com/GU2thousand/equipment-rag-workbench/tree/8e8b0f74a8a6b667328b74e802fdfe2cbe75e924) to reproduce the study. Later revisions tightened payment coverage and changed expired-policy messages. Their held-out quality has not been measured. Rerunning these published questions after inspecting failures cannot yield a fresh blind estimate.

We generated 420 fictional files in 210 version chains with 420 physical tables. The 110 presentations are PPTX. There are no scanned files in this corpus. The [split](corpus.md) separates 80 development and 160 held-out questions by family. We fixed the development configuration before running each held-out question once per stage. The runner gave the workbench only the original question, anonymous access and a fixed simulation date. All stages used the same permissions, version eligibility, local 1024-dimensional feature hashing and extractive generator.

| Stage | Cumulative change | All checks passed / 160 | Required groups in final top five / 139 | Complete context / 112 | Correct refusals / 36 |
|---|---|---:|---:|---:|---:|
| S0 | Dense, fixed windows, five contexts | 24 | 13 | 14 | 15 |
| S1 | Structural chunks with parent evidence and titles | 20 | 88 | 87 | 2 |
| S2 | Query understanding, guarded rewrite and source priority | 105 | 106 | 106 | 18 |
| S3 | BM25, RRF, local token F1 ranker and coverage selection | 95 | 113 | 92 | 18 |
| S4 | Claim checks, refusal rules and controlled calculations | 117 | 113 | 92 | 34 |

All 800 attempts completed. The 43 S4 failures count against the 160 planned cases. Full success rose from 15% to 73.125%. S1 lost 14 previously passing questions and gained 10. S3 lost 11 and gained one. Adding context exposed the generator to similar facts. The local ranker also pushed relevant passages down. These stages change multiple components, so their deltas cannot measure a single component's effect. See [experiment commands](experiments.md) and [scoring rules](scoring.md).

- S4 answered 73 of 112 answerable cases with the required behavior and points. It incorrectly refused 22 of those 112. It clarified 11 of 12 incomplete questions. Table success was 15/25.
- Rules accepted 247 of 249 emitted claim-to-source links. Only 101 of 139 required groups had supporting citations. High precision on emitted links can coexist with missing evidence.
- In S4 the fused top five covered 125/139 groups. Local reranking reduced that to 113/139. On development data, disabling reranking kept 77/80 full successes and improved context coverage from 76/79 to 78/79. The demo leaves reranking off. S4 intentionally turns it on.
- In a separate post-study annotation exercise, two AI-assisted votes agreed exactly on 146/160 labels. A third AI review adjudicated 14 disagreements. These reviews did not revise the labels or scores. Human validation remains open.

## What the checks cover

The [requirements matrix](audit/REQUIREMENTS_MATRIX.md) links each capability to code and tests. The original Python and equipment client suites had 80 and 13 passing tests. The extended local suite passed 1,939 Python cases with PostgreSQL, Redis, Milvus and opt-in Apple Vision. A second isolated install passed 1,937 with the two Apple-only checks skipped. The equipment and CivicKB clients passed 13 and 14 tests. On the persistent demo, 22 Chromium checks passed twice across desktop and mobile emulation. These counts describe local runs. Check the current pull request for hosted jobs.

A 12-document [GraphQL query](postgres.md) went from 13 to 2 SELECTs in each of five paired runs. In the [Milvus comparison](milvus.md), both indexes matched all 236 exact top-ten sets when allowing ties at the cutoff. The raw sets shared 2,338 of 2,360 positions per round. This is a small local comparison.

A separate [streaming benchmark](streaming.md) exercised 1,750 loopback requests on 420 short fixtures. It returned 1,500 expected answers and 250 explicit errors for injected generation failures. The P95 time to first nonempty body was 17.33 ms at concurrency one and 45.86 ms at four for the normal path. An extractive generator has no model-token TTFT. [Lighthouse](browser.md) measured the public SSR control and ISR page 15 times each on revision 1e3fee8. Median FCP was 73.237 ms and 66.391 ms respectively. One of three batches favored SSR. These local timings do not establish a consistent field improvement.

## Limits and rollback

The deterministic verifier can miss intent, condition or scope errors. Synthetic data, programmatic scores and AI-assisted review cannot establish real policy correctness. Production authentication, an authoritative calendar, live paid generation, embedding, OCR, reranking and semantic judging require separate validation. Do not use this demo to decide eligibility.

Use a dedicated schema and new Redis namespace for the demo. Run the [migrations and initialization](../README.md#verify-the-demo-with-persistence) before loading fixtures. To roll back, stop the new web and API processes, switch back to the previous equipment release and its original configuration, and stop only the demo Compose project. Keep the new schema, volumes and index collections isolated for inspection. The original equipment release does not depend on them.
