"""blender 容器里的小 HTTP worker（只在 compose 内网可见，不映射到宿主机）。

为什么不让 orchestrator 直接 docker exec：那需要把 docker.sock 挂进 orchestrator，等于给它宿主机 root；
HTTP worker 只暴露「处理这一个目录里的网格」这一件事。

接口：
- GET  /health               Blender 版本、coacd 是否可用、队列
- POST /v1/process           JSON：{job_dir, input, name, concept?, params{...}} → {task_id}
                             job_dir 是 /work 下的相对路径；输出写到 <job_dir>/blender/
- GET  /v1/tasks/<id>        状态、返回码、日志末尾、report.json 内容
任务串行执行（Cycles CPU 烘焙会吃满 CPU，并行没有收益）。
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WORK = Path(os.environ.get("BLENDER_WORK_DIR", "/work")).resolve()
BLENDER = os.environ.get("BLENDER_BIN", "/opt/blender/blender")
SCRIPT = os.environ.get("PROCESS_SCRIPT", "/opt/artflow/scripts/process_mesh.py")
TIMEOUT = float(os.environ.get("BLENDER_TIMEOUT_S", "1200"))
PORT = int(os.environ.get("BLENDER_WORKER_PORT", "8191"))

# 允许透传给 process_mesh.py 的参数（白名单，防止拼出任意命令行）
PARAMS = {"target_tris": int, "target_height_m": float, "lods": str, "collision": str,
          "max_hulls": int, "texture_size": int, "bake_samples": int, "uv_margin": float,
          "min_part_ratio": float, "save_blend": bool, "views": bool, "texture_only": bool}

TASKS: dict[str, dict] = {}
Q: "queue.Queue[str]" = queue.Queue()


def _probe() -> dict:
    info = {"blender": None, "coacd": False}
    try:
        out = subprocess.run([BLENDER, "-b", "--factory-startup", "--version"], capture_output=True,
                             text=True, timeout=60).stdout
        info["blender"] = next((l.strip() for l in out.splitlines() if l.startswith("Blender")), None)
        code = "import coacd,sys; sys.stdout.write('COACD_OK')"
        out = subprocess.run([BLENDER, "-b", "--factory-startup", "--python-expr", code],
                             capture_output=True, text=True, timeout=60).stdout
        info["coacd"] = "COACD_OK" in out
    except Exception as exc:  # noqa: BLE001
        info["error"] = str(exc)
    return info


PROBE: dict = {}


def _safe(rel: str) -> Path:
    p = (WORK / rel).resolve()
    if WORK not in p.parents and p != WORK:
        raise ValueError(f"路径越界：{rel}")
    return p


def build_cmd(req: dict) -> tuple[list[str], Path]:
    job = _safe(req["job_dir"])
    src = _safe(f"{req['job_dir']}/{req['input']}")
    if not src.is_file():
        raise ValueError(f"输入不存在：{req['input']}")
    name = req["name"]
    if not name.replace("_", "").isalnum():
        raise ValueError("name 只能包含字母数字下划线")
    out = job / "blender"
    cmd = [BLENDER, "-b", "--factory-startup", "-noaudio", "-P", SCRIPT, "--",
           "--input", str(src), "--out-dir", str(out), "--name", name]
    if req.get("concept"):
        c = _safe(f"{req['job_dir']}/{req['concept']}")
        if c.is_file():
            cmd += ["--concept", str(c)]
    for k, v in (req.get("params") or {}).items():
        if k not in PARAMS:
            raise ValueError(f"不支持的参数 {k}")
        flag = "--" + k.replace("_", "-")
        if PARAMS[k] is bool:
            if v:
                cmd.append(flag)
        else:
            cmd += [flag, str(PARAMS[k](v))]
    return cmd, out


def run(tid: str) -> None:
    t = TASKS[tid]
    t.update(status="running", started=time.time())
    log_lines: list[str] = []
    try:
        cmd, out = build_cmd(t["request"])
        out.mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        deadline = time.time() + TIMEOUT
        for line in proc.stdout:   # 逐行收集，便于失败时返回日志
            log_lines.append(line.rstrip())
            if time.time() > deadline:
                proc.kill()
                raise TimeoutError(f"Blender 处理超时（{TIMEOUT:.0f}s）")
        rc = proc.wait()
        t["returncode"] = rc
        rpt = out / "report.json"
        t["report"] = json.loads(rpt.read_text("utf-8")) if rpt.is_file() else None
        ok = rc == 0 and t["report"] and t["report"].get("ok")
        t["status"] = "done" if ok else "failed"
        if not ok:
            t["error"] = (t["report"] or {}).get("error") or f"Blender 退出码 {rc}"
    except Exception as exc:  # noqa: BLE001
        t.update(status="failed", error=f"{type(exc).__name__}: {exc}")
    finally:
        t["duration_s"] = round(time.time() - t["started"], 2)
        t["log_tail"] = log_lines[-80:]
        # 完整日志落盘，方便排查
        try:
            (_safe(t["request"]["job_dir"]) / "blender" / "blender.log").write_text(
                "\n".join(log_lines), "utf-8")
        except Exception:  # noqa: BLE001
            pass


def loop() -> None:
    while True:
        tid = Q.get()
        run(tid)
        # 只保留最近 100 个任务的状态
        for old in sorted(TASKS, key=lambda k: TASKS[k]["created"])[:-100]:
            TASKS.pop(old, None)


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: dict) -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):  # noqa: N802
        pass

    def do_GET(self):  # noqa: N802
        if self.path == "/health":
            return self._send(200, {"status": "ok", "service": "blender", **PROBE,
                                    "queued": Q.qsize(),
                                    "running": [k for k, v in TASKS.items() if v["status"] == "running"]})
        if self.path.startswith("/v1/tasks/"):
            t = TASKS.get(self.path.rsplit("/", 1)[-1])
            if not t:
                return self._send(404, {"detail": "没有这个任务"})
            return self._send(200, {k: v for k, v in t.items()})
        self._send(404, {"detail": "not found"})

    def do_POST(self):  # noqa: N802
        if self.path != "/v1/process":
            return self._send(404, {"detail": "not found"})
        try:
            n = int(self.headers.get("Content-Length", "0"))
            req = json.loads(self.rfile.read(n) or b"{}")
            build_cmd(req)    # 先校验，参数错误同步返回 422
        except (ValueError, KeyError, json.JSONDecodeError) as exc:
            return self._send(422, {"detail": str(exc)})
        tid = f"bl_{uuid.uuid4().hex[:10]}"
        TASKS[tid] = {"task_id": tid, "status": "queued", "request": req, "created": time.time()}
        Q.put(tid)
        self._send(202, TASKS[tid])


if __name__ == "__main__":
    PROBE.update(_probe())
    print(f"[ArtFlow] blender worker 启动 {PROBE}", flush=True)
    threading.Thread(target=loop, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
