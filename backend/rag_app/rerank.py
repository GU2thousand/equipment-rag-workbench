import math
import re

import httpx


class RerankError(RuntimeError):
    pass


class Reranker:
    def __init__(self, settings, post=httpx.post):
        self.url = settings.get("RERANK_URL") or ""
        self.key = settings.get("DASHSCOPE_API_KEY")
        self.model = settings.get("RERANK_MODEL") or "gte-rerank-v2"
        self.post = post
        if not self.url:
            raise RerankError("重排未配置：缺少 RERANK_URL")
        if not re.fullmatch(
            r"https://(?:dashscope(?:-[a-z0-9-]+)?\.aliyuncs\.com|[a-z0-9-]+(?:\.[a-z0-9-]+)*\.maas\.aliyuncs\.com)/api/v1/services/rerank/text-rerank(?:/text-rerank)?",
            self.url,
        ):
            raise RerankError("RERANK_URL 必须为阿里云原生重排地址")
        if not self.key or self.model != "gte-rerank-v2":
            raise RerankError("重排需要百炼 API Key 和 gte-rerank-v2")

    def rank(self, question, candidates):
        try:
            response = self.post(
                self.url, timeout=45, follow_redirects=False,
                headers={"Authorization": f"Bearer {self.key}"},
                json={"model": self.model, "input": {"query": question,
                      "documents": [item["text"] for item in candidates]},
                      "parameters": {"top_n": len(candidates), "return_documents": False}},
            )
            if response.status_code != 200:
                raise RerankError(f"百炼重排请求失败（HTTP {response.status_code}）")
            body = response.json()
            results = {}
            for item in body["output"]["results"]:
                index, score = item["index"], item["relevance_score"]
                if (type(index) is not int or not 0 <= index < len(candidates) or index in results
                        or type(score) not in (int, float) or not math.isfinite(score) or not 0 <= score <= 1):
                    raise RerankError("百炼重排返回了无效序号或分数")
                results[index] = score
            if len(results) != len(candidates):
                raise RerankError("百炼重排返回的候选数量不匹配")
            ordered = sorted(results, key=lambda index: (-results[index], index))
            return [{**candidates[index], "rerank_score": results[index],
                     "pre_rerank_rank": index + 1, "rerank_rank": rank}
                    for rank, index in enumerate(ordered, 1)], body.get("usage")
        except (httpx.RequestError, ValueError, KeyError, TypeError, OverflowError):
            raise RerankError("无法获取有效的百炼重排响应") from None
