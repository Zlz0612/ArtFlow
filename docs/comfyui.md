# ComfyUI 工作流、节点与模型版本（P2）

> 本页只记「用了什么、版本是多少」，原理与取舍见 [concept_texture.md](concept_texture.md)。

## 1. 选型结论（按 docs/environment.md 的显存档位）

| 档位 | 显存 | 本阶段实际使用 | 说明 |
|---|---|---|---|
| low | ≤ 10 GB（办公室 RTX 2080 SUPER 8 GB） | **SDXL base 1.0 + ControlNet Union promax + IPAdapter Plus（ViT-H）**，ComfyUI `--lowvram` | 已实测 |
| mid / high | 12–24 GB | 同上（**Flux fp8 未实现**） | `IMAGE_MODEL_FAMILY=flux-fp8` 时 orchestrator 自动回退 SDXL，并把回退原因写进任务 metadata 的 `ArtFlow.Note` |

Flux 暂缓的原因：Flux 的 ControlNet Union / IPAdapter 生态在 8 GB 卡上跑不动，办公室机器无法验证；家里机器到位后再补 `concept_flux.json`，接口和 UE 侧不需要改。

## 2. 镜像与自定义节点

| 组件 | 版本 | 位置 |
|---|---|---|
| ComfyUI | `v0.9.2`（`.env` 的 `COMFYUI_REF`） | `services/comfyui/Dockerfile` |
| 镜像 tag | `artflow/comfyui:${COMFYUI_REF}-cu128-p4` | `services/compose.yaml` |
| ComfyUI_IPAdapter_plus | commit `a0f451a5113cf9becb0847b92884cb10cbdec0ef`（构建参数 `IPADAPTER_REF`，地址 `IPADAPTER_GIT_URL` 可换镜像） | Dockerfile 里 clone 后删掉 `.git` |
| artflow_nodes（自写） | 随仓库 | `services/comfyui/custom_nodes/artflow_nodes/` |

`artflow_nodes` 提供两个节点：

| 节点 | 作用 | 实现要点 |
|---|---|---|
| `ArtFlowCircularModel` | UNet 所有 Conv2d 改成环形填充，生成的图左右 / 上下可无缝平铺 | `ModelPatcher.clone()` + `add_object_patch`，打的是浅拷贝的 Conv2d，**不污染缓存里的原始 checkpoint**，同一个 ckpt 接着跑概念图不受影响 |
| `ArtFlowCircularVAE` | VAE 解码器同样改环形填充，否则解码时边缘还会出缝 | VAE 对象浅拷贝，`patcher` 单独 clone 后打补丁 |

## 3. 模型文件（`-Mode Models` 按档位清单下载到 named volume `artflow_models`）

清单：`services/models/manifests/{low,mid,high}.txt`，第 4 列是落盘文件名（ComfyUI 里显示的名字）。下载走 `.env` 的 `HF_ENDPOINT`（hf-mirror）。

| 用途 | 来源（repo / 文件） | 落盘 | 大小（字节） | sha256 |
|---|---|---|---|---|
| 底模 | `stabilityai/stable-diffusion-xl-base-1.0` / `sd_xl_base_1.0.safetensors` | `checkpoints/sd_xl_base_1.0.safetensors` | 6,938,078,334 | （P0 已下载，见 environment.md） |
| 贴图底模（写实） | `RunDiffusion/Juggernaut-XL-v9` / `Juggernaut-XL_v9_RunDiffusionPhoto_v2.safetensors` | `checkpoints/`（同名） | 7,105,348,188 | `c9e3e68f89b8e38689e1097d4be4573cf308de4e3fd044c64ca697bdb4aa8bca` |
| 贴图底模（手绘风格化） | `Lykon/dreamshaper-xl-v2-turbo` / `DreamShaperXL_Turbo_v2_1.safetensors` | `checkpoints/`（同名） | 6,939,220,250 | `4496b36d48bfd7cfe4e5dbce3485db567bcefa2bef7238d290dbd45612125083` |
| ControlNet | `xinsir/controlnet-union-sdxl-1.0` / `diffusion_pytorch_model_promax.safetensors` | `controlnet/controlnet-union-sdxl-promax.safetensors` | 2,513,342,408 | `9fae2e50cb431bfcbe05822b59ec2228df545ef27f711dea8949e9f4ed9f7cdc` |
| IPAdapter | `h94/IP-Adapter` / `sdxl_models/ip-adapter-plus_sdxl_vit-h.safetensors` | `ipadapter/ip-adapter-plus_sdxl_vit-h.safetensors` | 847,517,512 | `3f5062b8400c94b7159665b21ba5c62acdcd7682262743d7f2aefedef00e6581` |
| CLIP Vision | `h94/IP-Adapter` / `models/image_encoder/model.safetensors` | `clip_vision/CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors` | 2,528,373,448 | `6ca9667da1ca9e0b0f75e46bb030f7e011f44f86cbfb8d5a36590fcd7507b030` |

两个贴图底模的许可（以各自的模型页为准）：Juggernaut XL v9 是 CreativeML OpenRAIL-M，模型页另外写明用于付费 API 服务需要单独授权；DreamShaper XL Turbo 是 OpenRAIL++。商用前由项目负责人确认。

orchestrator 每个任务开始前做 preflight：`/object_info` 查节点和模型是否存在，缺节点提示 `-Mode Build`，缺模型提示 `-Mode Models`，不会把任务丢给 ComfyUI 再失败。

## 4. 工作流（API 格式，`services/comfyui/workflows/`）

JSON 顶层的 `_meta_artflow` 是说明字段，orchestrator 构建时剥掉。节点 id 固定，`app/workflows.py` 按 id 填参数。

### 4.1 `concept_sdxl.json`：概念图

| id | 节点 | 默认参数 |
|---|---|---|
| 1 | CheckpointLoaderSimple | `sd_xl_base_1.0.safetensors` |
| 2 / 3 | CLIPTextEncode | 正向 / 负向 prompt |
| 10 / 11 / 12 | LoadImage | 深度 / 线稿 / 风格参考 |
| 20 | ControlNetLoader | `controlnet-union-sdxl-promax.safetensors` |
| 21 / 22 | SetUnionControlNetType | `depth` / `canny/lineart/anime_lineart/mlsd` |
| 23 | ControlNetApplyAdvanced（深度） | strength 0.7，end 0.8 |
| 24 | ControlNetApplyAdvanced（线稿） | strength 0.5，end 0.6 |
| 30 / 31 | IPAdapterModelLoader / CLIPVisionLoader | 见上表 |
| 32 | IPAdapterAdvanced | weight 0.6，weight_type `style transfer`，embeds_scaling `V only`；占位图时权重降到 0.3 |
| 40 | EmptyLatentImage | 1024×1024 |
| 41 | KSampler | dpmpp_2m / karras，25 步，cfg 6 |
| 42 / 43 | VAEDecode / SaveImage | |

动态改图：
- 没有风格参考（`style_ref="none"`）时删掉 30/31/32 节点，模型直接接 KSampler。
- `normal_strength > 0` 时追加 50/51/52（法线 ControlNet，Union 类型 `normal`），默认 0 不加：深度 + 线稿已经约束住形体，多一路 ControlNet 在 8 GB 卡上更慢；法线这一路还没做过对比测试。

### 4.2 `texture_sdxl.json`：无缝贴图

| id | 节点 | 默认参数 |
|---|---|---|
| 1 | CheckpointLoaderSimple | 同上 |
| 2 / 3 | CLIPTextEncode | prompt 前自动加 `TEXTURE_HINT`（`seamless tileable texture, top-down orthographic view, flat even lighting, `） |
| 5 | ArtFlowCircularModel | |
| 6 | ArtFlowCircularVAE | |
| 7 | EmptyLatentImage | 1024×1024 |
| 8 | KSampler | dpmpp_2m / karras，25 步，cfg 6.5 |
| 9 / 10 | VAEDecode（vae 来自 6）/ SaveImage | |

法线 / 粗糙度 / AO 不在 ComfyUI 里做，由 orchestrator `app/pbr.py` 从 albedo 推导（见 concept_texture.md）。
