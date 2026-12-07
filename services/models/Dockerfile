# 模型下载工具（一次性容器，不常驻）
ARG BASE_IMAGE=python:3.12.8-slim-bookworm
FROM ${BASE_IMAGE}

ARG PIP_INDEX_URL=https://pypi.org/simple
ENV PIP_NO_CACHE_DIR=1 PIP_INDEX_URL=${PIP_INDEX_URL} PYTHONUNBUFFERED=1 \
    HF_HUB_ENABLE_HF_TRANSFER=0

RUN pip install huggingface_hub==0.27.1

WORKDIR /app
COPY fetch.py .
ENTRYPOINT ["python", "fetch.py"]
