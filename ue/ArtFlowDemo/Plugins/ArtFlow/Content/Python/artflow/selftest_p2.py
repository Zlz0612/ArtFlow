"""P2 端到端自测：在打开的编辑器里跑一遍「选中模型 → 截图 → 生成 → 导入」，结果写 JSON。

生成是异步的（编辑器不能被阻塞），所以分两步：
    start()   摆测试网格、发起概念图 + 贴图两个任务，立即返回
    （任务结束后由 slate tick 回调自动校验，写 Saved/ArtFlow/p2_selftest.json）
Run-ArtFlow.ps1 -Mode UETest -Phase P2 会调用 start()，然后轮询这个 JSON 文件。

校验项：
    1. 两个任务都 done，资产落在 /Game/ArtFlow/Generated/<日期>/<job_id>/
    2. 每张贴图带齐 ArtFlow.Prompt / Seed / Workflow / JobId，Seed 与请求一致
    3. 贴图设置按用途正确（_N 为 TC_NORMALMAP 且非 sRGB，_ORM 为 TC_MASKS）
    4. 贴图任务生成 MI_<Asset>，父材质为 M_ArtFlow_Prop，三个贴图参数都接上
    5. 导入后的 P1 规范检查 0 Error 0 Warning
    6. orchestrator 里该 job 同时有服务端步骤和 ue_* 步骤的耗时记录
    7. Undo 一次能撤销贴图任务导入后的贴图设置修改（ORM 的 LOD 组），Redo 恢复
       （metadata 在 UE 5.8 的 Python API 下不进事务，不在撤销范围内，见 importers/generated.py）
贴图任务在概念图任务提交到服务端之后才提交：服务端串行执行，保证贴图任务最后导入，Undo 校验才确定。
"""

from __future__ import annotations

import json
import os
import time

import unreal

from . import client, generate

RESULT_FILE = os.path.join(unreal.Paths.project_saved_dir(), "ArtFlow", "p2_selftest.json")
TEST_LABEL = "ArtFlowP2Test"
CONCEPT_SEED, TEXTURE_SEED = 20261207, 1207
_STATE: dict = {}


def _write(data: dict) -> None:
    os.makedirs(os.path.dirname(RESULT_FILE), exist_ok=True)
    with open(RESULT_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _sub():
    return unreal.get_editor_subsystem(unreal.EditorActorSubsystem)


def _spawn_test_meshes() -> list:
    sub = _sub()
    for a in sub.get_all_level_actors():
        if a.get_actor_label().startswith(TEST_LABEL):
            sub.destroy_actor(a)
    actors = []
    with unreal.ScopedEditorTransaction("ArtFlow P2 selftest meshes"):
        for i, (path, loc, scale) in enumerate((
                ("/Engine/BasicShapes/Cube", (5000, 0, 50), (1.2, 0.8, 0.6)),
                ("/Engine/BasicShapes/Cylinder", (5000, 0, 110), (0.5, 0.5, 0.6)),
                ("/Engine/BasicShapes/Sphere", (5000, 0, 165), (0.35, 0.35, 0.35)))):
            a = sub.spawn_actor_from_object(unreal.load_asset(path), unreal.Vector(*loc))
            a.set_actor_scale3d(unreal.Vector(*scale))
            a.set_actor_label(f"{TEST_LABEL}{i}")
            actors.append(a)
    return actors


def _cleanup_meshes() -> None:
    sub = _sub()
    for a in sub.get_all_level_actors():
        if a.get_actor_label().startswith(TEST_LABEL):
            sub.destroy_actor(a)


def _undo() -> bool:
    if hasattr(unreal, "ToolsetLibrary") and hasattr(unreal.ToolsetLibrary, "undo_transaction"):
        # can_redo=True：保留在重做栈里，下面才能 Redo（默认 False 会把这条记录直接丢掉）
        return bool(unreal.ToolsetLibrary.undo_transaction(True))
    unreal.SystemLibrary.execute_console_command(None, "TRANSACTION UNDO")
    return True


def _redo() -> bool:
    # ToolsetLibrary 只有 undo，没有 redo，用编辑器控制台命令
    unreal.SystemLibrary.execute_console_command(None, "TRANSACTION REDO")
    return True


def start(timeout_s: float = 1500) -> dict:
    """发起自测，立即返回；结果异步写到 RESULT_FILE。"""
    _write({"status": "running", "started": time.time()})
    actors = _spawn_test_meshes()
    _sub().set_selected_level_actors(actors)
    texture = generate.GenerationRun("texture", {"prompt": "rough sandstone tiles", "asset": "P2TestSandstone",
                                                 "seed": TEXTURE_SEED})

    def _after_concept_submitted(run) -> None:
        if run.job_id and texture.state == "init":
            texture.start()
        elif run.state in ("failed", "cancelled") and texture.state == "init":
            texture.start()

    concept = generate.start_concept(
        "concept art of a stylized stone lantern with a glowing orb, game prop, painterly",
        asset="P2TestLantern", style_ref="placeholder", seed=CONCEPT_SEED, on_status=_after_concept_submitted)
    runs = {"concept": concept, "texture": texture}
    _STATE.update(runs=runs, t0=time.time(), timeout=timeout_s, handle=None)
    _STATE["handle"] = unreal.register_slate_post_tick_callback(_tick)
    return {"result_file": RESULT_FILE}


def _tick(_delta: float) -> None:
    runs = _STATE["runs"]
    done = all(r.state in ("done", "failed", "cancelled") for r in runs.values())
    timed_out = time.time() - _STATE["t0"] > _STATE["timeout"]
    if not done and not timed_out:
        return
    unreal.unregister_slate_post_tick_callback(_STATE["handle"])
    try:
        result = _verify(runs, timed_out)
    except Exception as exc:  # noqa: BLE001
        result = {"status": "finished", "ok": False, "error": f"{type(exc).__name__}: {exc}"}
    _cleanup_meshes()
    _write(result)
    unreal.log(f"[ArtFlow] P2 自测{'通过' if result.get('ok') else '未通过'}：{RESULT_FILE}")


def _check(checks: list, name: str, ok: bool, detail="") -> None:
    checks.append({"check": name, "pass": bool(ok), "detail": detail})


def _verify(runs: dict, timed_out: bool) -> dict:
    eal = unreal.EditorAssetLibrary
    checks: list[dict] = []
    summary = {}
    _check(checks, "未超时", not timed_out)
    for kind, run in runs.items():
        _check(checks, f"{kind} 任务完成", run.state == "done", f"{run.state}: {run.message}")
        if run.state != "done" or not run.import_result:
            continue
        res = run.import_result
        summary[kind] = {"job_id": run.job_id, "elapsed_s": round(run.elapsed_s, 1), "folder": res["folder"],
                         "assets": res["assets"],
                         "ue_steps": {t["step"]: t["duration_s"] for t in run.timings}}
        _check(checks, f"{kind} 目录规范", res["folder"].startswith("/Game/ArtFlow/Generated/")
               and res["folder"].endswith(run.job_id), res["folder"])
        seed = str(CONCEPT_SEED if kind == "concept" else TEXTURE_SEED)
        for path in res["assets"]:
            asset = unreal.load_asset(path)
            tags = {str(k): v for k, v in eal.get_metadata_tag_values(asset).items()}
            need = ("ArtFlow.Prompt", "ArtFlow.Seed", "ArtFlow.Workflow", "ArtFlow.JobId")
            _check(checks, f"metadata {path.rsplit('/', 1)[-1]}",
                   all(tags.get(k) for k in need) and tags["ArtFlow.Seed"] == seed
                   and tags["ArtFlow.JobId"] == run.job_id, {k: tags.get(k, "")[:40] for k in need})
            if isinstance(asset, unreal.Texture2D):
                cs = str(asset.get_editor_property("compression_settings"))
                srgb = asset.get_editor_property("srgb")
                if path.endswith("_N"):
                    _check(checks, "法线贴图设置", "NORMALMAP" in cs and not srgb, f"{cs} srgb={srgb}")
                elif path.endswith("_ORM"):
                    _check(checks, "ORM 贴图设置", "MASKS" in cs and not srgb, f"{cs} srgb={srgb}")
                else:
                    _check(checks, f"颜色贴图设置 {path.rsplit('/', 1)[-1]}", srgb, f"{cs} srgb={srgb}")
            if isinstance(asset, unreal.MaterialInstanceConstant):
                parent = asset.get_editor_property("parent")
                params = {str(t.parameter_info.name) for t in asset.get_editor_property("texture_parameter_values")}
                _check(checks, "MI 父材质与贴图参数",
                       parent and parent.get_name() == "M_ArtFlow_Prop" and {"BaseColor", "Normal", "ORM"} <= params,
                       f"{parent.get_name() if parent else None} {sorted(params)}")
        counts = (res.get("validation") or {}).get("counts") or {}
        _check(checks, f"{kind} 导入后规范检查 0 Error 0 Warning",
               counts.get("error") == 0 and counts.get("warning") == 0, counts)
        job = client.get_json(f"/jobs/{run.job_id}", timeout=5)   # 自测里同步请求一次没关系
        steps = {t["step"] for t in job["timings"]}
        _check(checks, f"{kind} 耗时记录（服务端 + UE）",
               "comfyui_generate" in steps and {"ue_upload", "ue_fetch", "ue_import"} <= steps,
               sorted(steps))
        summary[kind]["server_steps"] = {t["step"]: t["duration_s"] for t in job["timings"]
                                         if not t["step"].startswith("ue_")}
        summary[kind]["total_server_s"] = job["total_server_s"]

    # Undo / Redo：贴图任务最后导入，它的「改贴图设置」事务应该是撤销栈顶
    tex_run = runs["texture"]
    if tex_run.state == "done":
        orm_path = next((p for p in tex_run.import_result["assets"] if p.endswith("_ORM")), None)
        orm = unreal.load_asset(orm_path)
        before = str(orm.get_editor_property("lod_group"))
        _undo()
        after_undo = str(orm.get_editor_property("lod_group"))
        _redo()
        after_redo = str(orm.get_editor_property("lod_group"))
        _check(checks, "Undo 撤销导入后的贴图设置，Redo 恢复",
               "SPECULAR" in before and after_undo != before and after_redo == before,
               {"before": before, "after_undo": after_undo, "after_redo": after_redo})
        eal.save_directory(tex_run.import_result["folder"], only_if_is_dirty=True, recursive=True)

    ok = all(c["pass"] for c in checks)
    return {"status": "finished", "ok": ok, "checks": checks, "summary": summary,
            "failed": [c for c in checks if not c["pass"]]}
