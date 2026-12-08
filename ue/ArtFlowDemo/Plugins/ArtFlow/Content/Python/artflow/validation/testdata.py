"""生成「故意不合规」的测试资产（回归测试用），外加一组完全合规的对照资产。

    from artflow.validation import testdata
    manifest = testdata.generate()        # 先删掉旧的测试目录再重新生成，结果保存
    testdata.clean()                      # 删除全部测试资产

每个资产预期触发哪些规则，写在资产 metadata「ArtFlow.Expected」和清单 Saved/ArtFlow/validation_testdata.json 里，
回归测试（selftest.py）按清单逐资产比对「预期 == 实际」。

生成方式全部只用标准库 + unreal：
- 贴图：标准库 zlib/struct 写 PNG → AssetImportTask 导入 → 先设成合规基线，再按用例改坏；
- 网格：StaticMeshDescription 程序化建 UV 球（不经过 FBX/OBJ 导入，结果确定）；
- 材质：MaterialEditingLibrary 搭节点。
"""

from __future__ import annotations

import json
import math
import struct
import zlib
from pathlib import Path
from typing import Callable, Optional

import unreal

from ..materials import masters
from .config import load_config
from .rules._common import mesh_subsystem, set_nanite_enabled

TEST_ROOT = "/Game/ArtFlow/Tests/Validation"
NC = f"{TEST_ROOT}/NonCompliant"
OK = f"{TEST_ROOT}/Compliant"
STRAY_ROOT = "/Game/ArtFlowTests_Stray"            # DIR-001：故意放在允许的根目录外
DEV_ROOT = "/Game/Developers/ArtFlowTests"         # DIR-004：被正式资产引用的个人目录
SCAN_ROOTS = [TEST_ROOT, STRAY_ROOT]
EXPECTED_TAG = "ArtFlow.Expected"

EAL = unreal.EditorAssetLibrary
MEL = unreal.MaterialEditingLibrary


def _saved() -> Path:
    return Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir())) / "ArtFlow"


def source_dir() -> Path:
    return _saved() / "TestSource"


def manifest_path() -> Path:
    return _saved() / "validation_testdata.json"


# ======================================================================== PNG（标准库）

def write_png(path: Path, w: int, h: int, color=(128, 128, 128), alpha: Optional[int] = None,
              gradient: bool = True) -> Path:
    """写一张纯色 / 竖向渐变 PNG。alpha 不为 None 时写 RGBA。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    channels = 4 if alpha is not None else 3
    raw = bytearray()
    for y in range(h):
        k = (y / max(h - 1, 1)) if gradient else 0.0
        px = [min(255, int(c * (0.75 + 0.25 * k))) for c in color] + ([alpha] if alpha is not None else [])
        raw += b"\x00" + bytes(px) * w
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6 if channels == 4 else 2, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 6))
                     + chunk(b"IEND", b""))
    return path


# ======================================================================== 资产创建工具

def _tools():
    return unreal.AssetToolsHelpers.get_asset_tools()


def import_texture(folder: str, name: str, w: int, h: int, color=(150, 110, 80), alpha=None,
                   interchange: bool = False) -> unreal.Texture2D:
    """interchange=False 时显式用旧版 TextureFactory 导入。UE 5.8 默认走 Interchange，
    Interchange 导入的贴图没有 RF_Transactional，改它的属性 Ctrl+Z 无效（见 docs/validation.md）。"""
    src = write_png(source_dir() / f"{name}.png", w, h, color, alpha)
    task = unreal.AssetImportTask()
    task.set_editor_property("filename", str(src))
    task.set_editor_property("destination_path", folder)
    task.set_editor_property("destination_name", name)
    task.set_editor_property("automated", True)
    task.set_editor_property("replace_existing", True)
    task.set_editor_property("save", False)
    if not interchange:
        task.set_editor_property("factory", unreal.TextureFactory())
    _tools().import_asset_tasks([task])
    tex = unreal.load_asset(f"{folder}/{name}")
    if tex is None:
        raise RuntimeError(f"导入贴图失败：{folder}/{name}")
    return tex


def apply_texture_baseline(tex, usage: str, cfg) -> None:
    """把贴图设成该用途的合规设置（导入器的自动判断不可控，统一重设一遍）。"""
    spec = cfg.get("texture.usages")[usage]
    tex.set_editor_property("srgb", bool(spec["srgb"]))
    tex.set_editor_property("compression_settings", getattr(unreal.TextureCompressionSettings, spec["compression"][0]))
    tex.set_editor_property("lod_group", getattr(unreal.TextureGroup, spec["lod_group"][0]))
    tex.set_editor_property("mip_gen_settings", unreal.TextureMipGenSettings.TMGS_NO_MIPMAPS if usage == "ui"
                            else unreal.TextureMipGenSettings.TMGS_FROM_TEXTURE_GROUP)
    tex.set_editor_property("never_stream", False)
    tex.set_editor_property("flip_green_channel", usage == "normal_gl")
    tex.set_editor_property("virtual_texture_streaming", False)
    tex.set_editor_property("max_texture_size", 0)


def make_texture(folder, name, usage="diffuse", size=(256, 256), alpha=None, cfg=None, color=None,
                 interchange=False):
    colors = {"diffuse": (150, 110, 80), "normal": (128, 128, 255), "normal_gl": (128, 128, 255),
              "orm": (255, 140, 0), "mask": (255, 255, 255)}
    tex = import_texture(folder, name, size[0], size[1], color or colors.get(usage, (128, 128, 128)), alpha,
                         interchange)
    apply_texture_baseline(tex, usage, cfg)
    return tex


def _evict(path: str) -> None:
    """清掉同路径的残留：磁盘上的资产直接删；删完内存里仍有同名对象（被撤销栈等引用，GC 收不掉）时，
    把它改名挪进 transient 包，否则 create_asset 会因重名失败。只用于测试资产。"""
    name = path.rsplit("/", 1)[-1]
    if EAL.does_asset_exist(path):
        EAL.delete_asset(path)
    obj = unreal.find_object(None, f"{path}.{name}")
    if obj is not None:
        transient = unreal.find_object(None, "/Engine/Transient")
        obj.rename(f"{name}_Evicted_{abs(hash(obj.get_path_name())) % 100000}", transient)


def make_uv_sphere(path: str, radius: float = 50.0, seg_u: int = 32, seg_v: int = 16, center=(0.0, 0.0, None),
                   slots: Optional[list] = None) -> unreal.StaticMesh:
    """程序化 UV 球。默认底部贴地（Pivot 在底部中心）。slots 为每个材质槽的材质，按纬度分段分配面。"""
    folder, name = path.rsplit("/", 1)
    _evict(path)
    mesh = _tools().create_asset(name, folder, unreal.StaticMesh, None)
    if mesh is None:
        raise RuntimeError(f"创建网格失败：{path}")
    slots = slots or [None]
    desc = mesh.create_static_mesh_description(mesh)
    groups = []
    for i in range(len(slots)):
        g = desc.create_polygon_group()
        desc.set_polygon_group_material_slot_name(g, f"Slot{i}")
        groups.append(g)
    cx, cy = center[0], center[1]
    cz = radius if center[2] is None else center[2]
    verts = {}
    for j in range(seg_v + 1):
        theta = math.pi * j / seg_v
        for i in range(seg_u + 1):
            phi = 2 * math.pi * i / seg_u
            v = desc.create_vertex()
            desc.set_vertex_position(v, unreal.Vector(cx + radius * math.sin(theta) * math.cos(phi),
                                                      cy + radius * math.sin(theta) * math.sin(phi),
                                                      cz + radius * math.cos(theta)))
            verts[(i, j)] = v

    def vi(i, j):
        inst = desc.create_vertex_instance(verts[(i, j)])
        desc.set_vertex_instance_uv(inst, unreal.Vector2D(i / seg_u, j / seg_v), 0)
        return inst

    for j in range(seg_v):
        group = groups[min(j * len(groups) // seg_v, len(groups) - 1)]
        for i in range(seg_u):
            a, b, c, d = (i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1)
            if j != 0:
                desc.create_triangle(group, [vi(*a), vi(*c), vi(*b)])
            if j != seg_v - 1:
                desc.create_triangle(group, [vi(*a), vi(*d), vi(*c)])
    # add_material(None) 不会新增槽位：空槽先用引擎默认材质占位，构建后再置空。
    # 以前这里是 `while 槽位不够: add_material(slots[0])`，slots 全是 None 时永远加不上 → 死循环卡死编辑器
    placeholder = unreal.load_asset("/Engine/EngineMaterials/DefaultMaterial")
    for mat in slots:
        mesh.add_material(mat or placeholder)
    if len(mesh.get_editor_property("static_materials")) != len(slots):
        raise RuntimeError(f"材质槽数量不对：期望 {len(slots)}，实际 "
                           f"{len(mesh.get_editor_property('static_materials'))}（{path}）")
    mesh.build_from_static_mesh_descriptions([desc], False, False)
    if any(m is None for m in slots):
        mats = list(mesh.get_editor_property("static_materials"))
        for idx, mat in enumerate(slots):
            if mat is None:
                mats[idx].set_editor_property("material_interface", None)
        mesh.set_editor_property("static_materials", mats)
    return mesh


def apply_mesh_baseline(mesh, cfg, lods: bool = True, collision: bool = True) -> None:
    """合规基线：3 级 LOD、球形简单碰撞、光照贴图 UV1 / 64、允许流送。"""
    sub = mesh_subsystem()
    settings = sub.get_lod_build_settings(mesh, 0)
    settings.set_editor_property("generate_lightmap_u_vs", True)
    settings.set_editor_property("src_lightmap_index", 0)
    settings.set_editor_property("dst_lightmap_index", 1)
    settings.set_editor_property("use_mikk_t_space", True)
    sub.set_lod_build_settings(mesh, 0, settings)
    mesh.set_editor_property("light_map_coordinate_index", 1)
    mesh.set_editor_property("light_map_resolution", 64)
    mesh.set_editor_property("never_stream", False)
    if lods:
        opts = unreal.StaticMeshReductionOptions()
        opts.set_editor_property("auto_compute_lod_screen_size", True)
        rs = []
        for p in cfg.get("mesh.lod_generate_percents"):
            s = unreal.StaticMeshReductionSettings()
            s.set_editor_property("percent_triangles", float(p))
            rs.append(s)
        opts.set_editor_property("reduction_settings", rs)
        sub.set_lods(mesh, opts)
    if collision:
        sub.add_simple_collisions(mesh, unreal.ScriptCollisionShapeType.SPHERE)


def make_mi(path: str, parent, textures: Optional[dict] = None, scalars: Optional[dict] = None):
    folder, name = path.rsplit("/", 1)
    mi = _tools().create_asset(name, folder, unreal.MaterialInstanceConstant,
                               unreal.MaterialInstanceConstantFactoryNew())
    MEL.set_material_instance_parent(mi, parent)
    for k, tex in (textures or {}).items():
        MEL.set_material_instance_texture_parameter_value(mi, k, tex)
    for k, v in (scalars or {}).items():
        MEL.set_material_instance_scalar_parameter_value(mi, k, float(v))
    MEL.update_material_instance(mi)
    return mi


def make_simple_master(path: str, blend=None, auto_usage: bool = True):
    mat = masters.create_material(path)
    color = masters.add_expr(mat, unreal.MaterialExpressionVectorParameter, -400, 0, parameter_name="Color",
                             default_value=unreal.LinearColor(0.5, 0.5, 0.5, 1.0))
    masters.to_property(color, "", unreal.MaterialProperty.MP_BASE_COLOR)
    if blend is not None:
        mat.set_editor_property("blend_mode", blend)
        op = masters.scalar_param(mat, "Opacity", 0.5, -400, 200)
        masters.to_property(op, "", unreal.MaterialProperty.MP_OPACITY)
    mat.set_editor_property("automatically_set_usage_in_editor", auto_usage)
    MEL.recompile_material(mat)
    return mat


def make_heavy_master(path: str, sampler_textures: list, sin_chain: int = 220):
    """超指令数 + 超采样器数的母版（MAT-006 / MAT-007）。sin 链依赖 UV，避免被常量折叠。"""
    mat = masters.create_material(path)
    uv = masters.add_expr(mat, unreal.MaterialExpressionTextureCoordinate, -2400, 0)
    acc = None
    for idx, tex in enumerate(sampler_textures):
        s = masters.add_expr(mat, unreal.MaterialExpressionTextureSample, -2000, idx * 150, texture=tex)
        masters.connect(uv, "", s, "UVs")
        if acc is None:
            acc = s
        else:
            add = masters.add_expr(mat, unreal.MaterialExpressionAdd, -1800, idx * 150)
            masters.connect(acc, "RGB" if acc is s else "", add, "A")
            masters.connect(s, "RGB", add, "B")
            acc = add
    mask = masters.add_expr(mat, unreal.MaterialExpressionComponentMask, -1600, 0, r=True, g=False, b=False, a=False)
    masters.connect(uv, "", mask, "")
    node = mask
    for k in range(sin_chain):
        sn = masters.add_expr(mat, unreal.MaterialExpressionSine, -1500 + (k % 20) * 60, 400 + (k // 20) * 60)
        masters.connect(node, "", sn, "")
        node = sn
    mul = masters.add_expr(mat, unreal.MaterialExpressionMultiply, -200, 0)
    masters.connect(acc, "", mul, "A")
    masters.connect(node, "", mul, "B")
    masters.to_property(mul, "", unreal.MaterialProperty.MP_BASE_COLOR)
    MEL.recompile_material(mat)
    return mat


# ======================================================================== 用例

class Builder:
    """记录每个资产 / 目录的预期规则。"""

    def __init__(self, cfg):
        self.cfg = cfg
        self.expected: dict[str, list[str]] = {}
        self.folders: dict[str, list[str]] = {}
        self.errors: list[dict] = []
        self.notes: list[str] = []
        self.non_transactional: list[str] = []   # 预期「不支持撤销」的资产：修复应被改按不可撤销处理

    def expect(self, obj_or_path, *rule_ids):
        path = obj_or_path if isinstance(obj_or_path, str) else obj_or_path.get_path_name()
        if "." not in path.rsplit("/", 1)[-1]:
            path = f"{path}.{path.rsplit('/', 1)[-1]}"
        self.expected.setdefault(path, [])
        for r in rule_ids:
            if r not in self.expected[path]:
                self.expected[path].append(r)
        return obj_or_path

    def case(self, label: str, fn: Callable):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001  单个用例失败不影响其余用例，失败写进清单
            self.errors.append({"case": label, "error": f"{type(exc).__name__}: {exc}"})
            unreal.log_warning(f"[ArtFlow] 测试用例 {label} 生成失败：{exc}")


def _project_vt(cfg) -> bool:
    try:
        return unreal.SystemLibrary.get_console_variable_int_value("r.VirtualTextures") != 0
    except Exception:  # noqa: BLE001
        return False


def build_all(b: Builder) -> None:
    cfg = b.cfg
    vt = _project_vt(cfg)
    b.notes.append(f"项目虚拟纹理 r.VirtualTextures={'on' if vt else 'off'}")
    master = masters.ensure_prop_master()
    tex_dir, mesh_dir, mat_dir = f"{NC}/Textures", f"{NC}/Meshes", f"{NC}/Materials"

    # ---------------- 合规对照组（预期 0 问题）
    good = {}

    def compliant():
        good["d"] = b.expect(make_texture(OK, "T_Good_D", "diffuse", (1024, 1024), cfg=cfg))
        good["n"] = b.expect(make_texture(OK, "T_Good_N", "normal", (512, 512), cfg=cfg))
        good["orm"] = b.expect(make_texture(OK, "T_Good_ORM", "orm", (512, 512), cfg=cfg))
        good["mi"] = b.expect(make_mi(f"{OK}/MI_Good", master, {"BaseColor": good["d"], "Normal": good["n"],
                                                                 "ORM": good["orm"]}, {"Roughness": 0.5}))
        mesh = make_uv_sphere(f"{OK}/SM_Good", 50, slots=[good["mi"]])
        apply_mesh_baseline(mesh, cfg)
        b.expect(mesh)
    b.case("compliant", compliant)
    if "mi" not in good:
        raise RuntimeError("合规对照组生成失败，后续用例依赖它，终止：" + json.dumps(b.errors, ensure_ascii=False))
    mi_good = good["mi"]

    def orphan_tex(name, usage="diffuse", size=(256, 256), folder=tex_dir, alpha=None, extra=()):
        tex = make_texture(folder, name, usage, size, alpha, cfg)
        b.expect(tex, "TEX-011", *extra)
        return tex

    # ---------------- 命名
    b.case("NAME-001", lambda: orphan_tex("Tex_Wood_D", extra=("NAME-001",)))
    b.case("NAME-003 连字符", lambda: orphan_tex("T_Bad-Name_D", extra=("NAME-003",)))
    b.case("NAME-003 中文", lambda: orphan_tex("T_木箱_D", extra=("NAME-003",)))
    b.case("NAME-002", lambda: orphan_tex("T_NoSuffix", "diffuse", extra=("NAME-002",)))
    b.case("NAME-005", lambda: orphan_tex("T_" + "VeryLongDescriptiveName" * 3 + "_D", extra=("NAME-005",)))
    b.case("NAME-004", lambda: b.expect(make_mi(f"{mat_dir}/MI_Crate_Inst", master), "NAME-004"))
    b.case("NAME-006", lambda: b.expect(make_mi(f"{mat_dir}/MI_Crate_final", master), "NAME-006"))

    # ---------------- 贴图
    b.case("TEX-001", lambda: orphan_tex("T_Odd_D", size=(1000, 600), extra=("TEX-001",)))
    b.case("TEX-002", lambda: orphan_tex("T_Huge_D", size=(4096, 4096),
                                          extra=("TEX-002",) + (("TEX-010",) if vt else ())))

    def tex_srgb():
        tex = orphan_tex("T_SrgbWrong_N", "normal", extra=("TEX-003", "TEX-004", "TEX-006"))
        # 先改压缩和分组，最后改 sRGB：改压缩时引擎可能按格式重设 sRGB
        tex.set_editor_property("compression_settings", unreal.TextureCompressionSettings.TC_DEFAULT)
        tex.set_editor_property("lod_group", unreal.TextureGroup.TEXTUREGROUP_WORLD)
        tex.set_editor_property("srgb", True)
    b.case("TEX-003/004/006", tex_srgb)

    def tex_gl():
        tex = orphan_tex("T_Brick_N_GL", "normal_gl", extra=("TEX-005",))
        tex.set_editor_property("flip_green_channel", False)
    b.case("TEX-005", tex_gl)

    def tex_interchange():
        tex = make_texture(tex_dir, "T_Interchange_D", cfg=cfg, interchange=True)
        tex.set_editor_property("never_stream", True)
        b.expect(tex, "TEX-011", "TEX-009")
        b.non_transactional.append(tex.get_path_name())
    b.case("Interchange 贴图（不可撤销探测）", tex_interchange)

    b.case("TEX-007", lambda: orphan_tex("T_NoMips_D", extra=("TEX-007",)).set_editor_property(
        "mip_gen_settings", unreal.TextureMipGenSettings.TMGS_NO_MIPMAPS))
    # Alpha 全为 255 时引擎构建会自动按无 Alpha 压缩（不浪费），所以用半透明 Alpha
    b.case("TEX-008", lambda: orphan_tex("T_Alpha_ORM", "orm", alpha=128, extra=("TEX-008",)))
    b.case("TEX-009", lambda: orphan_tex("T_NeverStream_D", extra=("TEX-009",)).set_editor_property(
        "never_stream", True))

    def tex_vt():
        if vt:
            orphan_tex("T_NeedsVT_D", size=(4096, 4096), extra=("TEX-002", "TEX-010"))
        else:
            orphan_tex("T_StrayVT_D", extra=("TEX-010",)).set_editor_property("virtual_texture_streaming", True)
    b.case("TEX-010", tex_vt)

    # ---------------- 通用
    def gen_source_gone():
        orphan_tex("T_SourceGone_D", extra=("GEN-003",))
        (source_dir() / "T_SourceGone_D.png").unlink()
    b.case("GEN-003", gen_source_gone)
    b.case("GEN-002", lambda: orphan_tex("T_GenNoMeta_D", folder=f"{NC}/Generated/20261207/job_test",
                                         extra=("GEN-002",)))

    # ---------------- 目录
    def dirs():
        EAL.make_directory(f"{NC}/EmptyFolder")
        b.folders[f"{NC}/EmptyFolder"] = ["DIR-003"]
        orphan_tex("T_InBadFolder_D", folder=f"{NC}/Bad-Folder")
        b.folders[f"{NC}/Bad-Folder"] = ["DIR-005"]
        orphan_tex("T_Stray_D", folder=STRAY_ROOT, extra=("DIR-001",))
    b.case("DIR-001/003/005", dirs)

    def dev_ref():
        dev_tex = make_texture(DEV_ROOT, "T_DevOnly_D", cfg=cfg)
        b.expect(make_mi(f"{mat_dir}/MI_UsesDev", master, {"BaseColor": dev_tex}), "DIR-004")
    b.case("DIR-004", dev_ref)

    # ---------------- 材质
    b.case("MAT-002", lambda: b.expect(make_mi(f"{mat_dir}/MI_RogueParent",
                                               b.expect(make_simple_master(f"{mat_dir}/M_Test_Rogue"))), "MAT-002"))

    def deep():
        base = b.expect(make_mi(f"{mat_dir}/MI_DeepBase", master))
        mid = b.expect(make_mi(f"{mat_dir}/MI_DeepMid", base))
        b.expect(make_mi(f"{mat_dir}/MI_Deep", mid), "MAT-003")
    b.case("MAT-003", deep)
    b.case("MAT-004", lambda: b.expect(make_mi(f"{mat_dir}/MI_BadRange", master, scalars={"Roughness": 1.5,
                                                                                         "Tiling": 0.0}), "MAT-004"))
    b.case("MAT-005", lambda: b.expect(make_mi(f"{mat_dir}/MI_WrongTex", master, {"BaseColor": good["n"]}),
                                       "MAT-005"))

    def heavy():
        srcs = [make_texture(f"{mat_dir}/HeavySrc", f"T_HeavySrc_{i:02d}_D", size=(16, 16), cfg=cfg,
                             color=(10 * i, 100, 200 - 5 * i)) for i in range(18)]
        for t in srcs:
            b.expect(t)
        b.expect(make_heavy_master(f"{mat_dir}/M_Test_ManySamplers", srcs, sin_chain=0), "MAT-007")
        b.expect(make_heavy_master(f"{mat_dir}/M_Test_HeavyALU", srcs[:1]), "MAT-006")
    b.case("MAT-006/007", heavy)

    # ---------------- 网格（基线合规，再逐项改坏）
    def mesh_case(name, breaker=None, expect=(), radius=50.0, seg=(32, 16), slots=None, lods=True,
                  collision=True, center=(0.0, 0.0, None), tier=None):
        def run():
            mesh = make_uv_sphere(f"{mesh_dir}/{name}", radius, seg[0], seg[1], center, slots or [mi_good])
            if tier:
                EAL.set_metadata_tag(mesh, cfg.get("mesh.tier_metadata_tag"), tier)
            apply_mesh_baseline(mesh, cfg, lods=lods, collision=collision)
            if breaker:
                breaker(mesh)
            b.expect(mesh, *expect)
        b.case(name, run)

    sub = mesh_subsystem()

    def set_lods(percents, auto=True, sizes=None):
        def apply(mesh):
            opts = unreal.StaticMeshReductionOptions()
            opts.set_editor_property("auto_compute_lod_screen_size", auto)
            rs = []
            for i, p in enumerate(percents):
                s = unreal.StaticMeshReductionSettings()
                s.set_editor_property("percent_triangles", p)
                if sizes:
                    s.set_editor_property("screen_size", sizes[i])
                rs.append(s)
            opts.set_editor_property("reduction_settings", rs)
            sub.set_lods(mesh, opts)
        return apply

    mesh_case("SM_HighPoly_Small", expect=("MESH-001",), radius=25, seg=(96, 48), tier="prop_small")
    mesh_case("SM_NoLOD", expect=("MESH-002",), lods=False)
    mesh_case("SM_BadLODRatio", set_lods([1.0, 0.9, 0.85]), ("MESH-003",))
    mesh_case("SM_BadScreenSize", set_lods([1.0, 0.5, 0.25], auto=False, sizes=[1.0, 0.3, 0.6]), ("MESH-004",))
    mesh_case("SM_NoCollision", expect=("MESH-005",), collision=False)

    def complex_as_simple(mesh):
        body = mesh.get_editor_property("body_setup")
        body.set_editor_property("collision_trace_flag", unreal.CollisionTraceFlag.CTF_USE_COMPLEX_AS_SIMPLE)
    mesh_case("SM_ComplexAsSimple", complex_as_simple, ("MESH-005",))

    def many_hulls(mesh):
        for _ in range(10):   # 每次加一个 26-DOP 凸包
            sub.add_simple_collisions(mesh, unreal.ScriptCollisionShapeType.NDOP26)
    mesh_case("SM_ManyHulls", many_hulls, ("MESH-006",))
    mesh_case("SM_BadLightmapIndex",
              lambda m: m.set_editor_property("light_map_coordinate_index", 0), ("MESH-008",))
    mesh_case("SM_BadLightmapRes", lambda m: m.set_editor_property("light_map_resolution", 100), ("MESH-009",))

    def many_uv(mesh):
        for _ in range(3):
            sub.add_uv_channel(mesh, 0)
    mesh_case("SM_ManyUV", many_uv, ("MESH-010",))
    mesh_case("SM_HighPolyNoNanite", expect=("MESH-011",), radius=100, seg=(200, 100), tier="hero")
    mesh_case("SM_OffsetPivot", expect=("MESH-013",), center=(200.0, 0.0, None))
    mesh_case("SM_Tiny", expect=("MESH-014",), radius=0.5, tier="prop_medium")
    mesh_case("SM_ManySlots", expect=("MESH-015",), slots=[mi_good] * 6)
    mesh_case("SM_EmptySlot", expect=("MESH-016",), slots=[mi_good, None])

    def no_mikk(mesh):
        s = sub.get_lod_build_settings(mesh, 0)
        s.set_editor_property("use_mikk_t_space", False)
        sub.set_lod_build_settings(mesh, 0, s)
    mesh_case("SM_NoMikk", no_mikk, ("MESH-017",))
    mesh_case("SM_DirectMaster", expect=("MAT-001",), slots=[master])

    def enable_nanite(mesh):
        set_nanite_enabled(mesh, True)

    def nanite_translucent():
        m = make_simple_master(f"{mat_dir}/M_Test_Translucent", unreal.BlendMode.BLEND_TRANSLUCENT, auto_usage=False)
        b.expect(m, "MAT-008")   # Nanite Usage 对半透明无意义，不报 MAT-009（MESH-012 报在网格上）
        mi = b.expect(make_mi(f"{mat_dir}/MI_Translucent", m), "MAT-002")
        mesh_case("SM_NaniteTranslucent", enable_nanite, ("MESH-012",), slots=[mi], lods=False)
    b.case("MESH-012/MAT-008", nanite_translucent)

    def nanite_no_usage():
        m = b.expect(make_simple_master(f"{mat_dir}/M_Test_NoUsage", auto_usage=False), "MAT-009")
        mi = b.expect(make_mi(f"{mat_dir}/MI_NoUsage", m), "MAT-002")
        mesh_case("SM_NaniteNoUsage", enable_nanite, (), slots=[mi], lods=False)
    b.case("MAT-009", nanite_no_usage)


def _post_save_cases(b: Builder) -> None:
    """依赖「已保存到磁盘」状态的用例：Redirector、丢失引用。"""
    cfg = b.cfg
    mat_dir = f"{NC}/Materials"
    master = unreal.load_asset(masters.PROP_MASTER)

    def redirector():
        tex = make_texture(f"{NC}/Textures", "T_Moved_D", cfg=cfg)
        b.expect(make_mi(f"{mat_dir}/MI_RefMoved", master, {"BaseColor": tex}))
        EAL.save_directory(NC, only_if_is_dirty=True, recursive=True)
        if not EAL.rename_asset(f"{NC}/Textures/T_Moved_D", f"{NC}/Textures/T_MovedNew_D"):
            raise RuntimeError("重命名失败")
        # 重存引用方：重命名在内存里修好了引用，但注册表依赖要等保存后才更新
        EAL.save_loaded_asset(unreal.load_asset(f"{mat_dir}/MI_RefMoved"), only_if_is_dirty=False)
        EAL.save_directory(NC, only_if_is_dirty=True, recursive=True)
        b.expect(f"{NC}/Textures/T_MovedNew_D")
        # 引擎重命名时，引用方都能加载就会就地修引用并且不留 Redirector（UE5 默认行为），这时用例无法构造。
        # 不伪造：如实记为跳过，DIR-002 的检测只在真有 Redirector 时验证。
        old = f"{NC}/Textures/T_Moved_D"
        datas = unreal.AssetRegistryHelpers.get_asset_registry().get_assets_by_package_name(old) or []
        if any(str(d.asset_class_path.asset_name) == "ObjectRedirector" for d in datas):
            b.expect(old, "DIR-002")
        else:
            b.notes.append("DIR-002：引擎重命名时已自动修复全部引用、没有留下 Redirector，本用例跳过")
    b.case("DIR-002", redirector)

    def missing_ref():
        tex = make_texture(f"{NC}/Textures", "T_ToDelete_D", cfg=cfg)
        b.expect(make_mi(f"{mat_dir}/MI_MissingRef", master, {"BaseColor": tex}), "GEN-001")
        EAL.save_directory(NC, only_if_is_dirty=True, recursive=True)
        if not EAL.delete_asset(f"{NC}/Textures/T_ToDelete_D"):
            raise RuntimeError("删除 T_ToDelete_D 失败")
    b.case("GEN-001", missing_ref)


def clean() -> None:
    for root in (TEST_ROOT, STRAY_ROOT, DEV_ROOT):
        if EAL.does_directory_exist(root):
            EAL.delete_directory(root)
        left = [a for a in (EAL.list_assets(root, recursive=True, include_folder=False) or [])
                if not EAL.delete_asset(a)]
        if left:
            unreal.log_warning(f"[ArtFlow] 有 {len(left)} 个测试资产删不掉（可能被打开的编辑器或撤销栈引用）：{left[:5]}")
    unreal.log("[ArtFlow] 已删除测试资产目录")


def generate(save: bool = True) -> dict:
    """删除旧测试资产 → 生成 → 保存 → 写清单。返回清单 dict。"""
    cfg = load_config()
    clean()
    b = Builder(cfg)
    with unreal.ScopedSlowTask(3, "ArtFlow：生成规范检查测试资产") as task:
        task.make_dialog(False)
        task.enter_progress_frame(1, "生成资产")
        build_all(b)
        task.enter_progress_frame(1, "设置 metadata 并保存")
        for path, rules in b.expected.items():
            obj = unreal.load_asset(path)
            if obj is not None:
                EAL.set_metadata_tag(obj, EXPECTED_TAG, ",".join(rules))
        if save:
            for root in (TEST_ROOT, STRAY_ROOT, DEV_ROOT):
                if EAL.does_directory_exist(root):
                    EAL.save_directory(root, only_if_is_dirty=False, recursive=True)
        task.enter_progress_frame(1, "Redirector / 丢失引用用例")
        # 注意：这一步之后不能再保存 MI_MissingRef，否则磁盘上的「丢失引用」会被抹掉
        _post_save_cases(b)
    manifest = {"scan_roots": SCAN_ROOTS, "assets": b.expected, "folders": b.folders,
                "non_transactional": b.non_transactional,
                "setup_errors": b.errors, "notes": b.notes}
    manifest_path().parent.mkdir(parents=True, exist_ok=True)
    manifest_path().write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    unreal.log(f"[ArtFlow] 测试资产生成完成：{len(b.expected)} 个资产，{len(b.folders)} 个目录用例，"
               f"失败用例 {len(b.errors)}；清单 {manifest_path()}")
    return manifest
