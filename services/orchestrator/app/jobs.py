"""任务表（SQLite，与耗时记录同库）。

状态机：queued → running → done / failed / cancelled
- 任务参数、产物清单以 JSON 存储；
- orchestrator 重启时，残留的 running 任务标记为 failed（中断），queued 任务重新入队；
- imported_at 由 UE 回报导入后填写，/imports/pending 据此列出「已完成但还没入库」的任务。

P6 批量出图（batch）加了：
- batches 表：一次需求单 = 一个批次（原文、LLM 拆出的道具清单、来源）；
- jobs.batch_id / review：批次里的图要先审核。review 为 NULL 的任务（P2–P4 面板发起的）不受影响；
  review = pending / approved / rejected，只有 approved 才会出现在待导入队列；
  review = internal（P7 基准的概念图）只当中间产物，永远不进待导入队列；
- jobs.claimed_by / claimed_at：导入「领取」租约。UE 拉取器先领取再导入，
  两台编辑器同时开着也不会重复入库；租约过期（编辑器崩了）后别人可以再领；
- jobs.import_attempts / import_error：导入失败次数，到上限后不再自动重试，等人在审核页点重试。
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
CREATE TABLE IF NOT EXISTS batches (
    batch_id     TEXT PRIMARY KEY,
    kind         TEXT NOT NULL,
    requirement  TEXT,
    payload      TEXT NOT NULL,
    digest       TEXT NOT NULL,
    source       TEXT,
    created_at   TEXT NOT NULL
);
"""

# 旧库（P2–P5 建的）没有这些列：启动时补上
_NEW_COLUMNS = {
    "batch_id": "TEXT", "review": "TEXT", "review_note": "TEXT", "reviewed_at": "TEXT",
    "claimed_by": "TEXT", "claimed_at": "TEXT", "import_attempts": "INTEGER DEFAULT 0",
    "import_error": "TEXT",
}
MAX_IMPORT_ATTEMPTS = 3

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
            have = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)")}
            for col, typ in _NEW_COLUMNS.items():
                if col not in have:
                    conn.execute(f"ALTER TABLE jobs ADD COLUMN {col} {typ}")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_batch ON jobs(batch_id)")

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

    def create(self, job_id: str, kind: str, asset: str, params: dict[str, Any],
               batch_id: str | None = None, review: str | None = None) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO jobs (job_id, kind, status, asset, params, created_at, batch_id, review) "
                "VALUES (?, ?, 'queued', ?, ?, ?, ?, ?)",
                (job_id, kind, asset, json.dumps(params, ensure_ascii=False), now_iso(), batch_id, review))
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

    def pending_imports(self, source: str | None = None) -> list[dict[str, Any]]:
        """已完成、还没入库的任务。source='review'：只要审核通过的批次任务（UE 后台拉取器用）；
        不传：兼容 P2 的行为，另外排除还没审核 / 被打回的批次任务。导入失败到上限的不再列出。"""
        sql = ("SELECT * FROM jobs WHERE status = 'done' AND imported_at IS NULL "
               "AND COALESCE(import_attempts, 0) < ? ")
        if source == "review":
            sql += "AND review = 'approved' "
        else:
            sql += "AND (review IS NULL OR review = 'approved') "
        with self._connect() as conn:
            rows = conn.execute(sql + "ORDER BY ended_at", (MAX_IMPORT_ATTEMPTS,)).fetchall()
        return [self._row(r) for r in rows]

    # ------------------------------------------------------------ 导入领取（租约）
    def claim(self, job_id: str, client: str, lease_s: float) -> tuple[bool, dict[str, Any] | None]:
        """原子地领取一个待导入任务。返回 (是否领到, 当前任务)。同一个 client 重复领取视为续租。"""
        now = datetime.now(timezone.utc)
        with self._lock, self._connect() as conn:
            row = self._row(conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone())
            if row is None:
                return False, None
            if row["status"] != "done" or row["imported_at"] or row.get("review") not in (None, "approved"):
                return False, row
            holder, at = row.get("claimed_by"), row.get("claimed_at")
            if holder and holder != client and at:
                age = (now - datetime.fromisoformat(at)).total_seconds()
                if age < lease_s:
                    return False, row
            conn.execute("UPDATE jobs SET claimed_by = ?, claimed_at = ? WHERE job_id = ?",
                         (client, now.isoformat(timespec="milliseconds"), job_id))
        return True, self.get(job_id)

    # ------------------------------------------------------------ 批次
    def create_batch(self, batch_id: str, kind: str, requirement: str, payload: dict[str, Any],
                     digest: str, source: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("INSERT INTO batches (batch_id, kind, requirement, payload, digest, source, created_at) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?)",
                         (batch_id, kind, requirement, json.dumps(payload, ensure_ascii=False), digest,
                          source, now_iso()))

    def get_batch(self, batch_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM batches WHERE batch_id = ?", (batch_id,)).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["payload"] = json.loads(d["payload"])
        return d

    def list_batches(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT batch_id, kind, requirement, source, created_at FROM batches "
                                "ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def batch_jobs(self, batch_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM jobs WHERE batch_id = ? ORDER BY job_id", (batch_id,)).fetchall()
        return [self._row(r) for r in rows]

    def by_compare(self, compare_id: str) -> list[dict[str, Any]]:
        """一次多模型对比里的任务，按提交顺序。"""
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM jobs WHERE json_extract(params, '$.compare_id') = ? "
                                "ORDER BY rowid", (compare_id,)).fetchall()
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
