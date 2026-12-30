import json
from datetime import date, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from .corpus_formats import RENDER, Guide
from .corpus_programs import PROGRAMS, Program
from .models import Document


def demo_calendar() -> dict[date, bool]:
    closed = {(1, 1), (9, 7), (10, 1), (10, 2), (10, 3)}
    extra = {(9, 12), (10, 4)}
    days = (date(2026, 1, 1) + timedelta(days=i) for i in range(365))
    return {
        d: (d.month, d.day) in extra
        or (d.weekday() < 5 and (d.month, d.day) not in closed)
        for d in days
    }


def _scope(service: Program, district: int) -> tuple[str, str]:
    region = ("云溪区", "石桥区", "杉浦县")[district]
    applicant = service.applicant
    if district == 2:
        if service.scope == "市级":
            region = "市级"
        elif service.scope in ("分群", "并行"):
            region = "石桥区"
            if service.scope == "分群":
                applicant = {
                    "个人": "家庭",
                    "家庭": "个人",
                    "企业": "个体工商户",
                    "个体工商户": "企业",
                }[applicant]
    return region, applicant


def _formats(number: int) -> tuple[str, ...]:
    other = [
        "xlsx",
        "csv",
        "docx" if number % 2 else "html",
        "pptx" if number % 2 or number % 14 == 0 else "html",
    ]
    rotation = number % 4
    a, b, c, d = other[rotation:] + other[:rotation]
    return a, "pdf", b, "pptx", c, d


def _render(
    number: int, program: Program, index: int, extension: str
) -> tuple[Document, bytes]:
    district, revised = divmod(index, 2)
    serial = 3 * (number - 1) + district + 1
    family = f"LC{serial:03}"
    version = f"v{1 + revised}"
    identity = f"{family}-{version}"
    region, applicant = _scope(program, district)
    restricted = district == 2 and program.scope == "内部"
    retired = district == 2 and program.scope == "退市"
    effective = date(2025, 7, 1) if revised else date(2024, 1, 1)
    end = date(2026, 3, 31) if retired else None
    if not revised:
        end = date(2025, 6, 30)
    doc_number = f"岚服〔{effective.year}〕{serial}号"
    title = f"{region}{program.name}办理指南"
    imprint = f"岚川市虚构政策  {doc_number}  适用对象：{applicant}  {effective}起施行"
    t = program.terms[index]
    lines = [
        f"首次申请须提交{t.material}。受理后{t.days}个工作日办结，受理日不计入。",
        f"办理流程为提交{t.material}、核对受理条件、领取回执。",
    ]
    if program.name.endswith(("补贴", "资助", "奖励", "改造")):
        rate = 15 + 5 * ((serial + revised) % 7)
        limit = 900 + 100 * ((serial * 3 + revised) % 26)
        lines.append(
            f"补贴按核定费用的{rate}%计算，最高{limit}元，按四舍五入保留两位小数。"
        )
    data = RENDER[extension](Guide(title, imprint, t, tuple(lines)))
    filename = f"{identity}.{extension}"
    doc = Document(
        document_id=identity,
        document_family_id=family,
        document_number=doc_number,
        document_version=version,
        source_hash=sha256(data).hexdigest(),
        title=title,
        filename=filename,
        source_reference=f"synthetic://lanchuan/{filename}",
        region=region,
        service_item=program.name,
        applicable_object=applicant,
        effective_from=effective,
        effective_to=end,
        status="DEPRECATED" if not revised else "EXPIRED" if retired else "ACTIVE",
        supersedes=f"{family}-v1" if revised else None,
        aliases=(program.alias, f"{region}{program.alias}细则"),
        publisher=f"虚构岚川市{region}便民中心",
        published_on=effective - timedelta(days=15) if revised else effective,
        acquired_on=date(2026, 10, 1),
        license="CivicKB 原创合成样本，允许公开复用。仅供测试。",
        synthetic=True,
        visibility="restricted" if restricted else "public",
        roles=("staff",) if restricted else (),
        departments=("便民中心",) if restricted else (),
    )
    return doc, data


def _write(target: Path, data: bytes) -> None:
    if target.is_symlink():
        raise ValueError("refusing a symlink in the corpus directory")
    if target.exists() and target.read_bytes() == data:
        return
    with NamedTemporaryFile(dir=target.parent, delete=False) as part:
        part.write(data)
    Path(part.name).replace(target)


def build_corpus(directory: Path) -> tuple[Document, ...]:
    directory.mkdir(exist_ok=True, parents=True)
    documents = []
    for number, program in enumerate(PROGRAMS, 1):
        for index, extension in enumerate(_formats(number)):
            document, data = _render(number, program, index, extension)
            _write(directory / document.filename, data)
            documents.append(document)
    manifest = [doc.model_dump(mode="json") for doc in documents]
    _write(
        directory / "manifest.json",
        (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode(),
    )
    return tuple(documents)
