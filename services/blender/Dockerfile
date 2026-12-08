# blender：无头网格处理（减面 / UV / 烘焙 / 碰撞 / LOD / 导出 FBX），纯 CPU。
# 基础镜像复用 orchestrator 的 python:3.12.8-slim-bookworm（worker.py 只用标准库）。
ARG BASE_IMAGE=python:3.12.8-slim-bookworm
FROM ${BASE_IMAGE}

ARG APT_MIRROR=
ARG PIP_INDEX_URL=https://pypi.org/simple
# Blender 官方 Linux 二进制，版本锁定 4.2 LTS；国内可换 https://mirrors.aliyun.com/blender/release/...
ARG BLENDER_URL=https://download.blender.org/release/Blender4.2/blender-4.2.9-linux-x64.tar.xz
ARG COACD_VERSION=1.0.7

ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1

RUN if [ -n "$APT_MIRROR" ]; then \
      sed -i "s#deb.debian.org#${APT_MIRROR}#g" /etc/apt/sources.list.d/debian.sources; \
    fi \
 && apt-get update \
 && apt-get install -y --no-install-recommends curl xz-utils ca-certificates \
      libx11-6 libxi6 libxxf86vm1 libxfixes3 libxrender1 libxkbcommon0 libsm6 libice6 \
      libgl1 libegl1 libgomp1 \
 && rm -rf /var/lib/apt/lists/*

RUN mkdir -p /opt/blender \
 && curl -fSL "${BLENDER_URL}" -o /tmp/blender.tar.xz \
 && tar -xJf /tmp/blender.tar.xz -C /opt/blender --strip-components=1 \
 && rm /tmp/blender.tar.xz \
 && /opt/blender/blender -b --factory-startup --version | head -1

# CoACD（凸分解碰撞）装进 Blender 自带的 Python；装不上不影响其他功能（会退化为按连通块求凸包）
RUN BPY=$(ls /opt/blender/4.*/python/bin/python3.*) \
 && $BPY -m ensurepip \
 && ($BPY -m pip install --no-cache-dir -i "${PIP_INDEX_URL}" "coacd==${COACD_VERSION}" \
     || echo "[ArtFlow] coacd 安装失败，decomp 碰撞将退化")

COPY scripts /opt/artflow/scripts
COPY worker.py /opt/artflow/worker.py

ENV BLENDER_BIN=/opt/blender/blender BLENDER_WORK_DIR=/work
HEALTHCHECK --interval=15s --timeout=5s --start-period=60s --retries=5 \
  CMD curl -fsS http://127.0.0.1:8191/health > /dev/null || exit 1
CMD ["python", "/opt/artflow/worker.py"]
