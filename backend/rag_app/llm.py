import json
import re

import httpx


class ModelError(RuntimeError):
    pass


class ChatModel:
    name = "qwen-plus"

    def __init__(self, settings):
        self.key = settings.get("DASHSCOPE_API_KEY")
        base = (settings.get("BAILIAN_BASE_URL") or "").rstrip("/")
        if not self.key:
            raise ModelError("缺少百炼 API Key")
        if not re.fullmatch(r"https://dashscope(?:-[a-z0-9-]+)?\.aliyuncs\.com/compatible-mode/v1", base):
            raise ModelError("百炼 Base URL 无效")
        self.url = f"{base}/chat/completions"

    def payload(self, messages):
        return {"model": self.name, "messages": messages, "temperature": 0,
                "enable_thinking": False, "max_tokens": 2048,
                "response_format": {"type": "json_object"}}

    def complete(self, messages):
        try:
            response = httpx.post(self.url, json=self.payload(messages), timeout=60,
                                  headers={"Authorization": f"Bearer {self.key}"})
            if response.status_code != 200:
                raise ModelError(f"百炼问答请求失败（HTTP {response.status_code}）")
            data = response.json()
            choice = data["choices"][0]
            return choice["message"]["content"], choice["finish_reason"], data.get("usage")
        except (httpx.RequestError, ValueError, TypeError, KeyError, IndexError):
            raise ModelError("无法读取百炼问答响应") from None

    def stream(self, messages):
        payload = {**self.payload(messages), "stream": True, "stream_options": {"include_usage": True}}
        try:
            with httpx.stream("POST", self.url, json=payload, timeout=60,
                              headers={"Authorization": f"Bearer {self.key}"}) as response:
                if response.status_code != 200:
                    raise ModelError(f"百炼流式请求失败（HTTP {response.status_code}）")
                for line in response.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        yield "done", None
                        return
                    packet = json.loads(data)
                    if packet.get("error"):
                        raise ModelError("百炼流式请求返回错误")
                    for choice in packet.get("choices", []):
                        content = choice.get("delta", {}).get("content")
                        if content:
                            yield "delta", content
                        if choice.get("finish_reason") is not None:
                            yield "finish", choice["finish_reason"]
                    if packet.get("usage") is not None:
                        yield "usage", packet["usage"]
        except (httpx.RequestError, ValueError, TypeError, AttributeError):
            raise ModelError("无法读取百炼流式响应") from None
