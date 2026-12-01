import hashlib
import json
import re
from pathlib import Path
from time import monotonic, sleep

from alibabacloud_docmind_api20220711 import models
from alibabacloud_docmind_api20220711.client import Client
from alibabacloud_tea_openapi.models import Config
from alibabacloud_tea_util.models import RuntimeOptions

OPTIONS = {
    "output_format": ["markdown", "visualLayoutInfo"],
    "llm_enhancement": False,
    "formula_enhancement": False,
    "output_html_table": False,
}
ENDPOINT = "docmind-api.cn-hangzhou.aliyuncs.com"


class ProviderError(RuntimeError):
    pass


class PollTimeout(ProviderError):
    pass


def write_json(path: Path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


class AlibabaDocMind:
    def __init__(self, sdk, filename):
        self.sdk = sdk
        self.filename = filename
        self.runtime = RuntimeOptions(autoretry=False, connect_timeout=10000, read_timeout=60000)

    @staticmethod
    def _body(response):
        return response.body.to_map() if response.body else {}

    def submit(self, source):
        with source.open("rb") as file:
            request = models.SubmitDocParserJobAdvanceRequest(
                file_name=self.filename, file_url_object=file, **OPTIONS,
            )
            return self._body(self.sdk.submit_doc_parser_job_advance(request, self.runtime))

    def status(self, job_id):
        request = models.QueryDocParserStatusRequest(id=job_id)
        return self._body(self.sdk.query_doc_parser_status_with_options(request, self.runtime))

    def result(self, job_id, offset, size):
        request = models.GetDocParserResultRequest(id=job_id, layout_num=offset, layout_step_size=size)
        return self._body(self.sdk.get_doc_parser_result_with_options(request, self.runtime))


class DocMindClient:
    def __init__(self, sdk, directory, *, interval=5, timeout=600, secrets=()):
        self.sdk = sdk
        self.directory = directory
        self.interval = interval
        self.timeout = timeout
        self.secrets = secrets

    @classmethod
    def from_settings(cls, settings, directory, filename=""):
        key_id = settings.get("ALIBABA_CLOUD_ACCESS_KEY_ID")
        secret = settings.get("ALIBABA_CLOUD_ACCESS_KEY_SECRET")
        if not key_id or not secret:
            raise ProviderError("缺少 DocMind 凭证：需要 RAM 用户 AccessKey，这不是百炼 Key")
        endpoint = settings.get("DOCMIND_ENDPOINT") or ENDPOINT
        if endpoint != ENDPOINT:
            raise ProviderError("DocMind 接入地址与课程配置不一致")
        sdk = Client(Config(access_key_id=key_id, access_key_secret=secret,
                            endpoint=endpoint, region_id="cn-hangzhou", protocol="https"))
        return cls(AlibabaDocMind(sdk, filename), directory, secrets=(key_id, secret))

    def _code(self, value):
        code = str(value or "")
        if any(secret and secret in code for secret in self.secrets):
            return "ProviderError"
        return code if re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", code) else "ProviderError"

    def _data(self, body):
        code = body.get("Code")
        if code is not None and str(code).casefold() not in {"200", "success", "ok"}:
            raise ProviderError(f"DocMind 请求失败（{self._code(code)}）")
        data = body.get("Data")
        if not isinstance(data, dict):
            raise ProviderError("DocMind 响应缺少数据")
        return data

    def submit(self, source, sha256):
        self.directory.mkdir(parents=True, exist_ok=True)
        job_file = self.directory / "job.json"
        uncertain = self.directory / "submission-uncertain.json"
        if job_file.exists():
            job = json.loads(job_file.read_text(encoding="utf-8"))
            if job["sha256"] == sha256 and job["options"] == OPTIONS:
                return job["job_id"]
        if uncertain.exists():
            raise ProviderError("DocMind 上次提交结果不确定，请先核对云端任务，避免重复计费")

        marker = {"sha256": sha256, "options": OPTIONS, "state": "submitting"}
        write_json(uncertain, marker)
        try:
            body = self.sdk.submit(source)
            data = body.get("Data") or {}
            job_id = data.get("Id")
            if not isinstance(job_id, str) or not job_id.strip():
                raise ProviderError(self._code(body.get("Code")))
            write_json(job_file, {"job_id": job_id, "sha256": sha256, "options": OPTIONS})
        except Exception as error:
            code = self._code(getattr(error, "code", None) or (
                str(error) if isinstance(error, ProviderError) else type(error).__name__
            ))
            write_json(uncertain, {**marker, "state": "uncertain", "error_code": code})
            raise ProviderError(f"DocMind 提交结果不确定（{code}），请先核对云端任务") from None
        uncertain.unlink()
        return job_id

    def _call(self, operation, *args):
        try:
            return operation(*args)
        except Exception as error:
            code = self._code(getattr(error, "code", None) or type(error).__name__)
            raise ProviderError(f"DocMind 请求失败（{code}）") from None

    def poll(self, job_id):
        deadline = monotonic() + self.timeout
        while True:
            body = self._call(self.sdk.status, job_id)
            write_json(self.directory / "status.json", body)
            status = str(self._data(body).get("Status") or "").strip().casefold()
            if status == "success":
                return
            if status in {"fail", "failed"}:
                raise ProviderError("DocMind 解析失败")
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise PollTimeout("DocMind 查询超时，可点击「恢复查询」继续")
            sleep(min(self.interval, remaining))

    def download(self, job_id):
        offset = 0
        part = 0
        layouts = []
        previous_digest = None
        while True:
            body = self._call(self.sdk.result, job_id, offset, 100)
            write_json(self.directory / f"result-part-{part}.json", body)
            data = self._data(body)
            page = data.get("layouts", data.get("Layouts"))
            if not isinstance(page, list) or not all(isinstance(item, dict) for item in page):
                raise ProviderError("DocMind 结果缺少有效的布局块")
            digest = hashlib.sha256(json.dumps(page, sort_keys=True).encode()).hexdigest()
            if len(page) > 100 or (len(page) == 100 and digest == previous_digest):
                raise ProviderError("DocMind 返回了异常分页")
            layouts.extend(page)
            if len(page) < 100:
                break
            previous_digest = digest
            offset += len(page)
            part += 1
        if not layouts:
            raise ProviderError("DocMind 解析结果为空")
        write_json(self.directory / "layouts.json", layouts)
        return layouts

    def parse(self, source, sha256):
        job_id = self.submit(source, sha256)
        self.poll(job_id)
        return self.download(job_id)
