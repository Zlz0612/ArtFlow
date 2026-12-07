"""orchestrator HTTP 客户端（UE 侧）。

- 只用 urllib，不依赖第三方包（multipart 编码自己写）；
- 请求在后台线程执行，结果通过 slate post-tick 回调交回游戏线程，回调里才能安全地碰 UE 对象；
- 地址默认 http://127.0.0.1:8765，可用环境变量 ARTFLOW_ORCHESTRATOR_URL 覆盖；
- 交换目录：环境变量 ARTFLOW_EXCHANGE_DIR > 仓库根目录 .env 里的 EXCHANGE_DIR > E:\\ArtFlow\\exchange。
"""

from __future__ import annotations

import json
import os
import queue
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable

import unreal

DEFAULT_URL = "http://127.0.0.1:8765"
DEFAULT_EXCHANGE = r"E:\ArtFlow\exchange"


class HttpError(RuntimeError):
    """服务端返回 4xx / 5xx：带上状态码和 detail，方便直接显示在面板上。"""

    def __init__(self, status: int, detail: Any) -> None:
        self.status, self.detail = status, detail
        super().__init__(f"HTTP {status}: {detail}")


def get_base_url() -> str:
    return os.environ.get("ARTFLOW_ORCHESTRATOR_URL", DEFAULT_URL).rstrip("/")


def _repo_env() -> dict[str, str]:
    """读仓库根目录的 .env（工程在 <repo>/ue/ArtFlowDemo/）。读不到返回空。"""
    path = os.path.normpath(os.path.join(unreal.Paths.project_dir(), "..", "..", ".env"))
    out: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    out[k.strip()] = v.strip().strip('"')
    except OSError:
        pass
    return out


def exchange_dir() -> str:
    return (os.environ.get("ARTFLOW_EXCHANGE_DIR") or _repo_env().get("EXCHANGE_DIR")
            or DEFAULT_EXCHANGE)


# ------------------------------------------------------------------ 同步请求（只在后台线程里用）

def request(method: str, path: str, body: bytes | None = None, headers: dict | None = None,
            timeout: float = 10.0) -> Any:
    """同步请求，返回解析后的 JSON（非 JSON 返回 bytes）。不要在游戏线程上直接调用。"""
    req = urllib.request.Request(get_base_url() + path, data=body, method=method,
                                 headers={"Accept": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
            ctype = resp.headers.get("Content-Type", "")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            detail = json.loads(raw).get("detail", raw)
        except ValueError:
            detail = raw
        raise HttpError(exc.code, detail) from None
    if "application/json" in ctype:
        return json.loads(data.decode("utf-8"))
    return data


def get_json(path: str, timeout: float = 3.0) -> Any:
    return request("GET", path, timeout=timeout)


def post_json(path: str, payload: Any, timeout: float = 10.0) -> Any:
    return request("POST", path, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                   {"Content-Type": "application/json"}, timeout)


def encode_multipart(fields: dict[str, str], files: dict[str, tuple[str, bytes, str]]) -> tuple[bytes, str]:
    """返回 (body, content_type)。files: {字段名: (文件名, 内容, MIME)}。"""
    boundary = f"----ArtFlow{uuid.uuid4().hex}"
    parts: list[bytes] = []
    for name, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
                     .encode("utf-8") + value.encode("utf-8") + b"\r\n")
    for name, (filename, data, mime) in files.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; '
                     f'filename="{filename}"\r\nContent-Type: {mime}\r\n\r\n'.encode("utf-8")
                     + data + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def post_multipart(path: str, fields: dict[str, str], files: dict[str, tuple[str, bytes, str]],
                   timeout: float = 30.0) -> Any:
    body, ctype = encode_multipart(fields, files)
    return request("POST", path, body, {"Content-Type": ctype}, timeout)


def download(path: str, dest: str, timeout: float = 60.0) -> str:
    data = request("GET", path, timeout=timeout)
    if not isinstance(data, (bytes, bytearray)):
        raise RuntimeError(f"下载 {path} 返回的不是文件")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, "wb") as f:
        f.write(data)
    return dest


# ------------------------------------------------------------------ 后台执行 → 游戏线程回调

def run_async(fn: Callable[[], Any], on_done: Callable[[dict], None], name: str = "ArtFlowHttp") -> None:
    """fn 在后台线程执行；结果 {"ok": True, "value": ...} 或 {"ok": False, "error": ..., "exc": ...}
    在下一次 slate tick（游戏线程）回调给 on_done。"""
    results: "queue.Queue[dict]" = queue.Queue(maxsize=1)

    def _worker() -> None:
        try:
            results.put({"ok": True, "value": fn()})
        except Exception as exc:  # noqa: BLE001  错误交给游戏线程处理
            results.put({"ok": False, "error": f"{type(exc).__name__}: {exc}", "exc": exc})

    threading.Thread(target=_worker, daemon=True, name=name).start()
    handle = None

    def _tick(_delta: float) -> None:
        try:
            result = results.get_nowait()
        except queue.Empty:
            return
        unreal.unregister_slate_post_tick_callback(handle)
        on_done(result)

    handle = unreal.register_slate_post_tick_callback(_tick)


def run_in_background(path: str, on_done: Callable[[dict], None], timeout: float = 3.0) -> None:
    """兼容 P0 的接口：GET path，结果 {"ok", "body"} / {"ok": False, "error"}。"""
    def _done(r: dict) -> None:
        on_done({"ok": True, "body": r["value"]} if r["ok"] else {"ok": False, "error": r["error"]})

    run_async(lambda: get_json(path, timeout), _done, name=f"ArtFlowHttp{path}")


def check_health_async(on_done: Callable[[dict], None]) -> None:
    run_in_background("/health", on_done)
