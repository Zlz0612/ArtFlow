# orchestrator：纯 CPU 的 FastAPI 服务
ARG BASE_IMAGE=python:3.12.8-slim-bookworm
FROM ${BASE_IMAGE}

ARG PIP_INDEX_URL=https://pypi.org/simple
ARG APT_MIRROR=
ENV PIP_NO_CACHE_DIR=1 PIP_INDEX_URL=${PIP_INDEX_URL} PYTHONUNBUFFERED=1

# P7 report.py 用 matplotlib 画图，图里有中文：装一个小的中文字体（文泉驿微米黑，约 5MB）
RUN if [ -n "$APT_MIRROR" ]; then       sed -i "s#deb.debian.org#${APT_MIRROR}#g" /etc/apt/sources.list.d/debian.sources;     fi  && apt-get update  && apt-get install -y --no-install-recommends fonts-wqy-microhei  && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY pytest.ini .
COPY app ./app
COPY tests ./tests

EXPOSE 8765
HEALTHCHECK --interval=10s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8765/health', timeout=4); sys.exit(0)"

CMD ["uvicorn", "--factory", "app.main:create_default_app", "--host", "0.0.0.0", "--port", "8765"]
