import csv
import hashlib
import json
import shutil
from pathlib import Path
from time import monotonic

from dotenv import dotenv_values
from fastapi import APIRouter, BackgroundTasks, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response

from .docmind import DocMindClient, PollTimeout, ProviderError, write_json
from .embedding import EmbeddingError
from .indexing import chunk_blocks, write_index
from .vectorstore import VectorStoreError
from .parsers.csv_parser import parse_csv
from .parsers.docmind_parser import normalize_layouts
from .source_audit import align, audit_source
from .storage import DocumentStorage

FORMATS = {"pdf", "docx", "xlsx", "pptx", "png", "jpg", "jpeg", "html", "md", "txt", "csv"}


def document_router(storage: DocumentStorage, *, docmind_settings=None, embedding_factory=None, vectorstore_factory=None) -> APIRouter:
    router = APIRouter(prefix="/api/documents")

    def find(connection, doc_id):
        row = connection.execute("SELECT * FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "文档不存在")
        return row

    @router.post("", status_code=201)
    def upload(file: UploadFile):
        filename = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
        extension = Path(filename).suffix.lower().lstrip(".")
        if extension not in FORMATS:
            raise HTTPException(415, "不支持的文件类型")
        digest = hashlib.file_digest(file.file, "sha256").hexdigest()
        size = file.file.tell()
        if not size:
            raise HTTPException(400, "文件为空")
        file.file.seek(0)
        doc_id = digest[:12]
        metadata = {"doc_id": doc_id, "filename": filename, "format": extension,
                    "status": "uploaded", "sha256": digest, "bytes": size}
        with storage.connect(write=True) as connection:
            existing = connection.execute(
                "SELECT doc_id, sha256 FROM documents WHERE doc_id = ?", (doc_id,)
            ).fetchone()
            if existing:
                message = "文件已存在" if existing["sha256"] == digest else "文档编号冲突"
                raise HTTPException(409, {"message": message, "doc_id": existing["doc_id"]})
            directory = storage.directory(doc_id)
            directory.mkdir(parents=True, exist_ok=True)
            try:
                with (directory / f"source.{extension}").open("wb") as target:
                    shutil.copyfileobj(file.file, target)
                connection.execute("""
                    INSERT INTO documents (doc_id, filename, format, status, sha256, bytes)
                    VALUES (:doc_id, :filename, :format, :status, :sha256, :bytes)
                """, metadata)
                connection.commit()
            except Exception:
                shutil.rmtree(directory)
                raise
        return metadata

    @router.get("")
    def list_documents():
        with storage.connect() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT * FROM documents ORDER BY rowid DESC"
            )]

    def update_parse(doc_id, status, stage=None, error=None, block_count=0):
        with storage.connect(write=True) as connection:
            connection.execute("""
                UPDATE documents SET status = ?, stage = ?, error = ?, block_count = ?
                WHERE doc_id = ?
            """, (status, stage, error, block_count, doc_id))

    def parse_docmind(row):
        doc_id = row["doc_id"]
        directory = storage.directory(doc_id)
        started = monotonic()
        try:
            settings = docmind_settings
            if settings is None:
                env_path = Path(__file__).resolve().parents[2] / ".env"
                settings = dotenv_values(env_path, interpolate=False, verbose=False)
            provider = DocMindClient.from_settings(settings, directory / "docmind", row["filename"])
            layouts = provider.parse(directory / f"source.{row['format']}", row["sha256"])
            blocks = normalize_layouts(layouts, doc_id, row["format"], row["sha256"])
            write_json(directory / "blocks.json", blocks)
            write_json(directory / "docmind/metrics.json", {
                "status": "parsed", "block_count": len(blocks),
                "elapsed_seconds": round(monotonic() - started, 2),
            })
        except PollTimeout as error:
            update_parse(doc_id, "parsing", "poll_timeout", str(error))
        except ProviderError as error:
            update_parse(doc_id, "failed", "parsing", str(error))
        except Exception:
            update_parse(doc_id, "failed", "parsing", "无法读取、处理或保存 DocMind 解析结果")
        else:
            update_parse(doc_id, "parsed", block_count=len(blocks))

    @router.post("/{doc_id}/parse", status_code=202)
    def parse(doc_id: str, tasks: BackgroundTasks):
        with storage.connect(write=True) as connection:
            row = find(connection, doc_id)
            if row["status"] in {"indexing", "ready"} or (
                row["status"] == "parsing" and row["stage"] != "poll_timeout"
            ):
                raise HTTPException(409, "当前状态无法解析")
            if row["status"] == "parsed" or (row["status"] == "failed" and row["stage"] == "index"):
                return {"accepted": True}
            connection.execute("""
                UPDATE documents SET status = 'parsing', stage = 'parsing', error = NULL
                WHERE doc_id = ?
            """, (doc_id,))

        if row["format"] != "csv":
            tasks.add_task(parse_docmind, row)
            return {"accepted": True}

        directory = storage.directory(doc_id)
        try:
            blocks = parse_csv(directory / "source.csv", doc_id, row["filename"], row["sha256"])
            write_json(directory / "blocks.json", blocks)
        except (OSError, ValueError, csv.Error) as error:
            message = str(error) if isinstance(error, (ValueError, csv.Error)) else "无法读取或保存解析文件"
            update_parse(doc_id, "failed", "parsing", message)
            raise HTTPException(422, message) from error

        update_parse(doc_id, "parsed", block_count=len(blocks))
        return {"accepted": True}

    def load_audit(doc_id):
        with storage.connect() as connection:
            row = find(connection, doc_id)
        if row["status"] not in {"parsed", "indexing", "ready"} and not (
            row["status"] == "failed" and row["stage"] == "index"
        ):
            raise HTTPException(409, "文档尚未解析")
        directory = storage.directory(doc_id)
        try:
            primary = json.loads((directory / "blocks.json").read_text(encoding="utf-8"))
            native = audit_source(directory / f"source.{row['format']}")
            if row["format"] != "csv" and (directory / "docmind/layouts.json").is_file():
                layouts = json.loads((directory / "docmind/layouts.json").read_text(encoding="utf-8"))
                primary = normalize_layouts(layouts, doc_id, row["format"], row["sha256"])
        except Exception:
            raise HTTPException(422, "无法核对原文件或解析结果") from None

        comparison = align(primary, native["blocks"])
        for match in comparison["rows"]:
            index = match["primary_index"]
            item = primary[index]
            if row["format"] == "csv":
                item.setdefault("raw_ref", {"file": "source.csv", "row": item["locator"]["row"]})
            elif row["format"] != "pdf" and match["status"] == "matched":
                origin = native["blocks"][match["native_indices"][0]]
                item["locator"] = {**item["locator"], **origin["locator"]}
            elif row["format"] != "pdf":
                item["locator"]["precision"] = "block"
        return {"primary_blocks": primary, "native_blocks": native["blocks"],
                "notes": native["notes"], "alignment": comparison}

    @router.get("/{doc_id}/blocks")
    def read_blocks(doc_id: str):
        return load_audit(doc_id)["primary_blocks"]

    @router.get("/{doc_id}/audit")
    def read_audit(doc_id: str):
        return load_audit(doc_id)

    @router.get("/{doc_id}/chunks")
    def preview_chunks(doc_id: str):
        return chunk_blocks(load_audit(doc_id)["primary_blocks"])

    def index_document(doc_id, chunks):
        try:
            write_index(chunks, embedding_factory(), vectorstore_factory)
            write_json(storage.directory(doc_id) / "chunks.json", chunks)
        except (EmbeddingError, VectorStoreError) as error:
            set_index_status(doc_id, "failed", "index", str(error))
        except Exception:
            set_index_status(doc_id, "failed", "index", "Milvus 写入或片段保存失败")
        else:
            set_index_status(doc_id, "ready", chunk_count=len(chunks))

    def set_index_status(doc_id, status, stage=None, error=None, chunk_count=0):
        with storage.connect(write=True) as connection:
            connection.execute("""
                UPDATE documents SET status = ?, stage = ?, error = ?, chunk_count = ?
                WHERE doc_id = ?
            """, (status, stage, error, chunk_count, doc_id))

    @router.post("/{doc_id}/index", status_code=202)
    def start_index(doc_id: str, tasks: BackgroundTasks):
        chunks = preview_chunks(doc_id)
        with storage.connect(write=True) as connection:
            row = find(connection, doc_id)
            if row["status"] == "ready":
                return {"accepted": True}
            if not (row["status"] == "parsed" or
                    (row["status"] == "failed" and row["stage"] == "index")):
                raise HTTPException(409, "当前状态无法入库")
            connection.execute("""
                UPDATE documents SET status = 'indexing', stage = 'index', error = NULL
                WHERE doc_id = ?
            """, (doc_id,))
        tasks.add_task(index_document, doc_id, chunks)
        return {"accepted": True}

    @router.get("/{doc_id}/source")
    def source(doc_id: str):
        with storage.connect() as connection:
            row = find(connection, doc_id)
            return FileResponse(storage.directory(doc_id) / f"source.{row['format']}",
                                filename=row["filename"], media_type="application/octet-stream")

    @router.delete("/{doc_id}", status_code=204)
    def delete(doc_id: str):
        with storage.connect(write=True) as connection:
            row = find(connection, doc_id)
            if row["status"] in {"parsing", "indexing", "ready"}:
                raise HTTPException(409, "当前状态无法删除")
            shutil.rmtree(storage.directory(doc_id))
            connection.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,))
        return Response(status_code=204)

    return router
