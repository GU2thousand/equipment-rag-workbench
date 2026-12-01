import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic

import httpx

ROOT = Path(__file__).resolve().parents[1]
PARAMETERS = {
    "top_k": 10, "final_k": 5, "max_chars": 6000,
    "models": {"embedding": "text-embedding-v4", "chat": "qwen-plus"},
    "prompt_version": "v1", "chunk": {"window": 600, "overlap": 100},
}
GROUPS = {"retrieval_groups": "candidates", "context_groups": "context"}
COURSE_BLOCK_PREFIX = tuple(f"D{number:02}-" for number in range(1, 37))


def structural_group(group, evidence, chunks):
    if group_found(group, evidence, chunks):
        return True
    targets = [evidence.get(ident, {}).get("locator", {}).get("block_id") for ident in group["any_of"]]
    if not targets or not all(targets):
        return None
    if any(not (chunk.get("block_id") or "").startswith(COURSE_BLOCK_PREFIX) for chunk in chunks):
        return None
    return False
BEHAVIORS = {"answer": "answered", "calculate_with_evidence": "answered",
             "refuse_insufficient_evidence": "refused", "ask_clarification": "clarify"}


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def dump(path, data):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def ask_payload(case):
    return {"question": case["question"], "conversation_history": case.get("conversation_history", [])}


def create_run_dir(path):
    path.mkdir(parents=True)
    return path


def run_cases(cases, execute):
    consecutive = 0
    for case in cases:
        payload = ask_payload(case)
        row = execute(payload)
        yield {"case_id": case["case_id"], "request": payload, **row}
        consecutive = consecutive + 1 if row["execution"] == "http_error" else 0
        if consecutive == 3:
            break


def http_execute(client, payload):
    start = monotonic()
    response = trace = None
    status = None
    try:
        reply = client.post("/api/ask", json=payload)
        status = reply.status_code
        reply.raise_for_status()
        response = reply.json()
        run_id = response["run_id"]
        if not isinstance(run_id, str) or len(run_id) != 32 or any(c not in "0123456789abcdef" for c in run_id):
            raise ValueError("invalid run ID")
        reply = client.get(f"/api/traces/{run_id}")
        status = reply.status_code
        reply.raise_for_status()
        trace = reply.json()
        execution = "ok"
    except httpx.TimeoutException:
        execution = "timeout"
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        execution = "http_error"
    return {"response": response, "trace": trace, "execution": execution, "http_status": status,
            "elapsed_ms": round((monotonic() - start) * 1000, 2),
            "usage": trace.get("usage") if trace else None}


def fixed_transport(request):
    if request.url.path == "/api/ask":
        data = {"status": "refused", "answer": "固定响应演练", "missing": "",
                "citations": [], "run_id": "0" * 32}
        return httpx.Response(200, json=data)
    if request.url.path == "/api/traces/" + "0" * 32:
        return httpx.Response(200, json={"candidates": [], "context": [], "usage": None})
    return httpx.Response(404, json={})


def resume_cases(cases, records):
    return [case for case in cases if records.get(case["case_id"], {}).get("execution") != "ok"]


def load_config(path):
    if path is None:
        return PARAMETERS
    config = dict(
        line.split("=", 1) for raw in path.read_text(encoding="utf-8").splitlines()
        if (line := raw.strip()) and not line.startswith("#")
    )
    expected = {"TOP_K", "FINAL_K", "CONTEXT_MAX_CHARS", "CHUNK_WINDOW", "CHUNK_OVERLAP",
                "CHAT_MODEL", "EMBEDDING_MODEL", "EMBEDDING_DIM", "PROMPT_VERSION", "MILVUS_COLLECTION"}
    strategy = config.get("CHUNK_STRATEGY")
    mode = config.get("RETRIEVAL_MODE", "dense")
    rerank = config.get("RERANK_ENABLED", "0")
    policy = config.get("GENERATION_POLICY", "baseline")
    scoped = config.get("SOURCE_SCOPED_RETRIEVAL")
    if (config.keys() - {"CHUNK_STRATEGY", "RETRIEVAL_MODE", "RERANK_ENABLED", "GENERATION_POLICY", "SOURCE_SCOPED_RETRIEVAL"} != expected
        or scoped not in {None, "0", "1", "prefer"}
        or strategy not in {None, "table_rows"} or mode not in {"dense", "hybrid"}
        or rerank not in {"0", "1"} or (rerank == "1" and mode != "hybrid")
        or policy not in {"baseline", "ledger"}):
        raise ValueError("实验配置必须只包含规定的非密钥字段")
    result = {
        "top_k": int(config["TOP_K"]), "final_k": int(config["FINAL_K"]),
        "max_chars": int(config["CONTEXT_MAX_CHARS"]),
        "chunk": {"window": int(config["CHUNK_WINDOW"]), "overlap": int(config["CHUNK_OVERLAP"])},
        "models": {"embedding": config["EMBEDDING_MODEL"], "chat": config["CHAT_MODEL"]},
        "prompt_version": config["PROMPT_VERSION"],
        "embedding_dim": int(config["EMBEDDING_DIM"]), "collection": config["MILVUS_COLLECTION"],
        "config_sha256": sha256(path),
    }
    if scoped is not None:
        result["source_scoped"] = scoped == "1"
        if scoped == "prefer":
            result["source_priority"] = True
    if strategy:
        result["chunk_strategy"] = strategy
    if "RETRIEVAL_MODE" in config:
        result["retrieval_profile"] = {"mode": mode, "rerank": rerank == "1", "rrf_k": 60,
                                       "bm25_k1": 1.2, "bm25_b": 0.75}
    if "GENERATION_POLICY" in config:
        result["generation_policy"] = policy
    expected_parameters = {**PARAMETERS, "prompt_version": "v2-ledger" if policy == "ledger" else "v1"}
    limit_keys = ("top_k", "final_k", "max_chars")
    allowed_limits = {(10, 5, 6000), (30, 5, 6000), (30, 15, 6000), (30, 15, 30000)}
    if (any(result[key] != value for key, value in expected_parameters.items() if key not in limit_keys)
        or tuple(result[key] for key in limit_keys) not in allowed_limits or result["embedding_dim"] != 1024):
        raise ValueError("当前运行器要求冻结的模型、切块和一组受支持的检索预算")
    return result


def execute_run(cases_path, label, api, *, smoke_only=False, fake=False, resume=False, config_path=None):
    if Path(label).name != label or label in {"", ".", ".."}:
        raise ValueError("无效的运行标签")
    cases = [row for row in jsonl(cases_path) if not smoke_only or row.get("smoke") is True]
    if not cases or (smoke_only and len(cases) != 20):
        raise ValueError("题集范围不正确，冒烟集必须有 20 题")
    if len({case["case_id"] for case in cases}) != len(cases):
        raise ValueError("题集含重复编号")
    directory = ROOT / "runs" / label
    if (directory / "FROZEN").exists():
        raise ValueError("运行已冻结")
    corpus = ROOT / "reports/corpus-manifest.json"
    identity = {"label": label, "mode": "fixed_response" if fake else "live",
                "scoring_version": "v1", "case_count": len(cases), "case_sha256": sha256(cases_path),
                "corpus_sha256": sha256(corpus), "config": load_config(config_path)}
    target = directory / "records.jsonl"
    if resume:
        manifest = load(directory / "manifest.json")
        if any(manifest.get(key) != value for key, value in identity.items()):
            raise ValueError("续跑配置、题集或语料与原运行不一致")
        if [c["case_id"] for c in load(directory / "cases.json")] != [c["case_id"] for c in cases]:
            raise ValueError("续跑题目顺序与原运行不一致")
        records = {row["case_id"]: row for row in jsonl(target)} if target.exists() else {}
    else:
        uses_verified_index = (label, identity["config"].get("collection")) in {
            ("final-01", "rag_chunks_final"), ("V1-01", "rag_chunks_v1_vision"),
            ("V2-full-01", "rag_chunks_v2_full"),
        }
        if uses_verified_index or (directory.is_dir() and (identity["config"].get("chunk_strategy") == "table_rows"
                                  or label == "R1-01" and identity["config"].get("collection") == "rag_chunks_r1")):
            if uses_verified_index and not (directory / "index-manifest.json").is_file():
                raise ValueError("请先重建对应集合")
            if not (directory / "index-manifest.json").is_file() or any(
                path.name != "index-manifest.json" and path.name != "index-progress.json"
                for path in directory.iterdir()
            ):
                raise FileExistsError(directory)
            index_manifest = load(directory / "index-manifest.json")
            if not index_manifest.get("passed") or index_manifest.get("collection") != identity["config"]["collection"]:
                raise ValueError("实验索引未完成或集合不一致")
            if uses_verified_index and index_manifest.get("config_sha256") != identity["config"]["config_sha256"]:
                raise ValueError("运行配置与索引清单指纹不一致")
        else:
            create_run_dir(directory)
        manifest = {**identity, "started_at": datetime.now(timezone.utc).isoformat(), "ended_at": None}
        dump(directory / "manifest.json", manifest)
        dump(directory / "cases.json", cases)
        records = {}
    remaining = resume_cases(cases, records)
    lock = directory / ".running"
    with lock.open("x"):
        pass
    try:
        transport = httpx.MockTransport(fixed_transport) if fake else None
        with httpx.Client(base_url=api, timeout=90, transport=transport, trust_env=False) as client:
            if config_path is not None and not fake and (identity["config"].get("collection") in {"rag_chunks_final", "rag_chunks_v1_vision", "rag_chunks_v2_full"}
                    or identity["config"].get("generation_policy")
                    or identity["config"]["top_k"] != PARAMETERS["top_k"]):
                status = client.get("/api/services/cloud")
                status.raise_for_status()
                actual = status.json()["config"]
                expected_backend = {key: identity["config"][key] for key in ("top_k", "final_k", "max_chars", "prompt_version")}
                expected_backend["generation_policy"] = identity["config"].get("generation_policy", "baseline")
                if any(actual.get(key) != value for key, value in expected_backend.items()):
                    raise ValueError("实际后端问答参数与实验配置不一致")
            if identity["config"].get("retrieval_profile") and not fake:
                status = client.get("/api/services/retrieval")
                status.raise_for_status()
                check = status.json()
                profile = identity["config"]["retrieval_profile"]
                if (check.get("profile") != profile or check.get("collection") != identity["config"]["collection"]
                    or bool(check.get("source_scoped")) != identity["config"].get("source_scoped", False)
                    or bool(check.get("source_priority")) != identity["config"].get("source_priority", False)
                    or (profile["rerank"] and not check.get("rerank_configured"))):
                    raise ValueError("实际后端检索配置与实验配置不一致")
            if identity["config"].get("chunk_strategy") == "table_rows" and not fake:
                status = client.get("/api/services/milvus")
                status.raise_for_status()
                details = status.json()
                if details.get("collection") != identity["config"]["collection"] or not details.get("collection_exists"):
                    raise ValueError("请先把后端切换到对应的 P1 集合")
            for row in run_cases(remaining, lambda payload: http_execute(client, payload)):
                if row["execution"] == "ok" and not fake and config_path is not None:
                    trace = row["trace"]
                    if (any(trace.get("parameters", {}).get(key) != identity["config"][key]
                            for key in ("top_k", "final_k", "max_chars"))
                            or trace.get("models") != identity["config"]["models"]
                            or trace.get("prompt_version") != identity["config"]["prompt_version"]
                            or (identity["config"].get("generation_policy") and
                                trace.get("generation_policy") != identity["config"]["generation_policy"])
                            or (identity["config"].get("retrieval_profile") and
                                trace.get("retrieval_profile") != identity["config"]["retrieval_profile"])):
                        raise ValueError("实际问答追踪与冻结参数不一致")
                ident = row["case_id"]
                if ident in records:
                    with (directory / "previous-attempts.jsonl").open("a", encoding="utf-8") as history:
                        history.write(json.dumps(records[ident], ensure_ascii=False) + "\n")
                records[ident] = row
                temporary = target.with_suffix(".tmp")
                temporary.write_text("".join(json.dumps(records[c["case_id"]], ensure_ascii=False) + "\n"
                                             for c in cases if c["case_id"] in records), encoding="utf-8")
                temporary.replace(target)
                ok = sum(item["execution"] == "ok" for item in records.values())
                print(f"{ok}/{len(cases)} {ident} {row['execution']}", flush=True)
    finally:
        lock.unlink()
        counter = Counter(row["execution"] for row in records.values())
        manifest.update(ended_at=datetime.now(timezone.utc).isoformat(),
                        execution_counts=dict(counter), recorded_count=len(records))
        dump(directory / "manifest.json", manifest)
    return directory


def group_found(group, evidence, chunks):
    blocks = [item.get("block_id") for item in chunks if item.get("block_id")]
    for ident in group["any_of"]:
        target = evidence.get(ident, {}).get("locator", {}).get("block_id")
        if target and any(block == target or (
            block.startswith(target) and block[len(target)] in ":/#_-"
        ) for block in blocks):
            return True
    return False


def review_template(directory, structural=False):
    records = {row["case_id"]: row for row in jsonl(directory / "records.jsonl")}
    reviews = []
    for case in load(directory / "cases.json"):
        score = case.get("scoring_method", {})
        record = records.get(case["case_id"], {})
        trace = record.get("trace") or {}
        response = record.get("response") or {}
        review = {
            "case_id": case["case_id"], "reviewer": None, "reason": "",
            "behavior": {"correct": None},
            "points": [{"id": point["id"], "passed": None} for point in case.get("gold_answer_points", [])],
            "critical_errors": [{"index": i, "present": None}
                                for i, _ in enumerate(score.get("critical_errors", []))],
            "numeric_checks": [{"name": item["name"], "passed": None}
                               for item in score.get("numeric_checks", [])],
            "citations": [{"citation_id": item["citation_id"], "supported": None, "in_context": None}
                          for item in response.get("citations", [])],
            "citation_complete": {"complete": None},
        }
        for field, source in GROUPS.items():
            evidence = {item["evidence_id"]: item for item in case.get("gold_evidence", [])}
            review[field] = [{"id": group["id"], "found":
                              structural_group(group, evidence, trace.get(source, []))
                              if structural and record.get("execution") == "ok" else None}
                             for group in case.get("evidence_groups", [])]
        if structural and record.get("execution") == "ok":
            context_ids = {item["chunk_id"] for item in trace.get("context", [])}
            for check, citation in zip(review["citations"], response.get("citations", []), strict=True):
                check["in_context"] = citation.get("chunk_id") in context_ids
        reviews.append(review)
    return reviews


def metric(values):
    judged = [value for value in values if value is not None]
    return {"value": sum(judged) / len(judged) if judged else None, "n": len(judged),
            "pending": len(values) - len(judged), "total": len(values)}


def conjunction(values):
    if any(value is False for value in values):
        return False
    return None if any(value is None for value in values) else True


def rag_success(behavior, correct, behavior_correct, citations, complete):
    if behavior in {"refuse", "clarify", "refuse_insufficient_evidence", "ask_clarification"}:
        return conjunction([correct, behavior_correct])
    support = conjunction(citations) if citations else False
    return conjunction([correct, behavior_correct, support, complete])


def summarize(cases, reviews, records=None):
    results = {name: [] for name in ("answer_correctness", "behavior_correctness", "retrieval_recall",
                                    "context_recall", "citation_support", "citation_completeness", "rag_success")}
    by_id = {r["case_id"]: r for r in reviews}
    executed = {r["case_id"] for r in records or [] if r["execution"] == "ok"} if records is not None else None
    for case in cases:
        review = by_id[case["case_id"]]
        expected_behavior = case["expected_behavior"]
        required = {item["id"] for item in case.get("gold_answer_points", []) if item.get("required", True)}
        checks = [item["passed"] for item in review["points"] if item["id"] in required]
        checks += [None if item["present"] is None else not item["present"] for item in review["critical_errors"]]
        checks += [item["passed"] for item in review["numeric_checks"]]
        correct = conjunction(checks) if checks else None
        behavior = review["behavior"]["correct"]
        if executed is not None and case["case_id"] not in executed:
            correct, behavior = None, None
        citations = [item["supported"] if item["in_context"] is not False else False
                     for item in review["citations"]]
        answer_expected = BEHAVIORS.get(expected_behavior) == "answered"
        complete = review["citation_complete"]["complete"]
        results["answer_correctness"].append(correct)
        results["behavior_correctness"].append(behavior)
        for name, field in (("retrieval_recall", "retrieval_groups"), ("context_recall", "context_groups")):
            results[name].extend(item["found"] for item in review[field])
        results["citation_support"].extend(citations)
        if answer_expected:
            results["citation_completeness"].append(complete)
        success = rag_success(expected_behavior, correct, behavior, citations, complete)
        results["rag_success"].append(None if correct is None and behavior is None and not citations else success)
    return {"metrics": {name: metric(values) for name, values in results.items()},
            "primary_task_counts": dict(sorted(Counter(case["primary_task"] for case in cases).items()))}


def compare(left, right):
    return {key: {"left": item, "right": right["metrics"][key],
                  "delta": right["metrics"][key]["value"] - item["value"]
                  if item["value"] is not None and right["metrics"][key]["value"] is not None else None}
            for key, item in left["metrics"].items()}


def comparison_export(a, b=None):
    def side(directory):
        manifest = load(directory / "manifest.json")
        cases = load(directory / "cases.json")
        records = {r["case_id"]: r for r in jsonl(directory / "records.jsonl")}
        reviews = {r["case_id"]: r for r in load(directory / "reviews.json")}
        usage = Counter()
        usage_count = 0
        for record in records.values():
            if isinstance(record.get("usage"), dict):
                usage_count += 1
                usage.update({key: value for key, value in record["usage"].items()
                              if type(value) is int})
            rerank = ((record.get("trace") or {}).get("rerank") or {}).get("usage") or {}
            usage.update({f"rerank_{key}": value for key, value in rerank.items() if type(value) is int})
        summary = summarize(cases, list(reviews.values()), list(records.values()))
        info = {"manifest": manifest, "metrics": summary["metrics"], "usage": dict(usage),
                "usage_reported": usage_count,
                "elapsed_ms": round(sum(row["elapsed_ms"] for row in records.values()), 2)}
        return info, cases, records, reviews

    def details(case, records, reviews):
        ident = case["case_id"]
        record = records.get(ident)
        review = reviews[ident]
        metrics = summarize([case], [review], [record] if record else [])["metrics"]
        value = metrics["answer_correctness"]["value"]
        return {"correct": None if value is None else bool(value), "record": record, "review": review}

    left, cases, left_records, left_reviews = side(a)
    right = None
    if b is not None:
        right, right_cases, right_records, right_reviews = side(b)
        keys = ["case_sha256", "corpus_sha256"]
        lm, rm = left["manifest"], right["manifest"]
        if (any(lm.get(key) != rm.get(key) for key in keys)
                or lm.get("scoring_version", "v1") != rm.get("scoring_version", "v1")
                or lm.get("mode") != rm.get("mode")
                or [case["case_id"] for case in cases] != [case["case_id"] for case in right_cases]):
            raise ValueError("题集、语料、运行模式或评分版本不一致")
    rows = []
    changes = Counter()
    paired_a = paired_b = 0
    for case in cases:
        first = details(case, left_records, left_reviews)
        second = details(case, right_records, right_reviews) if right is not None else None
        x, y = first["correct"], second["correct"] if second else None
        if x is None or y is None:
            change = "pending"
        else:
            paired_a += int(x)
            paired_b += int(y)
            change = "unchanged" if x == y else "gain" if y else "regression"
        changes[change] += 1
        rows.append({"case_id": case["case_id"], "question": case["question"],
                     "primary_task": case["primary_task"], "change": change, "a": first, "b": second})
    paired = len(rows) - changes["pending"]
    return {"schema_version": 1, "a": left, "b": right, "cases": rows,
            "pairing": {"n": paired, "total": len(rows), "pending": changes["pending"],
                        "delta_percentage_points": (paired_b - paired_a) / paired * 100 if paired else None},
            "change_counts": dict(changes)}
