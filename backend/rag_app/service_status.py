import json
from datetime import datetime, timezone

from fastapi import APIRouter

from .answering import context_defaults, generation_policy, prompt_version
from .indexing import project_settings


def latest(paths):
    return max(paths, key=lambda path: path.stat().st_mtime, default=None)


def recorded(path, state, detail):
    if path is None:
        return None
    return {"status": state, "detail": detail,
            "at": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()}


def cloud_router(storage):
    router = APIRouter(prefix="/api/services")

    @router.get("/cloud")
    def cloud_status():
        settings = project_settings()
        root = storage.runtime
        embedding = latest((root / "embedding-cache").glob("*.json"))
        trace = None
        for candidate in sorted((root / "traces").glob("*.json"),
                                key=lambda path: path.stat().st_mtime, reverse=True):
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if data.get("raw_model_output") or data.get("usage"):
                trace = candidate
                break
        provider = latest(path for name in ("metrics.json", "submission-uncertain.json", "status.json")
                          for path in root.glob(f"documents/*/docmind/{name}"))
        if provider and provider.name == "status.json":
            try:
                status = str(json.loads(provider.read_text()).get("Data", {}).get("Status", "")).casefold()
            except (OSError, ValueError, AttributeError):
                status = ""
            result = "success" if status == "success" else "failed" if status in {"fail", "failed"} else "observed"
        else:
            result = "success" if provider and provider.name == "metrics.json" else "unknown"
        calls = [item for item in (
            recorded(embedding, "success", "最近保存的向量缓存"),
            recorded(trace, "observed", "最近记录到模型输出的问答"),
        ) if item]
        return {
            "bailian": {"configured": bool(settings.get("DASHSCOPE_API_KEY")),
                        "last_call": max(calls, key=lambda call: call["at"], default=None)},
            "docmind": {"configured": bool(settings.get("ALIBABA_CLOUD_ACCESS_KEY_ID")
                                           and settings.get("ALIBABA_CLOUD_ACCESS_KEY_SECRET")),
                        "last_call": recorded(provider, result, "最近落盘的 DocMind 记录")},
            "config": {"embedding_model": "text-embedding-v4", "chat_model": "qwen-plus",
                       "embedding_dim": 1024, **context_defaults(), "prompt_version": prompt_version(generation_policy()),
                       "generation_policy": generation_policy()},
        }

    return router
