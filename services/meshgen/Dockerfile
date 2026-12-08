# meshgen：图生 3D（Hunyuan3D-2mini-turbo 形体生成）
# 和 comfyui 用同一个基础镜像（PyTorch 2.9.1 + CUDA 12.8，sm_75 / sm_120 通用），层可以复用。
ARG BASE_IMAGE=pytorch/pytorch:2.9.1-cuda12.8-cudnn9-runtime
FROM ${BASE_IMAGE}

ARG APT_MIRROR=
ARG PIP_INDEX_URL=https://pypi.org/simple
ARG HY3DGEN_GIT_URL=https://github.com/Tencent-Hunyuan/Hunyuan3D-2.git
ARG HY3DGEN_REF=f8db63096c8282cb27354314d896feba5ba6ff8a

ENV DEBIAN_FRONTEND=noninteractive PIP_NO_CACHE_DIR=1 PIP_INDEX_URL=${PIP_INDEX_URL} PYTHONUNBUFFERED=1

RUN if [ -n "$APT_MIRROR" ]; then \
      sed -i "s#http://[a-z.]*ubuntu.com#http://${APT_MIRROR}#g" /etc/apt/sources.list; \
    fi \
 && apt-get update \
 && apt-get install -y --no-install-recommends git curl ca-certificates libgl1 libglib2.0-0 \
      libopengl0 libglu1-mesa libgomp1 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
COPY requirements.txt .
# pymeshlab 的 IO / 过滤插件依赖 libOpenGL.so.0（libopengl0），缺了会报「Unknown format for load: ply」
RUN pip install -r requirements.txt \
 && python -c "import torch; print('torch', torch.__version__, torch.version.cuda)" \
 && python -c "import pymeshlab, tempfile; ms = pymeshlab.MeshSet(); ms.create_sphere(); f = tempfile.mktemp(suffix='.ply'); ms.save_current_mesh(f); ms.load_new_mesh(f); print('pymeshlab ply ok')"

# hy3dgen 源码锁定 commit；只用 shapegen 子包，不编译贴图用的 custom_rasterizer，也不 pip install（避免拉 gradio）
RUN git clone "${HY3DGEN_GIT_URL}" /opt/Hunyuan3D-2 \
 && git -C /opt/Hunyuan3D-2 checkout --quiet "${HY3DGEN_REF}" \
 && rm -rf /opt/Hunyuan3D-2/.git /opt/Hunyuan3D-2/assets
ENV PYTHONPATH=/opt/Hunyuan3D-2 \
    HY3DGEN_MODELS=/models/hy3dgen \
    U2NET_HOME=/models/rembg

COPY pytest.ini .
COPY app ./app
COPY tests ./tests

EXPOSE 8190
HEALTHCHECK --interval=15s --timeout=5s --start-period=60s --retries=5 \
  CMD curl -fsS http://127.0.0.1:8190/health > /dev/null || exit 1

CMD ["uvicorn", "--factory", "app.server:create_default_app", "--host", "0.0.0.0", "--port", "8190"]
