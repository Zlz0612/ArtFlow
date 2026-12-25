"""P5 冒烟测试：Agent 工具注册是否完整 + Toolset 单元测试全部通过。结果写 Saved/ArtFlow/p5_selftest.json。

Run-ArtFlow.ps1 -Mode UETest -Phase P5 会调用 run()（同步，约 1 分钟）。

校验项：
    1. 5 个 ArtFlow Toolset 都在 ToolsetRegistry 里，工具总数 ≥ 30
    2. 每个工具的说明（描述 + 参数说明，两版引擎拆分方式不同）合计 ≥ 40 字，写给 LLM 的描述里写清了「能不能撤销」
    3. 直接改资产 / 场景的工具都有 dry_run 参数；批量工具都有对应的 plan_* 工具
    4. toolsets.tests 的全部单元测试通过（查询、写操作 + Ctrl+Z、plan → execute → revert、生成请求参数校验）
"""

from __future__ import annotations

import io
import json
import os
import sys
import time

import unreal

from . import toolsets

RESULT_FILE = os.path.join(unreal.Paths.project_saved_dir(), "ArtFlow", "p5_selftest.json")

# 会直接改资产 / 场景的工具：必须有 dry_run
WRITE_TOOLS = {
    "set_mi_scalar", "set_mi_vector", "set_mi_texture", "generate_lods", "set_nanite", "add_simple_collision",
    "set_lightmap_uv", "set_texture_settings", "place_assets_in_grid", "set_actor_transforms",
    "randomize_transforms", "snap_actors_to_ground", "replace_actor_mesh", "set_actor_material", "delete_actors",
}
PLAN_TOOLS = {"plan_set_mi_params", "plan_mesh_batch", "plan_fix_folder", "plan_place_in_grid", "plan_actor_batch",
              "execute_plan", "revert_plan"}
UNDO_WORDS = ("撤销", "Ctrl+Z", "undo")


def _tools() -> list[dict]:
    out = []
    for cls in toolsets.toolset_classes():
        schema = json.loads(unreal.ToolsetRegistry.get_toolset_json_schema(cls.static_class()) or "{}")
        for t in schema.get("tools", []):
            params = t.get("inputSchema") or t.get("input_schema") or t.get("parameters") or {}
            props = params.get("properties") or {}
            out.append({"toolset": cls.__name__, "name": t.get("name", ""),
                        "description": t.get("description", ""),
                        # 5.8 把 docstring 的 Args 整段留在描述里，5.9 拆到各参数的 description
                        "param_docs": "".join(str(p.get("description") or "") for p in props.values()),
                        "params": sorted(props)})
    return out


def _short(name: str) -> str:
    return name.rsplit(".", 1)[-1]


def run() -> dict:
    t0 = time.perf_counter()
    out: dict = {"ok": False, "checks": {}}
    tools = _tools()
    names = {_short(t["name"]) for t in tools}
    toolset_names = {t["toolset"] for t in tools}

    c = out["checks"]
    c["registered"] = {"pass": len(tools) >= 30 and len(toolset_names) == 5,
                       "tools": len(tools), "toolsets": sorted(toolset_names)}
    short_desc = [t["name"] for t in tools if len((t["description"] + t["param_docs"]).strip()) < 40]
    c["descriptions"] = {"pass": not short_desc, "too_short": short_desc}
    write = [t for t in tools if _short(t["name"]) in WRITE_TOOLS]
    no_dry = [t["name"] for t in write if "dry_run" not in t["params"]]
    no_undo_doc = [t["name"] for t in write if not any(w in t["description"] for w in UNDO_WORDS)]
    c["write_tools"] = {"pass": len(write) == len(WRITE_TOOLS) and not no_dry and not no_undo_doc,
                        "found": len(write), "missing_dry_run": no_dry, "missing_undo_doc": no_undo_doc,
                        "missing": sorted(WRITE_TOOLS - names)}
    c["plan_tools"] = {"pass": PLAN_TOOLS <= names, "missing": sorted(PLAN_TOOLS - names)}

    # 单元测试：输出捕获进结果文件，同时照常打印
    from .toolsets import tests
    buf, old = io.StringIO(), sys.stdout
    sys.stdout = buf
    try:
        passed = tests.run(verbosity=1)
    finally:
        sys.stdout = old
    log = buf.getvalue()
    print(log[-3000:])
    c["unit_tests"] = {"pass": bool(passed), "tail": log.strip().splitlines()[-3:]}

    out["ok"] = all(v["pass"] for v in c.values())
    out["duration_s"] = round(time.perf_counter() - t0, 1)
    os.makedirs(os.path.dirname(RESULT_FILE), exist_ok=True)
    with open(RESULT_FILE, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    return out
