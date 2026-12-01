import sqlite3
from contextlib import contextmanager
from pathlib import Path


class DocumentStorage:
    def __init__(self, runtime: Path):
        self.runtime = runtime

    @contextmanager
    def connect(self, *, write: bool = False):
        self.runtime.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.runtime / "documents.sqlite3")
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS documents (
                        doc_id TEXT PRIMARY KEY, filename TEXT NOT NULL,
                        format TEXT NOT NULL, status TEXT NOT NULL,
                        sha256 TEXT NOT NULL UNIQUE, bytes INTEGER NOT NULL,
                        block_count INTEGER NOT NULL DEFAULT 0,
                        chunk_count INTEGER NOT NULL DEFAULT 0,
                        stage TEXT, error TEXT
                    )
                """)
                if write:
                    connection.execute("BEGIN IMMEDIATE")
                yield connection
        finally:
            connection.close()

    def directory(self, doc_id: str) -> Path:
        return self.runtime / "documents" / doc_id
