"""耗时记录（SQLite）。

每个任务的每一步写一条记录，字段与 CLAUDE.md 第 3 节一致，额外加 machine / gpu / profile，
用来在 P7 对比「同一条管线在不同硬件档位上的耗时」。
"""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

_SCHEMA = """
CREATE TABLE IF NOT EXISTS timings (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id        TEXT    NOT NULL,
    asset         TEXT,
    step          TEXT    NOT NULL,
    started_at    TEXT    NOT NULL,
    ended_at      TEXT    NOT NULL,
    duration_s    REAL    NOT NULL,
    ok            INTEGER NOT NULL,
    retries       INTEGER NOT NULL DEFAULT 0,
    manual_fix_s  REAL    NOT NULL DEFAULT 0,
    note          TEXT,
    machine       TEXT,
    gpu           TEXT,
    profile       TEXT
);
CREATE INDEX IF NOT EXISTS idx_timings_job ON timings(job_id);
"""

_COLUMNS = (
    "job_id", "asset", "step", "started_at", "ended_at", "duration_s",
    "ok", "retries", "manual_fix_s", "note", "machine", "gpu", "profile",
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass
class StepTimer:
    """timed() 产出的对象；调用方可以在步骤内补充 note / retries。"""

    note: str = ""
    retries: int = 0
    extra: dict = field(default_factory=dict)


class TimingStore:
    def __init__(self, db_path: Path, machine: str, gpu: str, profile: str) -> None:
        self.db_path = Path(db_path)
        self.machine, self.gpu, self.profile = machine, gpu, profile
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def record(
        self, *, job_id: str, step: str, started_at: str, ended_at: str, duration_s: float,
        ok: bool, asset: str | None = None, retries: int = 0, manual_fix_s: float = 0.0,
        note: str = "",
    ) -> None:
        row = (
            job_id, asset, step, started_at, ended_at, round(duration_s, 3), int(ok),
            retries, manual_fix_s, note, self.machine, self.gpu, self.profile,
        )
        with self._lock, self._connect() as conn:
            conn.execute(
                f"INSERT INTO timings ({', '.join(_COLUMNS)}) VALUES ({', '.join('?' * len(_COLUMNS))})",
                row,
            )

    @contextmanager
    def timed(self, job_id: str, step: str, asset: str | None = None) -> Iterator[StepTimer]:
        """包住一个步骤：正常结束记 ok=1，抛异常记 ok=0 并把异常写进 note 后继续抛出。"""
        timer = StepTimer()
        started_at, t0 = _now_iso(), time.perf_counter()
        ok = False
        try:
            yield timer
            ok = True
        except Exception as exc:
            timer.note = (timer.note + " | " if timer.note else "") + f"{type(exc).__name__}: {exc}"
            raise
        finally:
            self.record(
                job_id=job_id, step=step, asset=asset, started_at=started_at, ended_at=_now_iso(),
                duration_s=time.perf_counter() - t0, ok=ok, retries=timer.retries, note=timer.note,
            )

    def list(self, job_id: str | None = None, limit: int = 200) -> list[dict]:
        sql = "SELECT * FROM timings"
        args: tuple = ()
        if job_id:
            sql += " WHERE job_id = ?"
            args = (job_id,)
        sql += " ORDER BY id DESC LIMIT ?"
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, (*args, limit))]
