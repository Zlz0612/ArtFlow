# Dify（P6 需求单工作流）

自托管 Dify **1.20.0**（官方 docker compose），端口 **8090**，只绑 127.0.0.1。原理和取舍见 [docs/dify_workflow.md](../../docs/dify_workflow.md)。

```
services/dify/
├─ upstream/               官方仓库 docker/ 目录（tag 1.20.0，原样复制，升级时整体替换）
├─ compose.override.yaml   ArtFlow 的差异：固定镜像版本、数据放 named volume、端口只绑 127.0.0.1
├─ dify.env.template       根配置模板 → 首次启动生成 upstream/.env（随机密钥，不提交）
├─ artflow_workflow.yml    工作流 DSL（导入 Dify 用）
├─ build_dsl.py            生成上面的 DSL：代码节点来自 nodes/*.py，提示词和 schema 在这里
├─ nodes/                  代码节点源码（校验 schema / 拼请求 / 解析响应），有单元测试
├─ schema/props.schema.json  LLM 输出的固定 JSON schema
└─ tests/                  python -m unittest discover -s services/dify/tests
```

## 启动 / 停止 / 清理

执行环境：PowerShell（Windows），在仓库根目录。

| 操作 | 命令 | 说明 |
|---|---|---|
| 启动 | `.\scripts\Run-ArtFlow.ps1 -Mode DifyUp` | 首次会生成 `upstream/.env`、拉约 3–4GB 镜像；等到 `/console/api/setup` 能访问为止 |
| 停止 | `.\scripts\Run-ArtFlow.ps1 -Mode DifyDown` | 保留数据卷：账号、工作流、模型 Key 都还在 |
| 日志 | `.\scripts\Run-ArtFlow.ps1 -Mode DifyLogs` | |
| 清理 | `.\scripts\Run-ArtFlow.ps1 -Mode DifyClean` | **删除 Dify 全部数据卷**（账号 / 工作流 / Key / 运行记录），要输入 `yes`；`-Force` 跳过确认。镜像保留 |

WSL bash 下对应 `scripts/run.sh dify-up | dify-down | dify-clean | dify-logs`。

Dify 是独立的 compose 项目 `artflow-dify`，和 ArtFlow 主服务（`artflow`）互不影响：`-Mode Stop` 不会停 Dify，反之亦然。

## 和官方部署的差异（都在 compose.override.yaml / dify.env.template）

1. **镜像版本固定**：官方 compose 里 `busybox` / `nginx` / `ubuntu/squid` 用的是 `latest`，这里固定为 `busybox:1.38.0`、`nginx:1.31.10`、`ubuntu/squid:6.6-24.04_beta`（后者是 2026-12-08 时 latest 对应的版本）。Dify 自己的镜像由 upstream 固定在 1.20.0。
2. **数据放 named volume**：`dify_db`（Postgres）、`dify_redis`、`dify_storage`、`dify_plugin`、`dify_sandbox_deps`。官方默认绑定到 `./volumes/`，在 Windows 上就是 E 盘 NTFS，Postgres 又慢又容易出权限问题。
3. **不起向量库**：`COMPOSE_PROFILES=postgresql,collaboration`。这个工作流不用知识库，省 1–2GB 内存。实测整套 Dify 常驻约 3.6GB。
4. **端口**：nginx `127.0.0.1:8090`、HTTPS `127.0.0.1:8453`、插件调试 `127.0.0.1:5003`。避开 Unreal MCP 的 8000。
5. **SSRF 白名单**：Dify 的 HTTP 请求节点都经过 squid 代理，默认拒绝一切内网地址。`SSRF_PROXY_ALLOW_PRIVATE_DOMAINS=host.docker.internal` 只放行宿主机（orchestrator 在宿主机的 8765）。实测：`host.docker.internal:8765` 200，`192.168.1.1` 403。
6. 插件安装用的 pip 源跟随仓库 `.env` 的 `PIP_INDEX_URL`（国内可换清华源）。

## 首次使用（作者手动）

1. 浏览器打开 <http://127.0.0.1:8090/install>，创建管理员账号。
2. 右上角头像 → 设置 → 模型供应商：安装 **DeepSeek** 插件，填 API Key（或者你常用的供应商，见下面「换模型」）。
3. 工作室 → 导入 DSL 文件 → 选 `services/dify/artflow_workflow.yml`。
4. 打开工作流，点一下「拆成结构化提示词」节点，确认模型那里没有红色感叹号；右上角「发布」。
5. 「访问 API」→ 右上角「API 密钥」→ 创建，把 `app-xxxx` 填进仓库根目录 `.env` 的 `DIFY_APP_KEY=`。
6. 验证：`python scripts\dify_smoke.py --quick`，或者在 Dify 里点「运行」，需求单写「需要 2 个中世纪酒馆道具」。

**换模型**：DSL 默认 `langgenius/deepseek/deepseek` 的 `deepseek-v4-flash`（2026-12 的 DeepSeek 插件已不再列出 `deepseek-chat`，导入后会报 `Model deepseek-chat not exist`）。用通义、Kimi 或 OpenAI 兼容接口时，导入后在 LLM 节点里换模型即可，提示词和校验不用改。要求只有一个：能稳定输出 JSON。

## 改工作流

- 改提示词 / 节点代码：改 `build_dsl.py` 或 `nodes/*.py` → `python services/dify/build_dsl.py` → 在 Dify 里重新导入（同名应用会新建一个，删掉旧的即可）。
- 在 Dify 画布上直接改了：「导出 DSL」覆盖 `artflow_workflow.yml`。两种来源都能导入，提交前跑一次 `services/dify/tests`。
