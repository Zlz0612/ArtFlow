"""P3 端到端自测：在打开的编辑器里跑一遍「概念图 → 图生 3D → Blender → 导入 → 规范检查」，结果写 JSON。

生成是异步的（编辑器不能被阻塞），所以分两步：
    start()   准备概念图并发起图生 3D 任务，立即返回
    （任务结束后由 slate tick 回调自动校验，写 Saved/ArtFlow/p3_selftest.json）
Run-ArtFlow.ps1 -Mode UETest -Phase P3 会调用 start()，然后轮询这个 JSON 文件。

概念图来源：start(image_path=...) 指定；不指定时先让 orchestrator 用 ComfyUI 出一张白底木桶图（/smoke/comfyui）。

校验项：
    1. 任务 done，资产落在 /Game/ArtFlow/Generated/<日期>/<job_id>/
    2. SM_ 网格：LOD 数 = 1 + len(lods)，面数逐级递减，LOD0 不超过目标面数
    3. 有 UCX 凸包碰撞；高度 ≈ 目标高度（±3%），Pivot 在底部中心（min.z ≈ 0）
    4. MI 父材质 M_ArtFlow_Prop，BaseColor / Normal / ORM 都接上，并挂在网格材质槽 0
    5. 法线贴图：TC_NORMALMAP、非 sRGB、不翻 G（服务端已转 DirectX），metadata NormalConvention=directx
    6. 导入后的 P1 规范检查 0 Error 0 Warning
    7. orchestrator 里有 meshgen_generate / blender_process / ue_import 等耗时记录
    8. Undo 撤销「贴图设置 / MI / 材质槽」事务（槽 0 不再是 MI），Redo 恢复
"""

from __future__ import annotations

import json
import os
import time

import unreal

from . import client, generate

RESULT_FILE = os.path.join(unreal.Paths.project_saved_dir(), "ArtFlow", "p3_selftest.json")
SEED, TARGET_TRIS, HEIGHT_M, LODS = 20261208, 3000, 1.0, [0.5, 0.25]
SMOKE_PROMPT = ("a single wooden barrel with iron hoops, game prop, centered, whole object in view, "
                "front view, straight-on orthographic, eye level, plain white background, soft studio lighting, no shadow")
_STATE: dict = {}


def _write(data: dict) -> None:
    os.makedirs(os.path.dirname(RESULT_FILE), exist_ok=True)
    with open(RESULT_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _undo() -> bool:
    if hasattr(unreal, "ToolsetLibrary") and hasattr(unreal.ToolsetLibrary, "undo_transaction"):
        return bool(unreal.ToolsetLibrary.undo_transaction(True))
    unreal.SystemLibrary.execute_console_command(None, "TRANSACTION UNDO")
    return True


def _redo() -> bool:
    unreal.SystemLibrary.execute_console_command(None, "TRANSACTION REDO")
    return True


def start(image_path: str | None = None, timeout_s: float = 1800) -> dict:
    """发起自测，立即返回；结果异步写到 RESULT_FILE。"""
    _write({"status": "running", "started": time.time()})
    _STATE.update(run=None, t0=time.time(), timeout=timeout_s, handle=None, error=None, concept=None)
    params = {"asset": "P3TestBarrel", "prompt": SMOKE_PROMPT, "seed": SEED, "target_tris": TARGET_TRIS,
              "target_height_m": HEIGHT_M, "lods": LODS, "collision": "convex", "texture_size": 512,
              "bake_samples": 8}

    def _go(path: str) -> None:
        _STATE["run"] = generate.GenerationRun("mesh", {**params, "image_path": path}).start()

    if image_path:
        _go(image_path)
    else:
        def _concept_done(r: dict) -> None:
            if not r["ok"]:
                _STATE["error"] = f"ComfyUI 出概念图失败：{r['error']}"
                return
            _STATE["concept"] = r["value"]
            _go(os.path.join(client.exchange_dir(), *r["value"]["image"].split("/")))

        client.run_async(lambda: client.post_json("/smoke/comfyui", {"prompt": SMOKE_PROMPT, "seed": SEED},
                                                  timeout=900), _concept_done, name="ArtFlowP3Concept")
    _STATE["handle"] = unreal.register_slate_post_tick_callback(_tick)
    return {"result_file": RESULT_FILE}


def _tick(_delta: float) -> None:
    run = _STATE["run"]
    done = _STATE["error"] or (run is not None and run.state in ("done", "failed", "cancelled"))
    timed_out = time.time() - _STATE["t0"] > _STATE["timeout"]
    if not done and not timed_out:
        return
    unreal.unregister_slate_post_tick_callback(_STATE["handle"])
    try:
        result = _verify(run, timed_out)
    except Exception as exc:  # noqa: BLE001
        result = {"status": "finished", "ok": False, "error": f"{type(exc).__name__}: {exc}"}
    _write(result)
    unreal.log(f"[ArtFlow] P3 自测{'通过' if result.get('ok') else '未通过'}：{RESULT_FILE}")


def _check(checks: list, name: str, ok: bool, detail="") -> None:
    checks.append({"check": name, "pass": bool(ok), "detail": detail})


def _verify(run, timed_out: bool) -> dict:
    eal = unreal.EditorAssetLibrary
    checks: list[dict] = []
    _check(checks, "未超时", not timed_out)
    if _STATE["error"]:
        _check(checks, "概念图", False, _STATE["error"])
    if run is None or run.state != "done" or not run.import_result:
        _check(checks, "任务完成", False, f"{getattr(run, 'state', None)}: {getattr(run, 'message', '')}")
        return {"status": "finished", "ok": False, "checks": checks, "failed": [c for c in checks if not c["pass"]]}
    _check(checks, "任务完成", True, run.job_id)
    res = run.import_result
    _check(checks, "目录规范", res["folder"].startswith("/Game/ArtFlow/Generated/") and res["folder"].endswith(run.job_id),
           res["folder"])

    mesh = unreal.load_asset(res["mesh"])
    lod_tris = res["lod_tris"]
    _check(checks, "网格命名 SM_", mesh.get_name().startswith("SM_"), mesh.get_name())
    _check(checks, f"LOD 数 = {1 + len(LODS)}，面数递减",
           len(lod_tris) == 1 + len(LODS) and all(a > b for a, b in zip(lod_tris, lod_tris[1:])), lod_tris)
    _check(checks, "LOD0 不超过目标面数", lod_tris[0] <= TARGET_TRIS, f"{lod_tris[0]} / {TARGET_TRIS}")
    _check(checks, "UCX 凸包碰撞", res["collision"]["convex"] >= 1, res["collision"])
    bbox = mesh.get_bounding_box()
    height = float(bbox.max.z - bbox.min.z)
    _check(checks, "高度 ≈ 目标高度（±3%）", abs(height - HEIGHT_M * 100) <= HEIGHT_M * 3, res["size_cm"])
    _check(checks, "Pivot 在底部中心", abs(float(bbox.min.z)) < 0.5
           and abs(float(bbox.max.x + bbox.min.x)) < 2 and abs(float(bbox.max.y + bbox.min.y)) < 2,
           {"min": [round(float(getattr(bbox.min, a)), 1) for a in "xyz"],
            "max": [round(float(getattr(bbox.max, a)), 1) for a in "xyz"]})

    mi = next((unreal.load_asset(p) for p in res["assets"] if p.rsplit("/", 1)[-1].startswith("MI_")), None)
    parent = mi.get_editor_property("parent") if mi else None
    params = {str(t.parameter_info.name) for t in mi.get_editor_property("texture_parameter_values")} if mi else set()
    _check(checks, "MI 父材质与贴图参数",
           parent is not None and parent.get_name() == "M_ArtFlow_Prop" and {"BaseColor", "Normal", "ORM"} <= params,
           f"{parent.get_name() if parent else None} {sorted(params)}")
    slot0 = mesh.get_material(0)
    _check(checks, "网格材质槽 0 = MI", mi is not None and slot0 == mi, slot0.get_name() if slot0 else None)

    normal = next((unreal.load_asset(p) for p in res["assets"] if p.endswith("_N")), None)
    if normal is not None:
        cs = str(normal.get_editor_property("compression_settings"))
        flip = normal.get_editor_property("flip_green_channel")
        conv = eal.get_metadata_tag(normal, "ArtFlow.NormalConvention")
        _check(checks, "法线贴图 DirectX 约定、不翻 G",
               "NORMALMAP" in cs and not normal.get_editor_property("srgb") and not flip and conv == "directx",
               f"{cs} flip={flip} convention={conv}")
    else:
        _check(checks, "法线贴图存在", False)
    _check(checks, "网格 metadata JobId", eal.get_metadata_tag(mesh, "ArtFlow.JobId") == run.job_id)

    counts = (res.get("validation") or {}).get("counts") or {}
    _check(checks, "导入后规范检查 0 Error 0 Warning", counts.get("error") == 0 and counts.get("warning") == 0,
           {"counts": counts, "issues": (res.get("validation") or {}).get("issues", [])[:10]})

    job = client.get_json(f"/jobs/{run.job_id}", timeout=5)   # 自测里同步请求一次没关系
    steps = {t["step"] for t in job["timings"]}
    need = {"meshgen_generate", "blender_process", "texture_pack", "ue_upload", "ue_fetch", "ue_import"}
    _check(checks, "耗时记录（服务端 + UE）", need <= steps, sorted(steps))

    # Undo / Redo：导入里最后一个事务是「贴图设置 / MI / 材质槽」，P1 扫描只读不进撤销栈
    before = slot0.get_name() if slot0 else None
    _undo()
    after_undo = mesh.get_material(0)
    after_undo = after_undo.get_name() if after_undo else None
    _redo()
    after_redo = mesh.get_material(0)
    after_redo = after_redo.get_name() if after_redo else None
    _check(checks, "Undo 撤销材质槽赋值，Redo 恢复", after_undo != before and after_redo == before,
           {"before": before, "after_undo": after_undo, "after_redo": after_redo})
    eal.save_directory(res["folder"], only_if_is_dirty=True, recursive=True)

    summary = {"job_id": run.job_id, "elapsed_s": round(run.elapsed_s, 1), "folder": res["folder"],
               "lod_tris": lod_tris, "size_cm": res["size_cm"], "collision": res["collision"],
               "ue_import_steps_s": res.get("steps_s"), "total_server_s": job.get("total_server_s"),
               "steps": {t["step"]: t["duration_s"] for t in job["timings"]},
               "concept": _STATE.get("concept")}
    ok = all(c["pass"] for c in checks)
    return {"status": "finished", "ok": ok, "checks": checks, "summary": summary,
            "failed": [c for c in checks if not c["pass"]]}
