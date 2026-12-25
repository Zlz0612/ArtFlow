"""把 Python 代码 / 文件发到正在运行的 UE 编辑器里执行（开发与回归测试用）。

执行环境：PowerShell（Windows），用 UE 自带的 Python 运行，不依赖全局 Python（5.9 的路径是 Python3\\3.13\\Win64）：
    & "$env:UE_ROOT\\Engine\\Binaries\\ThirdParty\\Python3\\Win64\\python.exe" scripts\\ue_exec.py -c "import artflow; print(artflow.__version__)"
    & ...python.exe scripts\\ue_exec.py -f scripts\\ue_p1_test.py

前提：工程开启了 Python Remote Execution（DefaultEngine.ini 里 bRemoteExecution=True，只绑定 127.0.0.1），编辑器已打开。
协议实现直接用引擎自带的 remote_execution.py（PythonScriptPlugin/Content/Python）。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path


def find_engine_root() -> Path:
    env = os.environ.get("UE_ROOT")
    if env:
        return Path(env)
    # 本脚本由引擎自带 python.exe 运行时：.../ThirdParty/Python3/Win64/（5.8）或 .../Python3/3.13/Win64/（5.9）
    exe = Path(sys.executable).resolve()
    for parent in exe.parents:
        if (parent / "Engine" / "Plugins").is_dir():
            return parent
    raise SystemExit("找不到 UE 安装目录：请设置环境变量 UE_ROOT（例如 G:\\EPIC\\UE_5.9）")


def load_remote_execution():
    root = find_engine_root()
    mod_dir = root / "Engine" / "Plugins" / "Experimental" / "PythonScriptPlugin" / "Content" / "Python"
    sys.path.insert(0, str(mod_dir))
    import remote_execution  # noqa: E402

    remote_execution._RemoteExecutionCommandConnection._receive_message = _receive_message(remote_execution)
    return remote_execution


def _receive_message(re_mod):
    """替换引擎自带的收包函数（5.8 / 5.9 相同）：它靠「这次读到的不足 8192 字节」判断收完，
    回复长度刚好是 8192 的整数倍时会一直等下去；一个包分几次到达时又会提前结束。这里收到完整的 JSON 才算完。"""
    def receive(self, expected_type):
        data = b""
        while True:
            part = self._command_channel_socket.recv(65536)
            if not part:
                raise RuntimeError("编辑器在返回结果之前断开了连接")
            data += part
            if not data.rstrip().endswith(b"}"):
                continue
            try:
                json.loads(data.decode("utf-8"))
                break
            except ValueError:   # 还没收全（含 UTF-8 字符被截断）
                continue
        message = re_mod._RemoteExecutionMessage(None, None)
        if message.from_json_bytes(data) and message.passes_receive_filter(self._node_id) \
                and message.type_ == expected_type:
            return message
        raise RuntimeError("编辑器返回的不是有效的执行结果")
    return receive


DEFAULT_PROJECT = "ArtFlowDemo"
PROJECT_DIR = Path(__file__).resolve().parent.parent / "ue" / DEFAULT_PROJECT


def _same_dir(a: str, b: Path) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def run(command: str, timeout: float, project: str = DEFAULT_PROJECT) -> int:
    re_mod = load_remote_execution()
    remote = re_mod.RemoteExecution()
    remote.start()
    try:
        # 同时开着别的工程的编辑器时，只连工程名匹配的那个（不再取第一个发现的节点）。
        # 5.8 / 5.9 两份检出的工程同名，默认工程还要核对目录：测试脚本会删测试资产，不能发错编辑器
        def pick():
            return next((n for n in remote.remote_nodes if not project or (
                n.get("project_name") == project
                and (project != DEFAULT_PROJECT or _same_dir(n.get("project_root", ""), PROJECT_DIR)))), None)

        deadline = time.time() + timeout
        node = pick()
        while node is None and time.time() < deadline:
            time.sleep(0.2)
            node = pick()
        if node is None:
            seen = [f"{n.get('project_name')} @ {n.get('project_root')} (UE {n.get('engine_version')})"
                    for n in remote.remote_nodes]
            where = f"（{PROJECT_DIR}）" if project == DEFAULT_PROJECT else ""
            print(f"[ue_exec] 没有发现工程 {project}{where} 的编辑器（发现：{seen}）：确认打开的是这份检出里的工程、"
                  "工程开启了 Python Remote Execution", file=sys.stderr)
            return 2
        remote.open_command_connection(node["node_id"])
        # ExecuteFile 模式既能执行文件路径，也能执行多行代码字面量
        result = remote.run_command(command, unattended=True, exec_mode=re_mod.MODE_EXEC_FILE)
        for line in result.get("output", []):
            text = line.get("output", "").rstrip("\n")
            stream = sys.stderr if line.get("type") in ("Error", "Warning") else sys.stdout
            print(text, file=stream)
        if not result.get("success"):
            print(f"[ue_exec] 执行失败：{result.get('result')}", file=sys.stderr)
            return 1
        return 0
    finally:
        remote.stop()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("-c", "--code", help="要执行的 Python 代码")
    g.add_argument("-f", "--file", help="要执行的 Python 文件（在编辑器里按文件执行）")
    ap.add_argument("--timeout", type=float, default=8.0, help="发现编辑器的等待秒数")
    ap.add_argument("--project", default=DEFAULT_PROJECT, help="只连这个工程的编辑器；传空字符串表示取第一个")
    args = ap.parse_args()
    if args.file:
        command = str(Path(args.file).resolve()).replace("\\", "/")
        return run(command, args.timeout, args.project)
    return run(args.code, args.timeout, args.project)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
