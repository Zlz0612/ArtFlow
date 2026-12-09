# meshgen：图生 3D 服务（Hunyuan3D-2）

> 管线整体（Blender 处理、贴图、UE 入库）见 [mesh_pipeline.md](mesh_pipeline.md)。本页只讲 meshgen 服务本身：选型、显存、部署。

## 1. 选型：按显存选 Hunyuan3D 版本

| 档位（`config/profiles/*.env`） | 显存 | 模型 | Offload | 模型常驻 |
|---|---|---|---|---|
| low | < 12 GB（办公室 RTX 2080 SUPER 8 GB） | `tencent/Hunyuan3D-2mini` / `hunyuan3d-dit-v2-mini-turbo`（0.6B） | `module`（子模型轮流进显存） | 否（`MESHGEN_KEEP_LOADED=false`，跑完释放给 ComfyUI） |
| mid | 12–20 GB | 同上 | `auto` → 不 offload | 否 |
| high | ≥ 20 GB / 独立服务器 | `tencent/Hunyuan3D-2` / `hunyuan3d-dit-v2-0-turbo`（1.1B） | 不 offload | 是 |

- 只用**形体（shape）模型**，不用官方的 Paint 贴图模型。Paint 官方要求 16 GB 以上，而且贴图走的是多视角扩散，8 GB 卡跑不了。贴图改由 Blender 把概念图投影烘焙到低模上（见 mesh_pipeline.md）。
- 用 turbo（步数蒸馏）版本加 FlashVDM 的 turbo VAE：默认 5 步就能出形，octree 分辨率 256。
- hy3dgen 代码固定在 commit `f8db63096c8282cb27354314d896feba5ba6ff8a`，基础镜像 `pytorch/pytorch:2.9.1-cuda12.8-cudnn9-runtime`，依赖版本全部写死在 `services/meshgen/requirements.txt`。
- 模型下载走 `HF_ENDPOINT`（国内可以设成 hf-mirror），放在 named volume `artflow_models` 的 `/models/hy3dgen/<repo>/<subfolder>`。清单在 `services/models/manifests/*.txt`，由 `Run-ArtFlow.ps1 -Mode Models` 下载。low 档实测下载 3.82 GB（DiT）+ 0.41 GB（VAE）。

### 为什么自己做 module offload

官方的 `low_vram_mode` 只对贴图模型生效，形体管线没有。我们在 `app/offload.py` 里包了一层 `GpuSlot`：

- conditioner（DINOv2-giant）、DiT、VAE 三个子模型平时放在 CPU。
- 调用 `forward` 时才搬进显存，用完搬回去，同一时刻显存里只有一个子模型。

代价是每次生成多 1–2 秒的搬运时间，换来峰值显存从约 6 GB 降到 2.5 GB。这样 8 GB 卡在 UE 编辑器开着的情况下也能跑。

## 2. 实测（2026-12-08，RTX 2080 SUPER 8 GB，UE 5.8 编辑器同时开着，low 档）

| 任务 | meshgen 合计 | 加载模型 | 扩散生成 | 后处理（去浮块 / 简化到 20 万面） | 抠图 | 峰值显存（allocated / reserved） |
|---|---|---|---|---|---|---|
| 冒烟：木桶（首次，含 u2net 下载 176 MB） | 101.2 s | 29.0 s | 8.4 s | 10.5 s | 首次下载约 50 s | 2453 / 2594 MB |
| 验收：弹药箱（硬表面），第 1 / 3 轮 | 47.8 / 45.0 s | 28.7 / 25.7 s | 5.9 / 6.3 s | 9.6 / 11.0 s | rembg 2.5 / 0.9 s | 2452 / 2590 MB |
| 验收：树桩（有机物），第 1 / 3 轮 | 58.1 / 44.9 s | 28.6 / 25.0 s | 8.6 / 5.3 s | 14.1 / 12.0 s | rembg 0.7 / 0.7 s | 2452 / 2590 MB |
| 验收：板条椅（带开孔），第 1 / 3 轮 | 39.4 / 30.6 s | 28.9 / 22.1 s | 5.9 / 4.7 s | 1.9 / 1.2 s | rembg 0.6 / 0.6 s | 2452 / 2590 MB |

- 数字来自 `GET /v1/tasks/{id}` 返回的 stats（`torch.cuda.max_memory_allocated / reserved`），orchestrator 把它们写进了 `meshgen_generate` 步骤的 note。
- **加载占了一半以上的时间。** low 档为了把显存让给 ComfyUI，每个任务结束都卸载模型。如果 GPU 只给 meshgen 用，设 `MESHGEN_KEEP_LOADED=true`，单次预计能降到 15–25 秒（未实测）。
- 后处理耗时随原始网格复杂度变化。树桩的根须面多，去浮块和简化都更慢。
- 任务结束后，`nvidia-smi` 看到的设备占用约 2.9 GB。其中包括 UE 编辑器自己的显存，不全是 meshgen 的。

## 3. 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 后端、模型、offload 模式、显存、队列长度、是否需要 token |
| POST | `/v1/generate` | multipart：`image`（PNG/JPG）+ `params`（JSON：seed / steps / guidance_scale / octree_resolution / num_chunks / max_faces / remove_floaters）+ `bg_mode`（auto / alpha / flood / rembg / none） |
| GET | `/v1/tasks/{id}` | 状态 + stats |
| GET | `/v1/tasks/{id}/mesh.glb`、`/input.png` | 结果网格、抠图后的输入 |
| POST | `/v1/tasks/{id}/cancel`、`/v1/free` | 取消；立即卸载模型 |

**抠图顺序：**

1. 输入图自带 alpha 就直接用。
2. 边框颜色均匀、偏白（std < 12 且最小值 > 200）时，从边框做泛洪填充：用 `scipy.ndimage.label` 取和边框连通的背景，零模型、零显存。
3. 都不满足时用 rembg u2net（CPU，模型在 `/models/rembg`）。

SDXL 出的「白底」图往往带渐变灰底，实测三张验收图都走了 rembg。

## 4. 用别人的高配服务器生成（远程部署）

同一个镜像既能本机跑，也能部署到组里的 GPU 服务器。orchestrator 只认 `MESHGEN_URL`。

**服务器上**（Linux + Docker + NVIDIA Container Toolkit）：

```bash
cd services/meshgen
cp server.env.example server.env      # 填 MESHGEN_API_TOKEN（长随机串）、模型选择
docker compose -f compose.server.yaml --env-file server.env up -d --build
```

**美术机 `.env`**：

```ini
MESHGEN_URL=http://<服务器 IP>:8190
MESHGEN_API_TOKEN=<同一个 token>
```

然后执行 `.\scripts\Run-ArtFlow.ps1 -Mode Run`：

- 脚本看到 `MESHGEN_URL` 是远程地址，就不在本机启动 meshgen 容器（已经在跑的会停掉）。
- 启动时打印正在使用的远程地址。
- `-Mode Smoke` 会检查远程 `/health` 是否可达，并跑一个真实的 P3 任务。token 不对时，提交任务会返回 401，orchestrator 的报错会提示检查 `MESHGEN_API_TOKEN`。

ComfyUI 也可以用同样的方式指向远程（`COMFYUI_URL`）。

**注意：**

- 远程地址如果是本机的其他容器或服务，要写 `http://host.docker.internal:<port>`，不能写 `127.0.0.1`。orchestrator 在容器里，`127.0.0.1` 指的是容器自己。
- token 只做最基本的访问控制（Bearer）。跨公网部署时应放在内网，或前面加 HTTPS 反向代理。
- 服务器只做「图 → 网格」。Blender 处理、贴图打包和导入仍在本机进行，所以服务器不需要装 Blender，美术机也不需要大显存。

## 5. 已知限制

- **许可证**：Hunyuan3D-2 使用腾讯混元 3D 社区许可证，有适用地域和用户规模限制。商用或对外发布资产前，先读模型仓库的 LICENSE 并找法务确认。作品集演示不受影响。
- **只出形体，不出贴图**：见第 1 节。贴图质量取决于概念图投影，正面以外的面是外推出来的。
- **单视角输入**：背面、底面是模型猜的。概念图用正视图、白底、整个物体都在画面里。三分之四视角对出模本身更友好（能看到深度），但后续 Blender 是正面平行投影上色，斜视角会让颜色错位（见 mesh_pipeline.md 第 5 节失败案例 2），所以 2026-12-09 起统一用正视图。
- **复现性**：同一台机器、同一 seed，三轮验收的面数和包围盒完全一致。换显卡或驱动后，CUDA 卷积的数值差异可能让网格有细微不同，这一点未测试。
- 第一次启动要下载 u2net（176 MB）。离线环境要先用 `-Mode Models` 准备好。
