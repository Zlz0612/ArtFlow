"""任务表（SQLite，与耗时记录同库）。

状态机：queued → running → done / failed / cancelled
- 任务参数、产物清单以 JSON 存储；
- orchestrator 重启时，残留的 running 任务标记为 failed（中断），queued 任务重新入队；
- imported_at 由 UE 回报导入后填写，/imports/pending 据此列出「已完成但还没入库」的任务。
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id       TEXT PRIMARY KEY,
    kind         TEXT NOT NULL,
    status       TEXT NOT NULL,
    asset        TEXT,
    params       TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    started_at   TEXT,
    ended_at     TEXT,
    error        TEXT,
    outputs      TEXT,
    workflow     TEXT,
    imported_at  TEXT,
    import_info  TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
"""

TERMINAL = ("done", "failed", "cancelled")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class JobStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        d = dict(row)
        for key in ("params", "outputs", "import_info"):
            d[key] = json.loads(d[key]) if d.get(key) else ({} if key != "outputs" else [])
        return d

    def create(self, job_id: str, kind: str, asset: str, params: dict[str, Any]) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO jobs (job_id, kind, status, asset, params, created_at) "
                "VALUES (?, ?, 'queued', ?, ?, ?)",
                (job_id, kind, asset, json.dumps(params, ensure_ascii=False), now_iso()))
        return self.get(job_id)

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            return self._row(conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone())

    def update(self, job_id: str, **fields: Any) -> None:
        for key in ("params", "outputs", "import_info"):
            if key in fields and not isinstance(fields[key], str):
                fields[key] = json.dumps(fields[key], ensure_ascii=False)
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self._lock, self._connect() as conn:
            conn.execute(f"UPDATE jobs SET {cols} WHERE job_id = ?", (*fields.values(), job_id))

    def list(self, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        sql, args = "SELECT * FROM jobs", []
        if status:
            sql += " WHERE status = ?"
            args.append(status)
        sql += " ORDER BY created_at DESC LIMIT ?"
        with self._connect() as conn:
            return [self._row(r) for r in conn.execute(sql, (*args, limit))]

    def pending_imports(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM jobs WHERE status = 'done' AND imported_at IS NULL "
                                "ORDER BY ended_at").fetchall()
        return [self._row(r) for r in rows]

    def recover_after_restart(self) -> list[str]:
        """running → failed（中断）；返回仍是 queued 的 job_id（按创建顺序），供 worker 重新入队。"""
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE jobs SET status = 'failed', ended_at = ?, "
                         "error = 'orchestrator 重启，任务中断（可重新提交）' WHERE status = 'running'",
                         (now_iso(),))
            rows = conn.execute("SELECT job_id FROM jobs WHERE status = 'queued' "
                                "ORDER BY created_at").fetchall()
        return [r["job_id"] for r in rows]
