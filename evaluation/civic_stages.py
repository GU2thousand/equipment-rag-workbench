"""Registered CivicKB comparisons. Each arm runs once per question."""

from datetime import date

from rag_app.core.models import Options

DAY = date(2026, 10, 1)
THRESHOLDS = (0.0, 0.10, 0.25, 0.40, 0.60)
COUNTS = {"dev": 80, "test": 160}
TEST_REFUSALS = 36


def _change(base: Options, **changes) -> Options:
    return Options(**(base.model_dump() | changes))


def stages(threshold: float) -> dict[str, Options]:
    if threshold not in THRESHOLDS:
        raise ValueError("threshold outside the development sweep")
    s0 = Options(
        strategy="window", understand=False, rewrite=False, mode="dense",
        rerank=False, selection="fixed", final_k=5, verify=False,
    )
    s1 = _change(s0, strategy="title")
    s2 = _change(s1, understand=True, rewrite=True, selection="priority")
    s3 = _change(s2, mode="hybrid", rerank=True, threshold=threshold, selection="coverage", final_k=6)
    return {"S0": s0, "S1": s1, "S2": s2, "S3": s3, "S4": _change(s3, verify=True)}


def development() -> dict[str, Options]:
    arms = stages(0.0)
    for strategy in ("row", "parent", "summary", "questions"):
        arms[f"S1_{strategy}"] = _change(arms["S1"], strategy=strategy)
    arms["S2_no_rewrite"] = _change(arms["S2"], rewrite=False)
    for stage in ("S3", "S4"):
        for mode in ("dense", "bm25"):
            arms[f"{stage}_{mode}"] = _change(arms[stage], mode=mode)
        arms[f"{stage}_no_rerank"] = _change(arms[stage], rerank=False)
        for threshold in THRESHOLDS[1:]:
            arms[f"{stage}_t{round(100 * threshold)}"] = _change(arms[stage], threshold=threshold)
    for k in (5, 6, 7):
        arms[f"S4_fixed{k}"] = _change(arms["S4"], selection="fixed", final_k=k)
    for strategy in ("dynamic", "priority"):
        arms[f"S4_{strategy}6"] = _change(arms["S4"], selection=strategy)
    return arms
