# CivicKB requirements and evidence

The module names identify owners. Paths without a directory are relative to `backend/rag_app/core` and `backend/tests`. M0 reports the original state. Later rows give the acceptance condition, change area, checks, observed result and remaining gap. Chapter numbers refer to the source brief. Review records and historical data remain private. An unverified row is marked PARTIAL or BLOCKED.

| ID | Chapter | Owner | Baseline | Acceptance condition | Source | Check | Result and gap | Status |
|---|---|---|---|---|---|---|---|---|
| M00.01 | 0,1,2 | audit | Equipment only | Remote SHA, clean branch, instruction scope, three-tree comparison and unchanged checks | `docs/audit/BASELINE.md` | `config/equipment-final.json` | 80 Python and 13 UI checks passed. Historical files replayed offline. | PASS |
| M00.02 | 0,1,2 | audit | Equipment only | Check immutable runs, ingestion, citations and reference claims | `docs/audit/BASELINE.md` | `config/equipment-final.json` | 80 Python and 13 UI checks passed. Historical files replayed offline. | PASS |
| M00.03 | 0,1,2 | audit | Equipment only | Keep raw samples, course content and credentials local | `docs/audit/BASELINE.md` | `config/equipment-final.json` | Pending verification | PARTIAL |
| M00.04 | 0,1,2 | audit | Equipment only | Use separate workers with evidence, receipts and an independent review | `docs/audit/BASELINE.md` | `config/equipment-final.json` | Pending verification | PARTIAL |
| M01.01 | 4.3 | history | Equipment only | Keys, hashes, versions, document numbers and structural locator checks | `evaluation/evidence.py` | `evaluation/tests/test_evidence.py` | Pending verification | PARTIAL |
| M01.02 | 4.3 | history | Equipment only | Text anchors, candidate spans, any-of and ambiguity diagnostics | `evaluation/evidence.py` | `evaluation/tests/test_evidence.py` | Pending verification | PARTIAL |
| M01.03 | 4.3 | history | Equipment only | Retain version changes and unknowns independently from misses | `evaluation/evidence.py` | `evaluation/tests/test_evidence.py` | Pending verification | PARTIAL |
| M01.04 | 4.3 | history | Equipment only | Pair every successful run and retain failed or unscored rows | `evaluation/evidence.py` | `evaluation/tests/test_evidence.py` | Private comparison only | BLOCKED |
| M01.05 | 4.3 | history | Equipment only | Separate human, assistant, deterministic and pending judgments across 14 measures | `evaluation/evidence.py` | `evaluation/tests/test_evidence.py` | Private comparison only | BLOCKED |
| M02.01 | 4.2,6.3 | parsing | Equipment only | Dispatch PDF, scans, photos, DOCX, XLSX, PPTX, CSV, Markdown, HTML and text | `parsing.py` | `test_parsing.py` | Pending verification | PARTIAL |
| M02.02 | 4.2,6.3 | parsing | Equipment only | Distinguish native layout, OCR and vision with explicit provider provenance | `parsing.py` | `test_parsing.py` | Pending verification | PARTIAL |
| M02.03 | 4.2,6.3 | parsing | Equipment only | Retry and cache by content and parser version, queue low confidence | `parsing.py` | `test_parsing.py` | Pending verification | PARTIAL |
| M02.04 | 4.2,6.3 | parsing | Equipment only | Preserve identifiers, version, raw text, locator, paths, region and scope | `parsing.py` | `test_parsing.py` | Pending verification | PARTIAL |
| M02.05 | 4.2,6.3 | parsing | Equipment only | Join only continuous tables with consistent headers, title, positions and structure | `parsing.py` | `test_parsing.py` | Pending verification | PARTIAL |
| M02.06 | 4.2,6.3 | parsing | Equipment only | Keep nested headers, units, merged cells, footnotes, exception and two-page origin | `parsing.py` | `test_parsing.py` | Pending verification | PARTIAL |
| M02.07 | 4.2,6.3 | parsing | Equipment only | Reject unrelated or interrupted tables and similar model identifiers | `parsing.py` | `test_parsing.py` | Pending verification | PARTIAL |
| M02.08 | 4.2,6.3 | parsing | Equipment only | Compare windows, rows, parents, titles, summary and question expansion | `parsing.py` | `test_parsing.py` | Pending verification | PARTIAL |
| M02.09 | 4.2,6.3 | parsing | Equipment only | Return unique parents within character and count limits | `parsing.py` | `test_parsing.py` | Pending verification | PARTIAL |
| M03.01 | 4.2,6.3 | lifecycle | Equipment only | Idempotent version publication and incremental reindexing | `eligibility.py` | `test_eligibility.py` | Pending verification | PARTIAL |
| M03.02 | 4.2,6.3 | lifecycle | Equipment only | Current, historical, future, expired, pending and explicitly compared versions | `eligibility.py` | `test_eligibility.py` | Pending verification | PARTIAL |
| M03.03 | 4.2,6.3 | lifecycle | Equipment only | Restrict district, service, person and time at retrieval and citation | `eligibility.py` | `test_eligibility.py` | Pending verification | PARTIAL |
| M03.04 | 4.2,6.3 | lifecycle | Equipment only | Supersede without erasure and invalidate obsolete caches | `eligibility.py` | `test_eligibility.py` | Pending verification | PARTIAL |
| M04.01 | 4.2,6.3 | query | Equipment only | Normalize text without changing numbers, entities, units, dates or negation | `query.py` | `test_query.py` | Pending verification | PARTIAL |
| M04.02 | 4.2,6.3 | query | Equipment only | Separate aliases, acronyms, units and product dictionaries by domain | `query.py` | `test_query.py` | Pending verification | PARTIAL |
| M04.03 | 4.2,6.3 | query | Equipment only | Recognize intents, multi-source needs and structured entities | `query.py` | `test_query.py` | Pending verification | PARTIAL |
| M04.04 | 4.2,6.3 | query | Equipment only | Resolve references without accepting dialogue as evidence | `query.py` | `test_query.py` | Pending verification | PARTIAL |
| M04.05 | 4.2,6.3 | query | Equipment only | Fuse original and guarded rewrites, fall back on failure | `query.py` | `test_query.py` | Pending verification | PARTIAL |
| M04.06 | 4.2,6.3 | query | Equipment only | Protect numbers, document names, pages, slides and fixed sources | `query.py` | `test_query.py` | Pending verification | PARTIAL |
| M04.07 | 4.2,6.3 | query | Equipment only | Reserve at most two preferred hits then complete global results | `query.py` | `test_query.py` | Pending verification | PARTIAL |
| M04.08 | 4.2,6.3 | query | Equipment only | Ask for necessary missing fields, consider city policy before district | `query.py` | `test_query.py` | Pending verification | PARTIAL |
| M05.01 | 4.2,6.3 | retrieval | Equipment only | Preserve cloud adapters, Milvus and legacy debugger | `retrieval.py` | `test_retrieval.py` | Pending verification | PARTIAL |
| M05.02 | 4.2,6.3 | retrieval | Equipment only | Run scoped vector and BM25 lanes concurrently and record each rank | `retrieval.py` | `test_retrieval.py` | Pending verification | PARTIAL |
| M05.03 | 4.2,6.3 | retrieval | Equipment only | Apply identical access and metadata predicates before scoring | `retrieval.py` | `test_retrieval.py` | Pending verification | PARTIAL |
| M05.04 | 4.2,6.3 | retrieval | Equipment only | Record RRF contributions and exact source recovery | `retrieval.py` | `test_retrieval.py` | Pending verification | PARTIAL |
| M05.05 | 4.2,6.3 | retrieval | Equipment only | Inspect FLAT and HNSW schema, metric, dimension, M and ef on matched data | `retrieval.py` | `test_retrieval.py` | Pending verification | PARTIAL |
| M05.06 | 4.2,6.3 | retrieval | Equipment only | Validate scores, thresholds, rank changes, timeouts and fallback | `retrieval.py` | `test_retrieval.py` | Pending verification | PARTIAL |
| M05.07 | 4.2,6.3 | retrieval | Equipment only | Compare Top 5, 6, 7, dynamic, priority and coverage with paired costs | `retrieval.py` | `test_retrieval.py` | Pending verification | PARTIAL |
| M05.08 | 4.2,6.3 | retrieval | Equipment only | Deduplicate passages and parents, account for exclusions and renumber citations | `retrieval.py` | `test_retrieval.py` | Pending verification | PARTIAL |
| M06.01 | 4.2,6.3 | generation | Equipment only | Use only authorized evidence and ignore embedded instructions | `answer.py` | `test_answer.py` | Pending verification | PARTIAL |
| M06.02 | 4.2,6.3 | generation | Equipment only | Validate inline and returned IDs, support, original location and versions | `answer.py` | `test_answer.py` | Pending verification | PARTIAL |
| M06.03 | 4.2,6.3 | generation | Equipment only | Bind each claim to subject, attribute, quantity, unit, date and conditions | `answer.py` | `test_answer.py` | Pending verification | PARTIAL |
| M06.04 | 4.2,6.3 | generation | Equipment only | Enforce row and column identity, footnotes and exception coverage | `answer.py` | `test_answer.py` | Pending verification | PARTIAL |
| M06.05 | 4.2,6.3 | generation | Equipment only | Distinguish deterministic proof from optional semantic review | `answer.py` | `test_answer.py` | Pending verification | PARTIAL |
| M06.06 | 4.2,6.3 | generation | Equipment only | Use bounded decimal operators, ranges, percentage, cap, rounding and evidence lineage | `answer.py` | `test_answer.py` | Pending verification | PARTIAL |
| M06.07 | 4.2,6.3 | generation | Equipment only | Validate working days, calendar coverage, holidays, swaps and missing parameters | `answer.py` | `test_answer.py` | Pending verification | PARTIAL |
| M06.08 | 4.2,6.3 | generation | Equipment only | Separate absent, repealed and conflicting policies from clarification and errors | `answer.py` | `test_answer.py` | Pending verification | PARTIAL |
| M07.01 | 4.2,6.3 | regression | Equipment only | Move the right workbook into context without a near-model match | `pipeline.py` | `test_regressions.py` | Pending verification | PARTIAL |
| M07.02 | 4.2,6.3 | regression | Equipment only | Prevent same-value historical citations for current claims | `pipeline.py` | `test_regressions.py` | Pending verification | PARTIAL |
| M07.03 | 4.2,6.3 | regression | Equipment only | Keep both valid periods for explicit comparison | `pipeline.py` | `test_regressions.py` | Pending verification | PARTIAL |
| M07.04 | 4.2,6.3 | regression | Equipment only | Preserve every safety condition and precedence or abstain | `pipeline.py` | `test_regressions.py` | Pending verification | PARTIAL |
| M07.05 | 4.2,6.3 | regression | Equipment only | Replay private failures without publishing their source | `pipeline.py` | `test_regressions.py` | Pending verification | PARTIAL |
| M08.01 | 4.1 | corpus | Absent | Record origin, publication, permission, version, scope, original checksum and acquisition | `corpus.py` | `test_corpus.py` | Pending verification | PARTIAL |
| M08.02 | 4.1 | corpus | Absent | Count unique physical sources, scanned files, slides and tables separately | `corpus.py` | `test_corpus.py` | Pending verification | PARTIAL |
| M08.03 | 4.1 | corpus | Absent | Clearly isolate fiction from authorized originals | `corpus.py` | `test_corpus.py` | Pending verification | PARTIAL |
| M09.01 | 4.3,6.3 | cases | Absent | Freeze 80 development and 160 held-out questions including 36 held-out refusals | `evaluation/civic_cases.py` | `evaluation/tests/test_cases.py` | Pending verification | PARTIAL |
| M09.02 | 4.3,6.3 | cases | Absent | Cover the required tasks and retain all answer, evidence, scope and difficulty fields | `evaluation/civic_cases.py` | `evaluation/tests/test_cases.py` | Pending verification | PARTIAL |
| M09.03 | 4.3,6.3 | cases | Absent | Check family, fact and paraphrase isolation and no answer leakage | `evaluation/civic_cases.py` | `evaluation/tests/test_cases.py` | Pending verification | PARTIAL |
| M09.04 | 4.3,6.3 | cases | Absent | Separate generator, review status, dual annotation and adjudication | `evaluation/civic_cases.py` | `evaluation/tests/test_cases.py` | Pending verification | PARTIAL |
| M10.01 | 4.3,6.3 | evaluation | Absent | Run S0 to S4 cumulatively under matched permission and generation constraints | `evaluation/civic_eval.py` | `evaluation/tests/test_civic_eval.py` | Pending verification | PARTIAL |
| M10.02 | 4.3,6.3 | evaluation | Absent | Keep stage and single-variable comparisons separate | `evaluation/civic_eval.py` | `evaluation/tests/test_civic_eval.py` | Pending verification | PARTIAL |
| M10.03 | 4.3,6.3 | evaluation | Absent | Track retrieval, correctness, citations, refusal, clarification and timing denominators | `evaluation/civic_eval.py` | `evaluation/tests/test_civic_eval.py` | Pending verification | PARTIAL |
| M10.04 | 4.3,6.3 | evaluation | Absent | Keep failed runs, pending scores, regressions and matched changes | `evaluation/civic_eval.py` | `evaluation/tests/test_civic_eval.py` | Pending verification | PARTIAL |
| M10.05 | 4.3,6.3 | evaluation | Absent | Store reproducible snapshots with cost, first body and total latency | `evaluation/civic_eval.py` | `evaluation/tests/test_civic_eval.py` | Pending verification | PARTIAL |
| M11.01 | 5,6.3 | storage | Absent | Test transactional migration, reinitialization, constraints, indexes and plans | `postgres.py` | `test_postgres.py` | Pending verification | PARTIAL |
| M11.02 | 5,6.3 | storage | Absent | Persist scoped policy versions, relations, index state, runs, results and audit | `postgres.py` | `test_postgres.py` | Pending verification | PARTIAL |
| M11.03 | 5,6.3 | storage | Absent | Check GraphQL document, policy, retrieval, citations and nested SQL counts | `postgres.py` | `test_postgres.py` | Pending verification | PARTIAL |
| M11.04 | 5,6.3 | storage | Absent | Verify Redis query and answer TTL, hit, version expiry, isolation and failure | `postgres.py` | `test_postgres.py` | Pending verification | PARTIAL |
| M11W.01 | 5,6.3 | web | Absent | Search and inspect policies, versions, locations and original citations | `civic-web` | `civic-web` | Pending verification | PARTIAL |
| M11W.02 | 5,6.3 | web | Absent | Show streamed QA, debug, refusal, clarification and evaluation | `civic-web` | `civic-web` | Pending verification | PARTIAL |
| M11W.03 | 5,6.3 | web | Absent | Allow ISR only for public pages with a measured Lighthouse control | `civic-web` | `civic-web` | Pending verification | PARTIAL |
| M12.01 | 6.3 | operations | Absent | Authenticate and enforce role, region, user and department | `api.py` | `test_api.py` | Pending verification | PARTIAL |
| M12.02 | 6.3 | operations | Absent | Protect original bytes, parent, citation, cache, debug and trace | `api.py` | `test_api.py` | Pending verification | PARTIAL |
| M12.03 | 6.3 | operations | Absent | Degrade the failing lane, preserve permission and stop when no lane remains | `api.py` | `test_api.py` | Pending verification | PARTIAL |
| M12.04 | 6.3 | operations | Absent | Separate rerank, generation, datastore and provider error budgets | `api.py` | `test_api.py` | Pending verification | PARTIAL |
| M12.05 | 6.3 | operations | Absent | Correlate IDs and code, phase timing, use, hit rate and redacted alerts | `api.py` | `test_api.py` | Pending verification | PARTIAL |
| M12.06 | 6.3 | operations | Absent | Probe single and concurrent, cold and warm, delay and outage scenarios | `api.py` | `test_api.py` | Pending verification | PARTIAL |
| M12.07 | 6.3 | operations | Absent | Distinguish SSE open, first event, first content, verified answer and total | `api.py` | `test_api.py` | Pending verification | PARTIAL |
| M13.01 | 6.3 | acceptance | Absent | Verify each row using the runtime and at least one relevant control | `docs/audit` | `backend/tests` | Pending verification | PARTIAL |
| M13.02 | 6.3 | acceptance | Absent | Independent reviews cover parsing, query, generation, evaluation, access, full stack and release | `docs/audit` | `backend/tests` | Pending verification | PARTIAL |
| M13.03 | 6.3 | acceptance | Absent | Reproduce, repair, retest and independently recheck defects | `docs/audit` | `backend/tests` | Pending verification | PARTIAL |
| M13.04 | 6.3 | acceptance | Absent | Install and run a new checkout with isolated migrations, ports and data | `docs/audit` | `backend/tests` | Pending verification | PARTIAL |
| M13.05 | 6.3 | acceptance | Absent | Exercise desktop and mobile upload, parsing, search, stream, click, filters and errors | `docs/audit` | `backend/tests` | Pending verification | PARTIAL |
| M14.01 | delivery | CI | Absent | Test Python, lint, types, frontend production build and browser in CI | `.github/workflows` | `README.md` | Pending verification | PARTIAL |
| M14.02 | delivery | CI | Absent | Test real migrations, graph, search, evidence, permissions, evaluation and demo offline | `.github/workflows` | `README.md` | Pending verification | PARTIAL |
| M14.03 | delivery | CI | Absent | Review staged contents, size, dependency locks, rights and secrets before push | `.github/workflows` | `README.md` | Pending verification | PARTIAL |
| M14.04 | delivery | CI | Absent | Document architecture, results, limitations, operations and rollback in PR | `.github/workflows` | `README.md` | Pending verification | PARTIAL |
| M14.05 | delivery | CI | Absent | Monitor exact head checks and handle relevant automated findings without merging | `.github/workflows` | `README.md` | Pending verification | PARTIAL |
| M15.01 | 0,1,2,5 | scope | Absent | No metered calls or production effects, retain data and review gates | `docs/audit` | `README.md` | Local review only | PARTIAL |
| M15.02 | 0,1,2,5 | scope | Absent | Separate personal development, reference targets and unproven employer outcomes | `docs/audit` | `README.md` | Local review only | PARTIAL |
| M15.03 | 0,1,2,5 | scope | Absent | Deliver private audit, test artifacts, reproduction, gap register and release links | `docs/audit` | `README.md` | Local review only | PARTIAL |
