#!/usr/bin/env bash
# ArtFlow 一键脚本（WSL bash / Linux 版，与 Run-ArtFlow.ps1 对应）。
# 执行环境：WSL bash（需要 Docker Desktop 的 WSL 集成）或带 NVIDIA Container Toolkit 的 Linux。
# 用法：scripts/run.sh <build|models|run|smoke|stop|logs|doctor|bench|report|dify-up|dify-down|dify-clean|dify-logs>
#       scripts/run.sh bench [RUN_ID] [--tier simple] [--only s01,c02] [--resume]   （只跑服务端，不含 UE 导入）
# 说明：UE 相关检查（-WithUE）只在 PowerShell 版里有，因为 UE 编辑器在 Windows 上。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE_FILE="$REPO_ROOT/services/compose.yaml"
STATE_DIR="$REPO_ROOT/.artflow"
RUNTIME_ENV="$STATE_DIR/runtime.env"
DOT_ENV="$REPO_ROOT/.env"
CUDA_PROBE_IMAGE="pytorch/pytorch:2.9.1-cuda12.8-cudnn9-runtime"

step() { printf '\033[36m[ArtFlow] %s\033[0m\n' "$*"; }
ok()   { printf '\033[32m[ArtFlow]   OK   %s\033[0m\n' "$*"; }
bad()  { printf '\033[31m[ArtFlow]   FAIL %s\033[0m\n' "$*"; }

env_get() {  # env_get KEY DEFAULT：从 .env 读值
  local v
  v="$(grep -E "^$1=" "$DOT_ENV" 2>/dev/null | tail -n1 | cut -d= -f2- | tr -d '\r' || true)"
  echo "${v:-$2}"
}

init_runtime() {
  if [[ ! -f "$DOT_ENV" ]]; then
    cp "$REPO_ROOT/.env.example" "$DOT_ENV"
    step "没有 .env，已从 .env.example 复制一份，请检查 ARTFLOW_MACHINE / EXCHANGE_DIR。"
  fi
  local line
  line="$(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits | head -n1)"
  GPU_NAME="$(echo "${line%,*}" | xargs)"
  GPU_VRAM="$(echo "${line##*,}" | xargs)"
  PROFILE="$(env_get ARTFLOW_PROFILE auto)"
  if [[ "$PROFILE" == "auto" ]]; then
    if (( GPU_VRAM < 12000 )); then PROFILE=low
    elif (( GPU_VRAM < 20000 )); then PROFILE=mid
    else PROFILE=high; fi
  fi
  PROFILE_FILE="$REPO_ROOT/config/profiles/$PROFILE.env"
  mkdir -p "$STATE_DIR"
  printf '# 由 run.sh 自动生成\nARTFLOW_GPU_NAME=%s\nARTFLOW_GPU_VRAM_MB=%s\nARTFLOW_PROFILE_RESOLVED=%s\n' \
    "$GPU_NAME" "$GPU_VRAM" "$PROFILE" > "$RUNTIME_ENV"

  # .env 里写的是 Windows 路径（E:\...），在 WSL 里转成 /mnt/e/...；shell 环境变量优先于 --env-file
  local ex; ex="$(env_get EXCHANGE_DIR 'E:\ArtFlow\exchange')"
  if [[ "$ex" =~ ^[A-Za-z]:\\ ]] && command -v wslpath >/dev/null; then ex="$(wslpath -u "$ex")"; fi
  export EXCHANGE_DIR="$ex"
  mkdir -p "$EXCHANGE_DIR"
  step "机器=$(env_get ARTFLOW_MACHINE "$(hostname)")  GPU=$GPU_NAME ${GPU_VRAM}MiB  档位=$PROFILE"
}

compose() {
  docker compose -f "$COMPOSE_FILE" --env-file "$PROFILE_FILE" --env-file "$DOT_ENV" \
    --env-file "$RUNTIME_ENV" "$@"
}

# 本机要启动的服务：.env 里填了 COMFYUI_URL / MESHGEN_URL 时，对应生成服务在远端，本机不启动
local_services() {
  local svc=()
  [[ -z "$(env_get COMFYUI_URL '')" ]] && svc+=(comfyui)
  [[ -z "$(env_get MESHGEN_URL '')" ]] && svc+=(meshgen)
  echo "${svc[*]} blender orchestrator"
}

orch_url() { echo "http://127.0.0.1:$(env_get ORCHESTRATOR_PORT 8765)"; }

do_run() {
  local svc; svc="$(local_services)"
  step "启动 $svc，等待健康检查"
  # shellcheck disable=SC2086
  compose up -d --wait --wait-timeout 600 $svc
  ok "orchestrator $(orch_url)/health"
}

do_smoke() {
  local fails=0
  do_run || { bad "服务启动失败"; exit 1; }
  if out="$(compose exec -T comfyui python -c 'import torch;print(torch.cuda.is_available(), torch.cuda.get_device_name(0))')" \
     && [[ "$out" == True* ]]; then ok "容器内 GPU: $out"; else bad "容器内 GPU: ${out:-}"; fails=$((fails+1)); fi
  if out="$(compose exec -T orchestrator pytest 2>&1 | grep -E 'passed|failed|error' | tail -n1)" && [[ "$out" == *passed* && "$out" != *failed* ]]; then
    ok "单元测试: $out"; else bad "单元测试: $out"; fails=$((fails+1)); fi
  if out="$(curl -fsS "$(orch_url)/health")" && [[ "$out" == *'"ok":true'* ]]; then
    ok "健康检查: ComfyUI 可达"; else bad "健康检查: ${out:-}"; fails=$((fails+1)); fi
  step "ComfyUI 冒烟出图（可能需要几分钟）"
  if out="$(curl -fsS -X POST -H 'Content-Type: application/json' -d '{}' --max-time 1800 "$(orch_url)/smoke/comfyui")"; then
    img="$(echo "$out" | python3 -c 'import json,sys;print(json.load(sys.stdin)["image"])')"
    if [[ -f "$EXCHANGE_DIR/$img" ]]; then ok "出图: $EXCHANGE_DIR/$img"; else bad "出图文件不存在: $img"; fails=$((fails+1)); fi
  else bad "出图失败: ${out:-}"; fails=$((fails+1)); fi
  if out="$(curl -fsS "$(orch_url)/health")" && [[ "$out" == *'"blender":{"ok":true'* ]]; then
    ok "blender 可达"; else bad "blender 不可达"; fails=$((fails+1)); fi
  step "P3 图生 3D 真实任务（约 3–6 分钟）"
  if out="$(compose exec -T orchestrator python -m app.p3_smoke 2>&1 | grep '^{' | tail -n1)" && [[ "$out" == *'"status": "done"'* ]]; then
    ok "P3 图生 3D: $(echo "$out" | head -c 300)"; else bad "P3 图生 3D: ${out:-}"; fails=$((fails+1)); fi
  step "P4 特效序列帧真实任务（约 1–2 分钟）"
  if out="$(compose exec -T orchestrator python -m app.p4_smoke 2>&1 | grep '^{' | tail -n1)" && [[ "$out" == *'"status": "done"'* ]]; then
    ok "P4 特效序列帧: $(echo "$out" | head -c 300)"; else bad "P4 特效序列帧: ${out:-}"; fails=$((fails+1)); fi
  (( fails == 0 )) && ok "冒烟测试全部通过" || { bad "冒烟测试 $fails 项失败"; exit 1; }
}

do_doctor() {
  docker version --format 'Docker Engine {{.Server.Version}}' && ok "Docker"
  docker compose version --short | sed 's/^/Compose /'
  docker run --rm --gpus all "$CUDA_PROBE_IMAGE" nvidia-smi --query-gpu=name,memory.total --format=csv,noheader \
    && ok "容器内 GPU 直通" || bad "容器内 GPU 直通"
  df -h "$REPO_ROOT" | tail -n1
}

# ---------------------------------------------------------------- Dify（P6）
DIFY_DIR="$REPO_ROOT/services/dify"
DIFY_ENV="$DIFY_DIR/upstream/.env"

dify_init_env() {  # 首次运行：由模板生成 upstream/.env，随机密钥只在本机
  [[ -f "$DIFY_ENV" ]] && return
  local pip; pip="$(env_get PIP_INDEX_URL '')"; [[ "$pip" == "https://pypi.org/simple" ]] && pip=""
  while IFS= read -r line || [[ -n "$line" ]]; do
    while [[ "$line" == *__RANDOM__* ]]; do line="${line/__RANDOM__/$(openssl rand -hex 32)}"; done
    printf '%s\n' "${line/__PIP_MIRROR__/$pip}"
  done < "$DIFY_DIR/dify.env.template" > "$DIFY_ENV"
  step "已生成 $DIFY_ENV"
}

dify_compose() {
  docker compose -p artflow-dify --project-directory "$DIFY_DIR/upstream" \
    -f "$DIFY_DIR/upstream/docker-compose.yaml" -f "$DIFY_DIR/compose.override.yaml" --env-file "$DIFY_ENV" "$@"
}

dify_up() {
  dify_init_env
  local port; port="$(grep -E '^EXPOSE_NGINX_PORT=' "$DIFY_ENV" | cut -d= -f2)"; port="${port:-8090}"
  step "启动 Dify 1.20.0 → http://127.0.0.1:$port"
  dify_compose up -d
  for _ in $(seq 1 120); do
    if curl -fsS "http://127.0.0.1:$port/console/api/setup" >/dev/null 2>&1; then ok "Dify 已就绪"; return; fi
    sleep 5
  done
  bad "等待 Dify 超时"; return 1
}

dify_clean() {
  read -r -p "将删除 Dify 全部数据卷（账号 / 工作流 / Key），不可恢复。确认请输入 yes: " ans
  [[ "$ans" == "yes" ]] || { echo "已取消"; return; }
  dify_init_env; dify_compose down -v --remove-orphans
}

do_bench() {  # do_bench [RUN_ID] [app.bench run 的其他参数]
  local run_id="p7_$(date +%Y%m%d_%H%M)_$(env_get ARTFLOW_MACHINE "$(hostname)")"
  if [[ $# -gt 0 && "$1" != --* ]]; then run_id="$1"; shift; fi
  step "基准 $run_id：逐个道具出概念图 → 出模 → Blender（UE 导入只在 PowerShell 版 -Mode Bench -WithUE 里有）"
  compose exec -T orchestrator python -m app.bench run --run-id "$run_id" "$@" || bad "有道具重试后仍失败"
  local dst="$REPO_ROOT/benchmarks/results/p7/$run_id" src="$EXCHANGE_DIR/bench/$run_id"
  [[ -f "$dst/manual_fix.csv" ]] && cp "$dst/manual_fix.csv" "$src/manual_fix.csv"
  compose exec -T orchestrator python -m app.bench export --run-id "$run_id"
  mkdir -p "$dst"
  for f in results.json timings.csv manual_fix.csv ue_import.json; do [[ -f "$src/$f" ]] && cp "$src/$f" "$dst/"; done
  [[ -d "$src/thumbs" ]] && cp -r "$src/thumbs" "$dst/"
  ok "结果已拷到 $dst"
}

MODE="${1:-}"
case "$MODE" in
  dify-up)    dify_up ;;
  dify-down)  dify_init_env; dify_compose down ;;
  dify-clean) dify_clean ;;
  dify-logs)  dify_init_env; dify_compose logs --tail 200 ;;
  build)  init_runtime; compose --profile tools build comfyui meshgen blender orchestrator models ;;
  models) init_runtime; compose --profile tools run --rm models "/manifests/$PROFILE.txt" ;;
  run)    init_runtime; do_run ;;
  smoke)  init_runtime; do_smoke ;;
  stop)   init_runtime; compose down ;;
  logs)   init_runtime; compose logs --tail 200 ;;
  doctor) init_runtime; do_doctor ;;
  *) echo "用法: $0 <build|models|run|smoke|stop|logs|doctor|dify-up|dify-down|dify-clean|dify-logs>"; exit 2 ;;
esac
