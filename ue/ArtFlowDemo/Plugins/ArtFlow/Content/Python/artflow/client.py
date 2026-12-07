"""orchestrator HTTP 客户端（UE 侧）。

- 只用 urllib，不依赖第三方包；
- 请求在后台线程执行，结果通过 slate post-tick 回调交回游戏线程，回调里才能安全地碰 UE 对象；
- 地址默认 http://127.0.0.1:8765，可用环境变量 ARTFLOW_ORCHESTRATOR_URL 覆盖。
"""

from __future__ import annotations

import json
import os
import queue
import threading
import urllib.error
import urllib.request
from typing import Callable

import unreal

DEFAULT_URL = "http://127.0.0.1:8765"


def get_base_url() -> str:
    return os.environ.get("ARTFLOW_ORCHESTRATOR_URL", DEFAULT_URL).rstrip("/")


def get_json(path: str, timeout: float = 3.0) -> dict:
    """同步 GET。只在后台线程或命令行脚本里调用，不要在游戏线程上直接用。"""
    req = urllib.request.Request(get_base_url() + path, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _safe_get(path: str, timeout: float) -> dict:
    try:
        return {"ok": True, "body": get_json(path, timeout)}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def run_in_background(path: str, on_done: Callable[[dict], None], timeout: float = 3.0) -> None:
    """后台线程发请求，结果在下一次 slate tick（游戏线程）里回调 on_done。"""
    results: "queue.Queue[dict]" = queue.Queue(maxsize=1)
    threading.Thread(target=lambda: results.put(_safe_get(path, timeout)), daemon=True,
                     name=f"ArtFlowHttp{path}").start()

    handle = None

    def _tick(_delta: float) -> None:
        nonlocal handle
        try:
            result = results.get_nowait()
        except queue.Empty:
            return
        unreal.unregister_slate_post_tick_callback(handle)
        on_done(result)

    handle = unreal.register_slate_post_tick_callback(_tick)


def check_health_async(on_done: Callable[[dict], None]) -> None:
    run_in_background("/health", on_done)
