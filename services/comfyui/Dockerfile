# ComfyUI 服务镜像
# 基础镜像选 PyTorch 2.9.1 + CUDA 12.8：cu128 轮子同时包含 Turing（sm_75，公司 2080S）
# 和 Blackwell（sm_120，家里 5070 Ti）的内核，一份镜像两台机器通用。
ARG BASE_IMAGE=pytorch/pytorch:2.9.1-cuda12.8-cudnn9-runtime
FROM ${BASE_IMAGE}

ARG APT_MIRROR=
ARG PIP_INDEX_URL=https://pypi.org/simple
ARG COMFYUI_GIT_URL=https://github.com/comfyanonymous/ComfyUI.git
ARG COMFYUI_REF=v0.9.2
# 第三方节点：IPAdapter Plus（风格参考），锁定 commit；GitHub 慢时可在 .env 里换镜像地址
ARG IPADAPTER_GIT_URL=https://github.com/cubiq/ComfyUI_IPAdapter_plus.git
ARG IPADAPTER_REF=a0f451a5113cf9becb0847b92884cb10cbdec0ef

ENV DEBIAN_FRONTEND=noninteractive \
    PIP_NO_CACHE_DIR=1 \
    PIP_INDEX_URL=${PIP_INDEX_URL}

RUN if [ -n "$APT_MIRROR" ]; then \
      sed -i "s#http://[a-z.]*ubuntu.com#http://${APT_MIRROR}#g" /etc/apt/sources.list; \
    fi \
 && apt-get update \
 && apt-get install -y --no-install-recommends git curl ca-certificates libgl1 libglib2.0-0 \
 && rm -rf /var/lib/apt/lists/*

RUN git clone --depth 1 --branch "${COMFYUI_REF}" "${COMFYUI_GIT_URL}" /opt/ComfyUI

WORKDIR /opt/ComfyUI

# 去掉 requirements 里的 torch 系列，避免 pip 把基础镜像里的 CUDA 版 torch 换掉
RUN grep -v -E '^(torch|torchvision|torchaudio)([<>=~! ]|$)' requirements.txt > /tmp/requirements.notorch.txt \
 && pip install -r /tmp/requirements.notorch.txt \
 && python -c "import torch; print('torch', torch.__version__, 'cuda', torch.version.cuda, 'arch', torch.cuda.get_arch_list())"

# 第三方节点：按 commit 检出，保证两台机器节点版本一致
RUN git clone "${IPADAPTER_GIT_URL}" /opt/ComfyUI/custom_nodes/ComfyUI_IPAdapter_plus \
 && git -C /opt/ComfyUI/custom_nodes/ComfyUI_IPAdapter_plus checkout --quiet "${IPADAPTER_REF}" \
 && rm -rf /opt/ComfyUI/custom_nodes/ComfyUI_IPAdapter_plus/.git

# ArtFlow 自己的节点（循环填充 / 无缝贴图）
COPY custom_nodes/artflow_nodes /opt/ComfyUI/custom_nodes/artflow_nodes

COPY extra_model_paths.yaml /opt/artflow/extra_model_paths.yaml
COPY entrypoint.sh /opt/artflow/entrypoint.sh
RUN sed -i 's/\r$//' /opt/artflow/entrypoint.sh && chmod +x /opt/artflow/entrypoint.sh

EXPOSE 8188
HEALTHCHECK --interval=15s --timeout=5s --start-period=180s --retries=5 \
  CMD curl -fsS http://127.0.0.1:8188/system_stats > /dev/null || exit 1

ENTRYPOINT ["/opt/artflow/entrypoint.sh"]
