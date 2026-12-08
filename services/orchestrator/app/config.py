"""从环境变量读取配置。所有值由 compose 注入（来源：档位文件 + .env + 脚本探测的 runtime.env）。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _env(name: str, default: str) -> str:
    value = os.environ.get(name, "").strip()
    return value or default


@dataclass(frozen=True)
class Settings:
    comfyui_url: str
    db_path: Path
    exchange_dir: Path
    workflows_dir: Path
    # 机器信息：写进每条耗时记录，方便跨机器对比
    machine: str
    gpu_name: str
    gpu_vram_mb: int
    profile: str
    # 冒烟出图参数（来自档位文件）
    smoke_ckpt: str
    smoke_width: int
    smoke_height: int
    smoke_steps: int
    smoke_timeout_s: float
    # ---- P2 概念图 / 贴图（有默认值，测试里可以只给上面的字段）----
    refs_dir: Path = Path("/refs")
    image_family: str = "sdxl"            # 档位文件里的 IMAGE_MODEL_FAMILY
    image_ckpt: str = "sd_xl_base_1.0.safetensors"
    controlnet_file: str = "controlnet-union-sdxl-promax.safetensors"
    ipadapter_file: str = "ip-adapter-plus_sdxl_vit-h.safetensors"
    clip_vision_file: str = "CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors"
    gen_width: int = 1024
    gen_height: int = 1024
    gen_steps: int = 25
    job_timeout_s: float = 1200.0
    poll_s: float = 1.0
    # ---- P3 图生 3D ----
    # meshgen 可以是本机容器，也可以是团队的高配 GPU 服务器（同一个镜像）；token 为空表示不鉴权
    meshgen_url: str = "http://meshgen:8190"
    meshgen_token: str = ""
    blender_url: str = "http://blender:8191"
    work_dir: Path = Path("/work")          # 与 blender 容器共享的工作卷
    mesh_timeout_s: float = 1800.0
    # ---- P6 批量出图 / 审核 ----
    # 审核链接里用的地址：浏览器从宿主机访问（Dify 在容器里调 orchestrator 用 host.docker.internal，但链接给人看）
    public_url: str = "http://127.0.0.1:8765"
    import_lease_s: float = 600.0        # UE 领取导入任务的租约；编辑器崩了 10 分钟后别人可以接手

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            comfyui_url=_env("COMFYUI_URL", "http://comfyui:8188").rstrip("/"),
            db_path=Path(_env("ARTFLOW_DB_PATH", "/data/artflow.db")),
            exchange_dir=Path(_env("ARTFLOW_EXCHANGE_DIR", "/exchange")),
            workflows_dir=Path(_env("ARTFLOW_WORKFLOWS_DIR", "/workflows")),
            machine=_env("ARTFLOW_MACHINE", "unknown"),
            gpu_name=_env("ARTFLOW_GPU_NAME", "unknown"),
            gpu_vram_mb=int(_env("ARTFLOW_GPU_VRAM_MB", "0")),
            profile=_env("ARTFLOW_PROFILE_NAME", "unknown"),
            smoke_ckpt=_env("SMOKE_CKPT_FILE", "sd_xl_base_1.0.safetensors"),
            smoke_width=int(_env("SMOKE_WIDTH", "1024")),
            smoke_height=int(_env("SMOKE_HEIGHT", "1024")),
            smoke_steps=int(_env("SMOKE_STEPS", "20")),
            smoke_timeout_s=float(_env("SMOKE_TIMEOUT_S", "900")),
            refs_dir=Path(_env("ARTFLOW_REFS_DIR", "/refs")),
            image_family=_env("IMAGE_MODEL_FAMILY", "sdxl"),
            image_ckpt=_env("IMAGE_CKPT_FILE", "sd_xl_base_1.0.safetensors"),
            controlnet_file=_env("CONTROLNET_FILE", "controlnet-union-sdxl-promax.safetensors"),
            ipadapter_file=_env("IPADAPTER_FILE", "ip-adapter-plus_sdxl_vit-h.safetensors"),
            clip_vision_file=_env("CLIP_VISION_FILE", "CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors"),
            gen_width=int(_env("GEN_WIDTH", "1024")),
            gen_height=int(_env("GEN_HEIGHT", "1024")),
            gen_steps=int(_env("GEN_STEPS", "25")),
            job_timeout_s=float(_env("JOB_TIMEOUT_S", "1200")),
            meshgen_url=_env("MESHGEN_URL", "http://meshgen:8190").rstrip("/"),
            meshgen_token=os.environ.get("MESHGEN_API_TOKEN", "").strip(),
            blender_url=_env("BLENDER_URL", "http://blender:8191").rstrip("/"),
            work_dir=Path(_env("ARTFLOW_WORK_DIR", "/work")),
            mesh_timeout_s=float(_env("MESH_TIMEOUT_S", "1800")),
            public_url=_env("ARTFLOW_PUBLIC_URL", "http://127.0.0.1:8765").rstrip("/"),
            import_lease_s=float(_env("IMPORT_LEASE_S", "600")),
        )
