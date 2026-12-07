#!/usr/bin/env bash
# ComfyUI 启动脚本：模型目录指向 named volume（/models），输出 / 输入 / 用户数据放 /data。
# 显存模式由档位文件里的 COMFYUI_VRAM_ARGS 决定（--lowvram / --normalvram / --highvram）。
set -euo pipefail

mkdir -p /models/checkpoints /models/controlnet /models/clip_vision /models/ipadapter \
         /models/loras /models/vae /models/diffusion_models /models/text_encoders \
         /data/output /data/input /data/user

echo "[ArtFlow] ComfyUI 启动，显存参数: ${COMFYUI_VRAM_ARGS:-<默认>}"

# shellcheck disable=SC2086
exec python main.py \
  --listen 0.0.0.0 --port 8188 \
  --extra-model-paths-config /opt/artflow/extra_model_paths.yaml \
  --output-directory /data/output \
  --input-directory /data/input \
  --user-directory /data/user \
  --database-url sqlite:////data/user/comfyui.db \
  ${COMFYUI_VRAM_ARGS:-} "$@"
