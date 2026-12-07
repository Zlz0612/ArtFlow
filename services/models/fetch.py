"""按档位清单下载模型到 named volume（/models）。

用法（容器内）：python fetch.py /manifests/low.txt
清单每行：<repo_id> <repo 内文件路径> <目标子目录> [本地文件名]，# 开头为注释。
本地文件名可省略（默认取 repo 内文件名）；用于把 diffusion_pytorch_model.safetensors 这类通用名改成可读的名字。
已存在且大小一致的文件直接跳过，可以反复执行。
下载源由 HF_ENDPOINT 决定（例如 https://hf-mirror.com）。
"""

from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

from huggingface_hub import HfApi, hf_hub_download

MODELS_ROOT = Path(os.environ.get("MODELS_ROOT", "/models"))


def parse_manifest(path: Path) -> list[tuple[str, str, str, str]]:
    items = []
    for raw in path.read_text("utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        repo, filename, subdir = parts[:3]
        local = parts[3] if len(parts) > 3 else Path(filename).name
        items.append((repo, filename, subdir, local))
    return items


def remote_size(api: HfApi, repo: str, filename: str) -> int | None:
    try:
        info = api.get_paths_info(repo, [filename])
        return info[0].size if info else None
    except Exception as exc:  # 镜像站偶尔不支持该接口，不影响下载
        print(f"[ArtFlow]   查询远端大小失败（忽略）: {exc}")
        return None


def main(manifest: Path) -> int:
    print(f"[ArtFlow] HF_ENDPOINT={os.environ.get('HF_ENDPOINT', '(官方)')}  清单={manifest.name}")
    api = HfApi()
    failed = 0
    for repo, filename, subdir, local in parse_manifest(manifest):
        target = MODELS_ROOT / subdir / local
        size = remote_size(api, repo, filename)
        if target.exists() and (size is None or target.stat().st_size == size):
            print(f"[ArtFlow] 已存在，跳过: {subdir}/{target.name} ({target.stat().st_size / 1e9:.2f} GB)")
            continue
        print(f"[ArtFlow] 下载 {repo}/{filename} -> {subdir}/ "
              f"({size / 1e9:.2f} GB)" if size else f"[ArtFlow] 下载 {repo}/{filename} -> {subdir}/")
        t0 = time.time()
        try:
            cached = hf_hub_download(repo_id=repo, filename=filename,
                                     cache_dir=str(MODELS_ROOT / ".hf_cache"))
            target.parent.mkdir(parents=True, exist_ok=True)
            # 从缓存移到 ComfyUI 认的目录，避免占两份空间
            shutil.move(os.path.realpath(cached), target)
            print(f"[ArtFlow]   完成，用时 {time.time() - t0:.0f}s")
        except Exception as exc:
            failed += 1
            print(f"[ArtFlow]   失败: {type(exc).__name__}: {exc}")
    shutil.rmtree(MODELS_ROOT / ".hf_cache", ignore_errors=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
