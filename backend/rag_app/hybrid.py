RRF_CONSTANT = 60


def reciprocal_rank_fusion(dense, bm25, top_k):
    merged = {}
    for name, rows in (("dense", dense), ("bm25", bm25)):
        seen = set()
        for rank, row in enumerate(rows, 1):
            ident = row["chunk_id"]
            if ident in seen:
                raise ValueError(f"{name} 路返回重复片段")
            seen.add(ident)
            item = merged.setdefault(ident, {**row, "score": 0.0, "lanes": {}})
            item["score"] += 1 / (RRF_CONSTANT + rank)
            item["lanes"][name] = {"rank": rank, "score": row["score"]}
    return sorted(merged.values(), key=lambda row: (-row["score"], row["chunk_id"]))[:top_k]


def search_lanes(mode, question, top_k, doc_ids, store, embedding_factory, *, locator=None, vector=None):
    dense = bm25 = []
    options = {"locator": locator} if locator else {}
    if mode in {"dense", "hybrid"}:
        if vector is None:
            vector, = embedding_factory().embed([question])
        dense = store.search(vector, top_k, doc_ids, **options)
    if mode in {"bm25", "hybrid"}:
        bm25 = store.search_bm25(question, top_k, doc_ids, **options)
    if mode == "hybrid":
        return reciprocal_rank_fusion(dense, bm25, top_k)
    return [{**row, "lanes": {mode: {"rank": rank, "score": row["score"]}}}
            for rank, row in enumerate(dense if mode == "dense" else bm25, 1)]
