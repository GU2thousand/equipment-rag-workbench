import hashlib
import json
import os
import re
from pathlib import Path
from typing import Literal
from time import monotonic

from dotenv import dotenv_values
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .hybrid import RRF_CONSTANT, search_lanes
from .rerank import Reranker, RerankError
from .embedding import Embedder, EmbeddingError
from .vectorstore import VectorStore, VectorStoreError


def project_settings():
    return dotenv_values(Path(__file__).resolve().parents[2] / ".env", interpolate=False)


def chunk_blocks(blocks, window=600, overlap=100):
    if not 0 <= overlap < window:
        raise ValueError("切块窗口必须大于重叠长度")
    chunks = []
    for block in blocks:
        text = block["text"]
        if not text.strip():
            continue
        start = 0
        while start < len(text):
            end = min(start + window, len(text))
            char_range = [start, end]
            identity = json.dumps([block["doc_id"], block["block_id"], char_range])
            chunks.append({"chunk_id": hashlib.sha256(identity.encode()).hexdigest(),
                           "doc_id": block["doc_id"], "block_id": block["block_id"],
                           "char_range": char_range, "locator": block["locator"],
                           "text": text[start:end]})
            if end == len(text):
                break
            start = end - overlap
    return chunks


def write_index(chunks, embedder, vectorstore_factory):
    if not chunks:
        raise EmbeddingError("文档没有可入库的文本片段")
    vectors = embedder.embed([chunk["text"] for chunk in chunks])
    if len(vectors) != len(chunks):
        raise EmbeddingError("向量数量与片段数不一致")
    for vector in vectors:
        embedder.validate(vector)
    store = vectorstore_factory()
    try:
        store.write(chunks, vectors)
    finally:
        store.close()


class RetrieveRequest(BaseModel):
    question: str
    top_k: int = Field(default=10, ge=1, le=50)
    doc_ids: list[str] | None = None
    mode: Literal["dense", "bm25", "hybrid"] | None = None
    rerank: bool | None = None


def retrieval_profile(mode=None, rerank=None):
    mode = mode or os.getenv("RETRIEVAL_MODE", "dense")
    rerank = os.getenv("RERANK_ENABLED") == "1" if rerank is None else rerank
    if mode not in {"dense", "bm25", "hybrid"}:
        raise HTTPException(400, "不支持的检索模式")
    if rerank and mode != "hybrid":
        raise HTTPException(400, "重排需要 hybrid 检索模式")
    return {"mode": mode, "rerank": rerank, "rrf_k": RRF_CONSTANT,
            "bm25_k1": 1.2, "bm25_b": 0.75}


def explicit_source(question):
    mentions = list(re.finditer(r"(?<![A-Za-z0-9])D[0-9]{2}(?![A-Za-z0-9])", question, re.I))
    codes = {match.group().upper() for match in mentions}
    if len(codes) != 1:
        return None
    locations = set()
    for match in mentions:
        location = re.match(r"\s*(?:[-—·：:]\s*)?第\s*([1-9][0-9]{0,3})\s*(张幻灯片|张|页)", question[match.end():])
        if location:
            number, unit = location.groups()
            locations.add(("page_number" if unit == "页" else "slide", int(number)))
    if len(locations) > 1:
        return None
    return {"document": codes.pop(), "locator": dict(locations)}


def retrieve_candidates(storage, embedding_factory, vectorstore_factory, question, top_k, doc_ids=None,
                        mode=None, rerank=None):
    question = question.strip()
    if not question:
        raise HTTPException(400, "问题不能为空")
    started = monotonic()
    profile = retrieval_profile(mode, rerank)
    ranker = None
    if profile["rerank"]:
        try:
            ranker = Reranker(project_settings())
        except RerankError as error:
            raise HTTPException(503, str(error)) from None
    source_mode = os.getenv("SOURCE_SCOPED_RETRIEVAL")
    scope = explicit_source(question) if source_mode in {"1", "prefer"} else None
    prefer = scope is not None and source_mode == "prefer"
    with storage.connect() as connection:
        documents = {row["doc_id"]: row["filename"] for row in connection.execute(
            "SELECT doc_id, filename FROM documents WHERE status = 'ready'"
        )}
    ready = list(documents)
    if doc_ids is not None:
        allowed = set(doc_ids)
        ready = [ident for ident in ready if ident in allowed]
    scoped_ids = ready if scope is None else [
        ident for ident in ready if re.match(rf"{scope['document']}(?![A-Za-z0-9])", documents[ident], re.I)
    ]
    candidates = []
    if scoped_ids or (prefer and ready):
        try:
            store = vectorstore_factory()
            try:
                if store.has_collection():
                    if profile["mode"] in {"bm25", "hybrid"}:
                        store.require_sparse()
                    locator = scope["locator"] if scope else {}
                    mode = profile["mode"]
                    vector = embedding_factory().embed([question])[0] if prefer and mode != "bm25" else None
                    if scoped_ids:
                        candidates = search_lanes(mode, question, min(top_k, 2) if prefer else top_k, scoped_ids,
                                                  store, embedding_factory, locator=locator, vector=vector)
                    if scope:
                        candidates = [row for row in candidates if row["doc_id"] in scoped_ids and
                                      all(row["locator"].get(key) == value for key, value in locator.items())]
                    if prefer:
                        primary_ids = {row["chunk_id"] for row in candidates}
                        candidates = [{**row, "requested_source": True} for row in candidates]
                        general = search_lanes(mode, question, top_k, ready, store, embedding_factory, vector=vector)
                        for row in general:
                            if row["chunk_id"] not in primary_ids:
                                matches = row["doc_id"] in scoped_ids and all(
                                    row["locator"].get(key) == value for key, value in locator.items()
                                )
                                candidates.append({**row, "requested_source": matches})
                        candidates = candidates[:top_k]
                elif profile["mode"] in {"bm25", "hybrid"}:
                    raise VectorStoreError("BM25 集合不存在，请先重建 R1 索引")
            finally:
                store.close()
        except (EmbeddingError, VectorStoreError) as error:
            raise HTTPException(503, str(error)) from None
        except Exception:
            raise HTTPException(503, "向量检索服务暂不可用") from None
    rerank_trace = None
    if ranker is not None and candidates:
        before = [{"chunk_id": row["chunk_id"], "score": row["score"]} for row in candidates]
        rank_started = monotonic()
        try:
            candidates, usage = ranker.rank(question, candidates)
        except RerankError as error:
            raise HTTPException(503, str(error)) from None
        rerank_trace = {"before": before, "after": [
            {"chunk_id": row["chunk_id"], "score": row["rerank_score"]} for row in candidates
        ], "usage": usage, "elapsed_ms": round((monotonic() - rank_started) * 1000, 2)}
    return {"candidates": candidates, "elapsed_ms": round((monotonic() - started) * 1000, 2),
            "retrieval_profile": profile, "rerank": rerank_trace, "source_scope": scope,
            "source_priority": prefer}


def retrieval_router(storage, embedding_factory, vectorstore_factory):
    router = APIRouter(prefix="/api")

    @router.post("/retrieve")
    def retrieve(request: RetrieveRequest):
        return retrieve_candidates(storage, embedding_factory, vectorstore_factory,
                                   request.question, request.top_k, request.doc_ids, request.mode, request.rerank)

    @router.get("/services/retrieval")
    def retrieval_status():
        settings = project_settings()
        try:
            Reranker(settings)
            configured = True
        except RerankError:
            configured = False
        return {"profile": retrieval_profile(), "rerank_configured": configured,
                "source_scoped": os.getenv("SOURCE_SCOPED_RETRIEVAL") == "1",
                "source_priority": os.getenv("SOURCE_SCOPED_RETRIEVAL") == "prefer",
                "collection": os.getenv("MILVUS_COLLECTION") or settings.get("MILVUS_COLLECTION") or "rag_chunks_v1"}

    @router.get("/services/milvus")
    def milvus_status():
        try:
            store = vectorstore_factory()
            try:
                return store.status()
            finally:
                store.close()
        except VectorStoreError as error:
            raise HTTPException(503, detail={"reachable": True, "collection_exists": True,
                                            "count": None, "message": str(error)}) from None
        except Exception:
            raise HTTPException(503, detail={"reachable": False, "collection_exists": None,
                                            "count": None, "message": "Milvus 检查失败"}) from None

    return router


def default_embedding(storage):
    return Embedder(project_settings(), storage.runtime / "embedding-cache")


def default_vectorstore():
    return VectorStore(project_settings())
