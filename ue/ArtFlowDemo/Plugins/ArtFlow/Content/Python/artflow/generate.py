"""P2 生成流程（UE 侧）：选中模型 → 截图 → 上传 → 轮询 → 取回 → 导入 → 回报耗时。

线程模型（编辑器全程不卡）：
    截图 / 导入        游戏线程（必须碰 UE 对象；截图 ~0.2s，导入用 ScopedSlowTask 显示进度）
    上传 / 轮询 / 下载  后台线程（client.run_async），结果在 slate tick 回到游戏线程
    轮询节奏           slate post-tick 回调里累计时间，每 POLL_INTERVAL_S 发一次请求，上一次没回来不发下一次

UE 侧步骤耗时（ue_capture / ue_upload / ue_fetch / ue_import）在结束时 POST /jobs/{id}/timings，
和服务端步骤记在同一张表里，P7 直接汇总。

用法（Python 控制台 / 面板按钮）：
    from artflow import generate
    generate.start_concept("weathered wooden treasure chest, painterly")
    generate.start_texture("mossy cobblestone", asset="Cobble")
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from typing import Callable

import unreal

from . import client

POLL_INTERVAL_S = 2.0
TERMINAL = ("done", "failed", "cancelled")

# 正在进行的任务（防止被 GC，也给面板查当前状态）
RUNS: list["GenerationRun"] = []


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="milliseconds")


def _log(msg: str) -> None:
    unreal.log(f"[ArtFlow] {msg}")


class GenerationRun:
    """一次生成任务在 UE 侧的状态机。on_status(run) 在每次状态变化时（游戏线程）回调。"""

    def __init__(self, kind: str, params: dict, on_status: Callable[["GenerationRun"], None] | None = None,
                 auto_import: bool = True) -> None:
        self.kind, self.params = kind, params
        self.on_status = on_status
        self.auto_import = auto_import
        self.state = "init"          # capturing / uploading / queued / running / fetching / importing / done / failed / cancelled
        self.message = ""
        self.job: dict | None = None
        self.job_id: str | None = None
        self.capture = None
        self.import_result: dict | None = None
        self.timings: list[dict] = []
        self.t_start = time.time()
        self.t_end: float | None = None
        self._poll_handle = None
        self._poll_elapsed = 0.0
        self._poll_inflight = False

    # ------------------------------------------------------------ 状态
    def _set(self, state: str, message: str = "") -> None:
        self.state, self.message = state, message
        if state in TERMINAL and self.t_end is None:
            self.t_end = time.time()
        _log(f"[{self.job_id or self.kind}] {state} {message}".rstrip())
        if self.on_status:
            try:
                self.on_status(self)
            except Exception as exc:  # noqa: BLE001  UI 回调出错不能打断流程
                unreal.log_warning(f"[ArtFlow] 状态回调出错：{exc!r}")

    def _fail(self, message: str) -> None:
        self._stop_poll()
        self._set("failed", message)
        self._report_timings()
        if self in RUNS:
            RUNS.remove(self)

    def _timing(self, step: str, t0: float, ok: bool = True, note: str = "") -> None:
        t1 = time.time()
        self.timings.append({"step": step, "started_at": _iso(t0), "ended_at": _iso(t1),
                             "duration_s": round(t1 - t0, 3), "ok": ok, "note": note})

    @property
    def elapsed_s(self) -> float:
        return (self.t_end or time.time()) - self.t_start

    # ------------------------------------------------------------ 1. 截图（概念图）
    def start(self) -> "GenerationRun":
        RUNS.append(self)
        if self.kind == "concept":
            self._capture_and_upload()
        else:
            self._submit_texture()
        return self

    def _capture_and_upload(self) -> None:
        from .capture import scene_capture

        self._set("capturing", "截取深度 / 法线 / 线稿")
        t0 = time.time()
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_dir = os.path.join(unreal.Paths.project_saved_dir(), "ArtFlow", "captures", stamp)
        try:
            cap = scene_capture.capture(out_dir)
        except Exception as exc:  # noqa: BLE001
            self._fail(f"截图失败：{exc}")
            return
        self.capture = cap
        self.params.setdefault("asset", cap.asset_hint)
        self._timing("ue_capture", t0, note=f"{len(cap.actors)} 个 Actor, 相机距离 {cap.camera['distance']}cm")

        import json

        files = {}
        for role, path in cap.files.items():
            with open(path, "rb") as f:
                files[role] = (f"{role}.png", f.read(), "image/png")
        params_json = json.dumps(self.params, ensure_ascii=False)
        self._set("uploading", "上传控制图")
        t1 = time.time()

        def _done(r: dict) -> None:
            self._timing("ue_upload", t1, ok=r["ok"])
            if not r["ok"]:
                self._fail(f"提交失败：{r['error']}")
                return
            self._on_submitted(r["value"])

        client.run_async(lambda: client.post_multipart("/concept", {"params": params_json}, files), _done,
                         name="ArtFlowUploadConcept")

    # ------------------------------------------------------------ 1'. 提交贴图任务
    def _submit_texture(self) -> None:
        self._set("uploading", "提交贴图任务")
        t0 = time.time()

        def _done(r: dict) -> None:
            self._timing("ue_upload", t0, ok=r["ok"])
            if not r["ok"]:
                self._fail(f"提交失败：{r['error']}")
                return
            self._on_submitted(r["value"])

        client.run_async(lambda: client.post_json("/texture", self.params), _done, name="ArtFlowTexture")

    # ------------------------------------------------------------ 2. 轮询
    def _on_submitted(self, job: dict) -> None:
        self.job, self.job_id = job, job["job_id"]
        self._set(job["status"], "已提交，等待 ComfyUI")
        self._poll_handle = unreal.register_slate_post_tick_callback(self._poll_tick)

    def _stop_poll(self) -> None:
        if self._poll_handle is not None:
            unreal.unregister_slate_post_tick_callback(self._poll_handle)
            self._poll_handle = None

    def _poll_tick(self, delta: float) -> None:
        self._poll_elapsed += delta
        if self._poll_inflight or self._poll_elapsed < POLL_INTERVAL_S:
            return
        self._poll_elapsed = 0.0
        self._poll_inflight = True
        client.run_async(lambda: client.get_json(f"/jobs/{self.job_id}", timeout=5.0), self._on_poll,
                         name="ArtFlowPoll")

    def _on_poll(self, r: dict) -> None:
        self._poll_inflight = False
        if self._poll_handle is None:     # 已停止（取消 / 失败）
            return
        if not r["ok"]:
            # 网络抖动不算失败，下一轮再试；面板上给出提示
            self._set(self.state, f"查询状态失败，稍后重试：{r['error']}")
            return
        job = r["value"]
        self.job = job
        status = job["status"]
        if status not in TERMINAL:
            step = (job.get("timings") or [{}])[-1].get("step", "")
            self._set(status, f"服务端步骤：{step}，已用 {self.elapsed_s:.0f}s")
            return
        self._stop_poll()
        if status == "done":
            if self.auto_import:
                self._fetch()
            else:
                self._finish("生成完成（未自动导入）")
        elif status == "cancelled":
            self._set("cancelled", "已取消")
            self._report_timings()
            RUNS.remove(self)
        else:
            self._fail(job.get("error") or "服务端失败")

    # ------------------------------------------------------------ 3. 取回文件
    def _fetch(self) -> None:
        self._set("fetching", "取回生成结果")
        t0 = time.time()
        job = self.job
        exchange = client.exchange_dir()

        def _work() -> dict:
            local, via = {}, "exchange"
            for o in job.get("outputs") or []:
                p = os.path.join(exchange, *o["path"].split("/"))
                if os.path.isfile(p):
                    local[o["file"]] = p
                else:   # 交换目录不在本机（或配置不同）：走 HTTP 下载
                    via = "http"
                    dest = os.path.join(unreal.Paths.project_saved_dir(), "ArtFlow", "downloads",
                                        job["job_id"], o["file"])
                    local[o["file"]] = client.download(o["url"], dest)
            return {"files": local, "via": via}

        def _done(r: dict) -> None:
            self._timing("ue_fetch", t0, ok=r["ok"], note=r["value"]["via"] if r["ok"] else r["error"])
            if not r["ok"]:
                self._fail(f"取回结果失败：{r['error']}")
                return
            self._import(r["value"]["files"])

        client.run_async(_work, _done, name="ArtFlowFetch")

    # ------------------------------------------------------------ 4. 导入（游戏线程）
    def _import(self, files: dict[str, str]) -> None:
        from .importers import generated

        self._set("importing", "导入 Content Browser")
        t0 = time.time()
        try:
            self.import_result = generated.import_job(self.job, files)
        except Exception as exc:  # noqa: BLE001
            self._timing("ue_import", t0, ok=False, note=str(exc))
            self._fail(f"导入失败：{exc}")
            return
        res = self.import_result
        counts = (res.get("validation") or {}).get("counts", {})
        self._timing("ue_import", t0, note=f"{len(res['assets'])} 个资产，规范检查 {counts}")
        # 在 Content Browser 里定位到结果
        unreal.EditorAssetLibrary.sync_browser_to_objects(res["assets"])
        self._finish(f"已导入 {res['folder']}")

    def _finish(self, message: str) -> None:
        self._report_timings(imported=self.import_result)
        total = self.elapsed_s
        self._set("done", f"{message}（总耗时 {total:.0f}s）")
        if self in RUNS:
            RUNS.remove(self)

    # ------------------------------------------------------------ 5. 回报
    def _report_timings(self, imported: dict | None = None) -> None:
        if not self.job_id:
            return
        job_id, timings = self.job_id, list(self.timings)

        def _work():
            if timings:
                client.post_json(f"/jobs/{job_id}/timings", timings)
            if imported:
                client.post_json(f"/jobs/{job_id}/imported", {
                    "assets": imported["assets"],
                    "note": f"validation={(imported.get('validation') or {}).get('counts')}"})

        def _done(r: dict) -> None:
            if not r["ok"]:
                unreal.log_warning(f"[ArtFlow] 回报耗时失败（不影响结果）：{r['error']}")

        client.run_async(_work, _done, name="ArtFlowReport")

    # ------------------------------------------------------------ 取消
    def cancel(self) -> None:
        if not self.job_id or self.state in TERMINAL:
            return
        self._set(self.state, "正在取消…")

        def _done(r: dict) -> None:
            if not r["ok"]:
                unreal.log_warning(f"[ArtFlow] 取消失败：{r['error']}")

        client.run_async(lambda: client.post_json(f"/jobs/{self.job_id}/cancel", {}), _done,
                         name="ArtFlowCancel")


# ---------------------------------------------------------------- 便捷入口

def start_concept(prompt: str, asset: str | None = None, style_ref: str | None = None, seed: int | None = None,
                  on_status=None, **extra) -> GenerationRun:
    params = {"prompt": prompt, **extra}
    if asset:
        params["asset"] = asset
    if style_ref:
        params["style_ref"] = style_ref
    if seed is not None:
        params["seed"] = seed
    return GenerationRun("concept", params, on_status).start()


def start_texture(prompt: str, asset: str = "Surface", seed: int | None = None, on_status=None,
                  **extra) -> GenerationRun:
    params = {"prompt": prompt, "asset": asset, **extra}
    if seed is not None:
        params["seed"] = seed
    return GenerationRun("texture", params, on_status).start()


def cancel_all() -> None:
    for run in list(RUNS):
        run.cancel()
