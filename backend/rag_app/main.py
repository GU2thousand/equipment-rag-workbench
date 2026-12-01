from pathlib import Path

from fastapi import FastAPI


from .answering import answering_router
from .llm import ChatModel
from .documents import document_router
from .indexing import default_embedding, default_vectorstore, project_settings, retrieval_router, retrieve_candidates
from .service_status import cloud_router
from .storage import DocumentStorage


def create_app(runtime_path: Path | None = None, *, docmind_settings=None, embedding_factory=None, vectorstore_factory=None,
               model_factory=None, answer_retriever=None) -> FastAPI:
    app = FastAPI()

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {
            "status": "ok",
            "service": "rag-backend",
            "verification": "process_only",
        }

    runtime = runtime_path if runtime_path is not None else Path(__file__).resolve().parents[2] / "runtime"
    storage = DocumentStorage(runtime)
    if embedding_factory is None:
        def embedding_factory():
            return default_embedding(storage)
    if vectorstore_factory is None:
        vectorstore_factory = default_vectorstore
    app.include_router(document_router(storage, docmind_settings=docmind_settings,
                                       embedding_factory=embedding_factory,
                                       vectorstore_factory=vectorstore_factory))
    app.include_router(retrieval_router(storage, embedding_factory, vectorstore_factory))
    if model_factory is None:
        def model_factory():
            return ChatModel(project_settings())
    if answer_retriever is None:
        def answer_retriever(question, top_k):
            return retrieve_candidates(storage, embedding_factory, vectorstore_factory,
                                       question, top_k)
    app.include_router(answering_router(storage, answer_retriever, model_factory))
    app.include_router(cloud_router(storage))
    return app


app = create_app()
