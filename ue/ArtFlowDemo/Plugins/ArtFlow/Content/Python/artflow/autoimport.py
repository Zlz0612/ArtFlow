"""P6 后台拉取器：编辑器开着时，定期把「审核通过」的生成结果自动导入 Content Browser。

流程（每个周期最多导入一个任务，避免一次性卡住编辑器）：
    GET  /imports/pending?source=review          （后台线程）
    POST /imports/{job_id}/claim                 领取租约，两台编辑器同时开也不会重复入库（后台线程）
    取回文件：交换目录里有就直接用，没有走 HTTP 下载（后台线程）
    generated.import_job()                       导入 + 贴图设置 + metadata + P1 规范检查（游戏线程）
    POST /imports/{job_id}/report                成功 / 失败 + ue_fetch / ue_autoimport 耗时（后台线程）

- 定时靠 slate post-tick 回调累计时间，不用 Python 线程定时器：回调本身就在游戏线程，可以安全地碰 UE 对象；
- Play In Editor 运行时暂停，不在别人测关卡时往工程里塞资产；
- 开关和间隔存在 Saved/ArtFlow/autoimport.json，重启编辑器后保持；默认关闭，在面板里或菜单里打开；
- 导入失败会回报给 orchestrator（计次，连续 3 次失败就不再自动重试，等人在审核页点「重跑这张」）。
"""

from __future__ import annotations

import json
import os
import socket
import time
from datetime import datetime, timezone
from typing import Any, Callable

import unreal

from . import client

DEFAULT_INTERVAL_S = 10.0
MIN_INTERVAL_S = 3.0
HISTORY_MAX = 30


def _log(msg: str) -> None:
    unreal.log(f"[ArtFlow] 自动入库：{msg}")


def _warn(msg: str) -> None:
    unreal.log_warning(f"[ArtFlow] 自动入库：{msg}")


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="milliseconds")


def settings_path() -> str:
    saved = unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir())
    return os.path.join(saved, "ArtFlow", "autoimport.json")


def load_settings(path: str | None = None) -> dict[str, Any]:
    out = {"enabled": False, "interval_s": DEFAULT_INTERVAL_S}
    try:
        with open(path or settings_path(), encoding="utf-8") as f:
            data = json.load(f)
        out["enabled"] = bool(data.get("enabled", False))
        out["interval_s"] = max(MIN_INTERVAL_S, float(data.get("interval_s", DEFAULT_INTERVAL_S)))
    except (OSError, ValueError, TypeError):
        pass
    return out


def save_settings(data: dict[str, Any], path: str | None = None) -> None:
    path = path or settings_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"enabled": bool(data["enabled"]), "interval_s": float(data["interval_s"])}, f, indent=2)


def client_id() -> str:
    """租约持有者：机器名 + 进程号。同一台机器开两个编辑器也能区分。"""
    return f"{socket.gethostname()}-{os.getpid()}"


def pick_next(pending: list[dict], skip: set[str]) -> dict | None:
    """按完成时间先后取第一个没在本地跳过名单里的任务（本周期刚失败过的先让给别的）。"""
    for job in pending:
        if job.get("job_id") not in skip:
            return job
    return None


def resolve_files(job: dict, exchange: str, download: Callable[[str, str], str], download_dir: str) -> tuple[dict, str]:
    """返回 ({输出文件名: 本地路径}, 来源 exchange|http)。只在后台线程调用。"""
    local, via = {}, "exchange"
    for o in job.get("outputs") or []:
        p = os.path.join(exchange, *o["path"].split("/"))
        if os.path.isfile(p):
            local[o["file"]] = p
        else:
            via = "http"
            local[o["file"]] = download(o["url"], os.path.join(download_dir, job["job_id"], o["file"]))
    return local, via


class AutoImporter:
    def __init__(self) -> None:
        s = load_settings()
        self.enabled: bool = s["enabled"]
        self.interval_s: float = s["interval_s"]
        self.client = client_id()
        self.busy = False
        self.status = "未开启"
        self.history: list[dict] = []
        self.listeners: list[Callable[["AutoImporter"], None]] = []
        self._acc = 0.0
        self._handle = None
        self._skip: set[str] = set()       # 本次会话里导入失败过的，下一轮先跳过（服务端也会计次）
        self.last_pending = 0

    # ------------------------------------------------------------ 生命周期
    def start(self) -> None:
        if self._handle is None:
            self._handle = unreal.register_slate_post_tick_callback(self._tick)
        self._set_status("已开启，等待下一次拉取" if self.enabled else "未开启")

    def stop(self) -> None:
        if self._handle is not None:
            unreal.unregister_slate_post_tick_callback(self._handle)
            self._handle = None

    def set_enabled(self, on: bool) -> None:
        self.enabled = bool(on)
        save_settings({"enabled": self.enabled, "interval_s": self.interval_s})
        self._acc = self.interval_s if self.enabled else 0.0     # 打开后立即拉一次
        self._set_status("已开启" if self.enabled else "已关闭")
        _log("已开启" if self.enabled else "已关闭")

    def set_interval(self, seconds: float) -> None:
        self.interval_s = max(MIN_INTERVAL_S, float(seconds))
        save_settings({"enabled": self.enabled, "interval_s": self.interval_s})

    def pull_now(self) -> None:
        """面板的「立即拉取」：不管开关，执行一个周期。"""
        if self.busy:
            self._set_status("上一轮还没结束")
            return
        self._cycle()

    # ------------------------------------------------------------ 定时
    def _tick(self, delta: float) -> None:
        if not self.enabled or self.busy:
            return
        self._acc += delta
        if self._acc < self.interval_s:
            return
        self._acc = 0.0
        if self._in_pie():
            self._set_status("PIE 运行中，暂停自动入库")
            return
        self._cycle()

    @staticmethod
    def _in_pie() -> bool:
        try:
            return bool(unreal.get_editor_subsystem(unreal.LevelEditorSubsystem).is_in_play_in_editor())
        except Exception:  # noqa: BLE001  旧版本没有这个 API 就不判断
            return False

    # ------------------------------------------------------------ 一个周期
    def _cycle(self) -> None:
        self.busy = True
        client.run_async(lambda: client.get_json("/imports/pending?source=review", timeout=5.0),
                         self._on_pending, name="ArtFlowAutoImportPoll")

    def _on_pending(self, r: dict) -> None:
        if not r["ok"]:
            self.busy = False
            self._set_status(f"orchestrator 不可达：{r['error'][:80]}")
            return
        pending = r["value"] or []
        self.last_pending = len(pending)
        job = pick_next(pending, self._skip)
        if job is None:
            self.busy = False
            if not pending:
                self._skip.clear()
            self._set_status(f"没有待入库的任务（{datetime.now():%H:%M:%S}）")
            return
        self._set_status(f"领取 {job['job_id']}（队列里还有 {len(pending) - 1} 个）")
        self._claim_and_fetch(job["job_id"])

    def _claim_and_fetch(self, job_id: str) -> None:
        t0 = time.time()
        exchange = client.exchange_dir()
        download_dir = os.path.join(unreal.Paths.project_saved_dir(), "ArtFlow", "downloads")

        def _work() -> dict:
            job = client.post_json(f"/imports/{job_id}/claim", {"client": self.client}, timeout=5.0)
            files, via = resolve_files(job, exchange, client.download, download_dir)
            return {"job": job, "files": files, "via": via, "fetch_end": time.time()}

        def _done(r: dict) -> None:
            if not r["ok"]:
                exc = r.get("exc")
                if isinstance(exc, client.HttpError) and exc.status == 409:
                    # 被别的编辑器领走了 / 已入库：不算失败，下一轮自然就不在队列里了
                    self._skip.add(job_id)
                    self.busy = False
                    self._set_status(f"{job_id} 已被领取：{exc.detail}")
                    self._acc = self.interval_s - 0.5
                    return
                self._finish(job_id, None, False, f"取回失败：{r['error']}", [], t0, None)
                return
            v = r["value"]
            fetch = {"step": "ue_fetch", "started_at": _iso(t0), "ended_at": _iso(v["fetch_end"]),
                     "duration_s": round(v["fetch_end"] - t0, 3), "note": v["via"]}
            self._import(v["job"], v["files"], fetch)

        client.run_async(_work, _done, name="ArtFlowAutoImportFetch")

    def _import(self, job: dict, files: dict, fetch_timing: dict) -> None:
        from .importers import generated

        job_id = job["job_id"]
        self._set_status(f"导入 {job_id}")
        t0 = time.time()
        try:
            res = generated.import_job(job, files, validate=True, show_dialog=False)
        except Exception as exc:  # noqa: BLE001
            self._finish(job_id, job, False, f"导入失败：{exc}", [fetch_timing], t0, None)
            return
        counts = (res.get("validation") or {}).get("counts", {})
        note = f"{len(res['assets'])} 个资产，规范检查 {counts}"
        self._finish(job_id, job, True, note, [fetch_timing], t0, res)

    def _finish(self, job_id: str, job: dict | None, ok: bool, msg: str, timings: list[dict],
                t0: float, res: dict | None) -> None:
        t1 = time.time()
        timings = timings + [{"step": "ue_autoimport", "started_at": _iso(t0), "ended_at": _iso(t1),
                              "duration_s": round(t1 - t0, 3), "ok": ok, "note": msg[:200]}]
        payload = {"client": self.client, "ok": ok, "timings": timings,
                   "assets": (res or {}).get("assets", []), "folder": (res or {}).get("folder", ""),
                   "note": msg[:500], "error": "" if ok else msg[:2000]}
        entry = {"job_id": job_id, "asset": (job or {}).get("asset", ""), "ok": ok, "message": msg,
                 "folder": (res or {}).get("folder", ""), "assets": (res or {}).get("assets", []),
                 "batch_id": (job or {}).get("batch_id", ""), "time": f"{datetime.now():%H:%M:%S}"}
        self.history.insert(0, entry)
        del self.history[HISTORY_MAX:]
        if ok:
            _log(f"{job_id} → {entry['folder']}（{msg}）")
        else:
            self._skip.add(job_id)
            _warn(f"{job_id} {msg}")

        def _report_done(r: dict) -> None:
            if not r["ok"]:
                _warn(f"回报 {job_id} 失败：{r['error']}")
            self.busy = False
            # 队列里还有：很快开始下一轮，而不是等满一个间隔
            self._acc = self.interval_s - 0.5 if self.last_pending > 1 else 0.0
            self._set_status(("已入库 " if ok else "失败 ") + job_id)

        client.run_async(lambda: client.post_json(f"/imports/{job_id}/report", payload, timeout=10.0),
                         _report_done, name="ArtFlowAutoImportReport")

    # ------------------------------------------------------------ 状态
    def _set_status(self, text: str) -> None:
        self.status = text
        for cb in list(self.listeners):
            try:
                cb(self)
            except Exception as exc:  # noqa: BLE001  面板关掉后控件失效，移除监听
                _warn(f"面板刷新失败，移除监听：{exc}")
                self.listeners.remove(cb)


_INSTANCE: AutoImporter | None = None


def get() -> AutoImporter:
    global _INSTANCE
    if _INSTANCE is None:
        _INSTANCE = AutoImporter()
        _INSTANCE.start()
    return _INSTANCE


def toggle() -> bool:
    """菜单用：切换开关，返回切换后的状态。"""
    imp = get()
    imp.set_enabled(not imp.enabled)
    return imp.enabled
