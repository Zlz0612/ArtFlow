"""P4 端到端自测：在打开的编辑器里跑一遍「一句描述 → 序列帧 → Flipbook → MI → Niagara → 预览 Actor」，结果写 JSON。

生成是异步的，分两步：
    start()   发起 /vfx 任务，立即返回
    （任务结束后由 slate tick 回调自动校验，写 Saved/ArtFlow/p4_selftest.json）
Run-ArtFlow.ps1 -Mode UETest -Phase P4 会调用 start()，然后轮询这个 JSON 文件。

校验项：
    1. 任务 done，资产落在 /Game/ArtFlow/Generated/<日期>/<job_id>/VFX/
    2. 图集 T_*_Flipbook_D：2 的幂、≤ 1024、sRGB、Effects 贴图组，metadata 有 JobId / Prompt / Seed / Flipbook
    3. MI 父材质 M_ArtFlow_SubUV，Rows / Cols / Frames / FPS 与 flipbook.json 一致，BlendMode 覆盖为 Additive
    4. NS 是模板的副本：User 参数齐全，SpriteMaterial 指向这个 MI，SpawnRate 等是预设值
    5. 场景里有预览 NiagaraActor，组件资产是这个 NS
    6. 导入后的 P1 规范检查 0 Error 0 Warning
    7. orchestrator 里有 drive_frames / comfyui_generate / flipbook_pack / ue_import 耗时记录
    8. Undo 撤销「摆放特效预览」（Actor 消失），Redo 恢复
"""

from __future__ import annotations

import json
import os
import time

import unreal

from . import client, generate
from .importers import vfx as vfx_importer
from .vfx import niagara

RESULT_FILE = os.path.join(unreal.Paths.project_saved_dir(), "ArtFlow", "p4_selftest.json")
PRESET, ASSET, SEED = "magic_ring", "P4TestRing", 1234
PROMPT = "glowing arcane summoning circle"
_STATE: dict = {}


def _write(data: dict) -> None:
    os.makedirs(os.path.dirname(RESULT_FILE), exist_ok=True)
    with open(RESULT_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def start(frames: int = 8, steps: int = 15, timeout_s: float = 1800) -> dict:
    """发起自测，立即返回。默认 8 帧 15 步（几分钟内出结果）；演示用 16 帧 20 步走 generate.start_vfx。"""
    _write({"status": "running", "started": time.time()})
    _STATE.update(t0=time.time(), timeout=timeout_s, run=None, handle=None)
    _STATE["run"] = generate.start_vfx(PRESET, PROMPT, asset=ASSET, seed=SEED, frames=frames, steps=steps)
    _STATE["handle"] = unreal.register_slate_post_tick_callback(_tick)
    return {"result_file": RESULT_FILE}


def _tick(_delta: float) -> None:
    run = _STATE["run"]
    done = run.state in ("done", "failed", "cancelled")
    timed_out = time.time() - _STATE["t0"] > _STATE["timeout"]
    if not done and not timed_out:
        return
    unreal.unregister_slate_post_tick_callback(_STATE["handle"])
    try:
        result = _verify(run, timed_out)
    except Exception as exc:  # noqa: BLE001
        result = {"status": "finished", "ok": False, "error": f"{type(exc).__name__}: {exc}"}
    _write(result)
    unreal.log(f"[ArtFlow] P4 自测{'通过' if result.get('ok') else '未通过'}：{RESULT_FILE}")


def _check(checks: list, name: str, ok: bool, detail="") -> None:
    checks.append({"check": name, "pass": bool(ok), "detail": detail})


def _find_actor(label: str):
    sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    return next((a for a in sub.get_all_level_actors()
                 if isinstance(a, unreal.NiagaraActor) and a.get_actor_label() == label), None)


def _verify(run, timed_out: bool) -> dict:
    eal = unreal.EditorAssetLibrary
    checks: list[dict] = []
    _check(checks, "未超时", not timed_out)
    if run.state != "done" or not run.import_result:
        _check(checks, "任务完成", False, f"{run.state}: {run.message}")
        return {"status": "finished", "ok": False, "checks": checks, "failed": [c for c in checks if not c["pass"]]}
    _check(checks, "任务完成", True, run.job_id)
    res = run.import_result
    _check(checks, "目录规范 <job>/VFX", res["folder"] == vfx_importer.vfx_folder(run.job_id), res["folder"])
    fb = res.get("flipbook") or {}

    tex = next(unreal.load_asset(p) for p in res["assets"] if p.rsplit("/", 1)[-1].startswith("T_"))
    w, h = tex.blueprint_get_size_x(), tex.blueprint_get_size_y()
    pow2 = all(v > 0 and v & (v - 1) == 0 for v in (w, h))
    lod = str(tex.get_editor_property("lod_group"))
    _check(checks, "图集 2 的幂、≤1024、sRGB、Effects 组",
           pow2 and max(w, h) <= 1024 and tex.get_editor_property("srgb") and "EFFECTS" in lod,
           f"{w}x{h} srgb={tex.get_editor_property('srgb')} {lod}")
    tags = {k: eal.get_metadata_tag(tex, f"ArtFlow.{k}") for k in ("JobId", "Prompt", "Seed", "Workflow", "Flipbook")}
    _check(checks, "图集 metadata", tags["JobId"] == run.job_id and tags["Seed"] == str(SEED)
           and PROMPT in (tags["Prompt"] or "") and tags["Flipbook"], tags)

    mi = unreal.load_asset(res["material"])
    parent = mi.get_editor_property("parent")
    mel = unreal.MaterialEditingLibrary
    got = {k: mel.get_material_instance_scalar_parameter_value(mi, k) for k in ("Rows", "Cols", "Frames", "FPS")}
    want = {"Rows": fb.get("rows"), "Cols": fb.get("cols"), "Frames": fb.get("frames"), "FPS": fb.get("fps")}
    ov = mi.get_editor_property("base_property_overrides")
    blend = str(ov.get_editor_property("blend_mode")) if ov.get_editor_property("override_blend_mode") else None
    _check(checks, "MI 父材质 M_ArtFlow_SubUV", parent is not None and parent.get_name() == "M_ArtFlow_SubUV",
           parent.get_name() if parent else None)
    _check(checks, "MI 行列 / 帧数 / 帧率 = flipbook.json",
           all(want[k] is not None and abs(got[k] - float(want[k])) < 1e-3 for k in want), {"mi": got, "json": want})
    _check(checks, "MI BlendMode 覆盖为 Additive", blend is not None and "ADDITIVE" in blend, blend)
    tex_param = mel.get_material_instance_texture_parameter_value(mi, "Flipbook")
    _check(checks, "MI Flipbook 贴图 = 图集", tex_param == tex, tex_param.get_name() if tex_param else None)

    ns_path = res["niagara"]
    user = niagara.get_user_params(ns_path)
    missing = [n for n in niagara.USER_PARAMS if n not in user]
    mat_ref = json.dumps(user.get("SpriteMaterial"), ensure_ascii=False)
    preset = vfx_importer.PRESET_FX[PRESET]
    rate = (user.get("SpawnRate") or {}).get("value") if isinstance(user.get("SpawnRate"), dict) else user.get("SpawnRate")
    _check(checks, "NS User 参数齐全", not missing, missing)
    _check(checks, "NS SpriteMaterial 指向 MI", mi.get_name() in mat_ref, mat_ref[:200])
    _check(checks, "NS SpawnRate = 预设值", rate is not None and abs(float(rate) - preset["SpawnRate"]) < 1e-3,
           {"SpawnRate": rate})
    _check(checks, "NS metadata（模板来源 / JobId）",
           eal.get_metadata_tag(unreal.load_asset(ns_path), "ArtFlow.Template") == niagara.TEMPLATE
           and eal.get_metadata_tag(unreal.load_asset(ns_path), "ArtFlow.JobId") == run.job_id)
    issues = [i for i in niagara.stack_issues(ns_path) if str(i.get("severity", "")).lower() in ("error", "warning")]
    _check(checks, "NS 堆栈 0 Error 0 Warning", not issues, issues[:5])

    label = f"ArtFlow_{ASSET}"
    actor = _find_actor(label)
    comp_asset = actor.get_editor_property("niagara_component").get_asset() if actor else None
    _check(checks, "预览 Actor 已摆放且播放这个 NS",
           actor is not None and comp_asset is not None and comp_asset.get_path_name().split(".")[0] == ns_path,
           {"actor": label if actor else None, "asset": comp_asset.get_path_name() if comp_asset else None})

    counts = (res.get("validation") or {}).get("counts") or {}
    _check(checks, "导入后规范检查 0 Error 0 Warning", counts.get("error") == 0 and counts.get("warning") == 0,
           {"counts": counts, "issues": (res.get("validation") or {}).get("issues", [])[:10]})

    job = client.get_json(f"/jobs/{run.job_id}", timeout=5)
    steps = {t["step"] for t in job["timings"]}
    need = {"drive_frames", "comfyui_generate", "flipbook_pack", "ue_upload", "ue_fetch", "ue_import"}
    _check(checks, "耗时记录（服务端 + UE）", need <= steps, sorted(steps))

    # Undo / Redo：导入里最后一个事务是「摆放特效预览」，P1 扫描只读不进撤销栈
    unreal.SystemLibrary.execute_console_command(None, "TRANSACTION UNDO")
    gone = _find_actor(label) is None
    unreal.SystemLibrary.execute_console_command(None, "TRANSACTION REDO")
    back = _find_actor(label) is not None
    _check(checks, "Undo 撤销预览 Actor，Redo 恢复", gone and back, {"after_undo_gone": gone, "after_redo_back": back})

    summary = {"job_id": run.job_id, "elapsed_s": round(run.elapsed_s, 1), "folder": res["folder"],
               "flipbook": fb and {k: fb.get(k) for k in ("cols", "rows", "frames", "fps", "cell", "atlas_width",
                                                            "frame_diff_mean", "loop_seam_diff")},
               "ue_import_s": round(res["duration_s"], 2), "total_server_s": job.get("total_server_s"),
               "steps": {t["step"]: t["duration_s"] for t in job["timings"]}}
    ok = all(c["pass"] for c in checks)
    return {"status": "finished", "ok": ok, "checks": checks, "summary": summary,
            "failed": [c for c in checks if not c["pass"]]}


# ---------------------------------------------------------------- 演示：火焰 / 烟雾 / 魔法光圈各出一个
DEMO_FILE = os.path.join(unreal.Paths.project_saved_dir(), "ArtFlow", "p4_demo.json")
DEMO = [("fire", "campfire flames", "DemoFire"), ("smoke", "soft white smoke", "DemoSmoke"),
        ("magic_ring", "summoning circle", "DemoMagicRing")]


def demo(seed: int = 1234, spacing: float = 300.0, timeout_s: float = 3600) -> dict:
    """三个特效一次排队（orchestrator 串行执行），预览 Actor 沿视口右方向一字排开。结果写 p4_demo.json。"""
    from .vfx import niagara as n

    sub = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
    _, rot = sub.get_level_viewport_camera_info()
    right = rot.get_right_vector()
    center = n.preview_location()
    runs = []
    for i, (preset, prompt, asset) in enumerate(DEMO):
        loc = center + right * ((i - 1) * spacing)
        runs.append(generate.start_vfx(preset, prompt, asset=asset, seed=seed, preview_location=loc))
    _STATE.update(demo_runs=runs, demo_t0=time.time(), demo_timeout=timeout_s)
    with open(DEMO_FILE, "w", encoding="utf-8") as f:
        json.dump({"status": "running"}, f)
    _STATE["demo_handle"] = unreal.register_slate_post_tick_callback(_demo_tick)
    return {"result_file": DEMO_FILE}


def _demo_tick(_delta: float) -> None:
    runs = _STATE["demo_runs"]
    finished = all(r.state in ("done", "failed", "cancelled") for r in runs)
    if not finished and time.time() - _STATE["demo_t0"] < _STATE["demo_timeout"]:
        return
    unreal.unregister_slate_post_tick_callback(_STATE["demo_handle"])
    out = []
    for r in runs:
        res = r.import_result or {}
        job = {}
        try:
            job = client.get_json(f"/jobs/{r.job_id}", timeout=5) if r.job_id else {}
        except Exception:  # noqa: BLE001
            pass
        fb = res.get("flipbook") or {}
        out.append({"preset": res.get("preset"), "asset": r.params.get("asset"), "state": r.state,
                    "message": r.message, "job_id": r.job_id, "elapsed_s": round(r.elapsed_s, 1),
                    "total_server_s": job.get("total_server_s"),
                    "steps": {t["step"]: t["duration_s"] for t in job.get("timings", [])},
                    "flipbook": {k: fb.get(k) for k in ("cols", "rows", "frames", "fps", "atlas_width",
                                                       "frame_diff_mean", "loop_seam_diff")},
                    "validation": (res.get("validation") or {}).get("counts"),
                    "niagara": res.get("niagara"), "actor": res.get("actor")})
    with open(DEMO_FILE, "w", encoding="utf-8") as f:
        json.dump({"status": "finished", "ok": all(r.state == "done" for r in runs), "runs": out},
                  f, ensure_ascii=False, indent=2)
    unreal.log(f"[ArtFlow] P4 演示完成：{DEMO_FILE}")
