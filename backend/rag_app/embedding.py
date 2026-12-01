import hashlib
import json
import math
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx


class EmbeddingError(RuntimeError):
    pass


class Embedder:
    dimension = 1024
    model = "text-embedding-v4"

    def __init__(self, settings, cache: Path, post=httpx.post):
        self.key = settings.get("DASHSCOPE_API_KEY")
        self.base_url = (settings.get("BAILIAN_BASE_URL") or "").rstrip("/")
        self.cache = cache
        self.post = post
        if not self.key:
            raise EmbeddingError("缺少百炼 API Key")
        if not re.fullmatch(r"https://dashscope(?:-[a-z0-9-]+)?\.aliyuncs\.com/compatible-mode/v1", self.base_url):
            raise EmbeddingError("百炼 Base URL 无效")
        if (settings.get("EMBEDDING_MODEL") or self.model) != self.model or (
            settings.get("EMBEDDING_DIM") or str(self.dimension)
        ) != str(self.dimension):
            raise EmbeddingError("S12 需要 text-embedding-v4 和 1024 维配置")

    def validate(self, vector):
        if not isinstance(vector, list) or len(vector) != self.dimension:
            raise EmbeddingError("向量维度必须是 1024")
        if not all(type(value) in (float, int) and math.isfinite(value) for value in vector):
            raise EmbeddingError("向量含有非有限数值")
        if not any(vector):
            raise EmbeddingError("向量全为零")
        return vector

    def batch(self, texts):
        try:
            response = self.post(
                f"{self.base_url}/embeddings",
                headers={"Authorization": f"Bearer {self.key}"},
                json={"model": self.model, "input": texts, "dimensions": self.dimension,
                      "encoding_format": "float"}, timeout=45, follow_redirects=False,
            )
            if response.status_code != 200:
                raise EmbeddingError(f"百炼向量请求失败（HTTP {response.status_code}）")
            data = response.json()["data"]
            by_index = {}
            if not isinstance(data, list) or len(data) != len(texts):
                raise EmbeddingError("百炼返回的向量数量不匹配")
            for item in data:
                index = item["index"]
                if type(index) is not int or not 0 <= index < len(texts) or index in by_index:
                    raise EmbeddingError("百炼返回的向量编号无效")
                by_index[index] = self.validate(item["embedding"])
            return [by_index[index] for index in range(len(texts))]
        except (httpx.RequestError, ValueError, KeyError, TypeError, OverflowError):
            raise EmbeddingError("无法获取有效的百炼向量响应") from None

    def embed(self, texts):
        self.cache.mkdir(parents=True, exist_ok=True)
        vectors = {}
        missing = {}
        for text in dict.fromkeys(texts):
            payload = json.dumps([self.base_url, self.model, self.dimension, text], ensure_ascii=False)
            path = self.cache / (hashlib.sha256(payload.encode()).hexdigest() + ".json")
            if path.exists():
                try:
                    vectors[text] = self.validate(json.loads(path.read_text()))
                except (OSError, ValueError, EmbeddingError, OverflowError):
                    raise EmbeddingError("向量缓存损坏，请核对缓存文件") from None
            else:
                missing[text] = path
        pending = list(missing)
        for start in range(0, len(pending), 10):
            group = pending[start:start + 10]
            for text, vector in zip(group, self.batch(group), strict=True):
                vectors[text] = vector
                with NamedTemporaryFile(mode="w", dir=self.cache, delete=False) as file:
                    json.dump(vector, file)
                Path(file.name).replace(missing[text])
        return [vectors[text] for text in texts]
