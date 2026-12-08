"""把 Python 代码 / 文件发到正在运行的 UE 编辑器里执行（开发与回归测试用）。

执行环境：PowerShell（Windows），用 UE 自带的 Python 运行，不依赖全局 Python：
    & "$env:UE_ROOT\\Engine\\Binaries\\ThirdParty\\Python3\\Win64\\python.exe" scripts\\ue_exec.py -c "import artflow; print(artflow.__version__)"
    & ...python.exe scripts\\ue_exec.py -f scripts\\ue_p1_test.py

前提：工程开启了 Python Remote Execution（DefaultEngine.ini 里 bRemoteExecution=True，只绑定 127.0.0.1），编辑器已打开。
协议实现直接用引擎自带的 remote_execution.py（PythonScriptPlugin/Content/Python）。
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path


def find_engine_root() -> Path:
    env = os.environ.get("UE_ROOT")
    if env:
        return Path(env)
    # 本脚本由引擎自带 python.exe 运行时：.../Engine/Binaries/ThirdParty/Python3/Win64/python.exe
    exe = Path(sys.executable).resolve()
    for parent in exe.parents:
        if (parent / "Engine" / "Plugins").is_dir():
            return parent
    raise SystemExit("找不到 UE 安装目录：请设置环境变量 UE_ROOT（例如 G:\\EPIC\\UE_5.8）")


def load_remote_execution():
    root = find_engine_root()
    mod_dir = root / "Engine" / "Plugins" / "Experimental" / "PythonScriptPlugin" / "Content" / "Python"
    sys.path.insert(0, str(mod_dir))
    import remote_execution  # noqa: E402

    return remote_execution


def run(command: str, timeout: float, project: str = "ArtFlowDemo") -> int:
    re_mod = load_remote_execution()
    remote = re_mod.RemoteExecution()
    remote.start()
    try:
        # 同时开着别的工程的编辑器时，只连工程名匹配的那个（不再取第一个发现的节点）
        def pick():
            nodes = remote.remote_nodes
            return next((n for n in nodes if not project or n.get("project_name") == project), None)

        deadline = time.time() + timeout
        node = pick()
        while node is None and time.time() < deadline:
            time.sleep(0.2)
            node = pick()
        if node is None:
            seen = [n.get("project_name") for n in remote.remote_nodes]
            print(f"[ue_exec] 没有发现工程 {project} 的编辑器（发现：{seen}）：确认 UE 已打开、"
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
    ap.add_argument("--project", default="ArtFlowDemo", help="只连这个工程的编辑器；传空字符串表示取第一个")
    args = ap.parse_args()
    if args.file:
        command = str(Path(args.file).resolve()).replace("\\", "/")
        return run(command, args.timeout, args.project)
    return run(args.code, args.timeout, args.project)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
