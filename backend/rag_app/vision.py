"""Build searchable chunks while retaining the original image locator."""

from base64 import b64encode
from hashlib import sha256

from .llm import ChatModel, ModelError


def transcript_chunk(doc_id, block_id, locator, transcript):
    text = transcript.strip()
    if not text or len(text.encode("utf-8")) > 4096:
        raise ValueError("视觉转写正文为空或超过索引字段上限")
    fingerprint = sha256("\0".join((doc_id, block_id, "vision_transcript", text)).encode()).hexdigest()
    return {
        "chunk_id": fingerprint,
        "doc_id": doc_id,
        "block_id": block_id,
        "locator": locator,
        "text": text,
        "metadata": {"source_kind": "vision_transcript", "unverified": True},
    }


class VisionModel(ChatModel):
    name = "qwen3-vl-plus"

    def payload(self, messages):
        return {"model": self.name, "messages": messages, "temperature": 0, "max_tokens": 2048}

    def transcribe(self, image_bytes, mime_type):
        encoded = b64encode(image_bytes).decode("ascii")
        content = [
            {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{encoded}"}},
            {"type": "text", "text": "用中文转写这张图中清晰可见的关系。描述箭头的起点和终点、"
             "坐标轴名称单位及标注端点、上下对应关系。横向摆放不代表先后顺序。"
             "只写图形关系，不抄整页正文。保留可辨认的原标签，分行写，最多650个汉字。"
             "看不清的地方明确标注，不补猜。"},
        ]
        text, finish, usage = self.complete([{"role": "user", "content": content}])
        if finish == "length":
            raise ModelError("百炼视觉转写达到输出上限（finish_reason=length）")
        if finish != "stop":
            raise ModelError(f"百炼视觉转写未正常结束（finish_reason={finish}）")
        if not isinstance(text, str) or not text.strip():
            raise ModelError("百炼视觉转写正文为空")
        return text.strip(), usage
