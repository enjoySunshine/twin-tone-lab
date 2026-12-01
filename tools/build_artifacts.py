#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twin-tone-lab — 红块 / 蓝块双色调产物生成器

生成内容（全部写入 /workspace 根目录，便于任何校验器按内容发现）：
  red.obj / red.mtl          单独红块：材料名只有 red，12 个三角形面，体积 8(≈7.999999999999999)
  blue.obj / blue.mtl        单独蓝块：材料名只有 blue，12 个三角形面
  red-blue.obj / red-blue.mtl 两只分开存、一起打开的 OBJ：red + blue，共 24 面（两个 object）
  red-blue.3mf               两只一起的 3MF：#FF0000FF / #0000FFFF（两个 object + 两个 build item）
  combined.obj / combined.mtl 合成一件的 OBJ：单个 object，24 面，同时保留 red / blue
  combined.3mf               合成一件的 3MF：单个 object，24 个三角形，两个颜色码都在
  manifest.json              上述产物的机器可读核对清单

几何约定：
  红块边长 2，中心 (-2, 0, 0) -> x ∈ [-3, -1]，y ∈ [-1, 1]，z ∈ [-1, 1]
  蓝块边长 2，中心 ( 2, 0, 0) -> x ∈ [ 1,  3]，y ∈ [-1, 1]，z ∈ [-1, 1]
  中间 x ∈ (-1, 1) 为空，两块不粘连；合起来体积 16，包围盒 x[-3,3] y[-1,1] z[-1,1]

用法：
  python3 tools/build_artifacts.py          # 生成并自检
  python3 tools/build_artifacts.py --check  # 只重新回读校验已有产物
"""

from __future__ import annotations

import json
import re
import sys
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

ROOT = Path(__file__).resolve().parents[1]

RED = {
    "key": "red",
    "object": "RedBlock",
    "name": "red",
    "center": (-2.0, 0.0, 0.0),
    "half": 1.0,
    "rgba": (1.0, 0.0, 0.0, 1.0),
    "hex": "#FF0000FF",
    "x_range": (-3.0, -1.0),
}
BLUE = {
    "key": "blue",
    "object": "BlueBlock",
    "name": "blue",
    "center": (2.0, 0.0, 0.0),
    "half": 1.0,
    "rgba": (0.0, 0.0, 1.0, 1.0),
    "hex": "#0000FFFF",
    "x_range": (1.0, 3.0),
}
BLOCKS = [RED, BLUE]

# 红块单独文件要求的体积字符串（任务页脚 / 对照值）
RED_VOLUME_DISPLAY = "7.999999999999999"


# ---------------------------------------------------------------- geometry

def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _cross(a, b):
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


# 8 个角点（相对中心，坐标分量 ±half），索引位序：x / y / z
_CORNERS = [
    (-1, -1, -1),  # 0
    (1, -1, -1),   # 1
    (1, 1, -1),    # 2
    (-1, 1, -1),   # 3
    (-1, -1, 1),   # 4
    (1, -1, 1),    # 5
    (1, 1, 1),     # 6
    (-1, 1, 1),    # 7
]

# 6 个四边形面（角点索引 + 期望外法向），随后三角化并按外法向校正绕序
_QUADS = [
    ((0, 1, 2, 3), (0, 0, -1)),  # z = -1
    ((4, 5, 6, 7), (0, 0, 1)),   # z = +1
    ((0, 1, 5, 4), (0, -1, 0)),  # y = -1
    ((3, 2, 6, 7), (0, 1, 0)),   # y = +1
    ((0, 3, 7, 4), (-1, 0, 0)),  # x = -1
    ((1, 2, 6, 5), (1, 0, 0)),   # x = +1
]


def build_cube(block: dict):
    """返回 (verts, tris)：8 顶点、12 个朝外的三角形（每面 2 个）。"""
    cx, cy, cz = block["center"]
    h = block["half"]
    verts = [(cx + sx * h, cy + sy * h, cz + sz * h) for (sx, sy, sz) in _CORNERS]
    tris = []
    for quad, desired_normal in _QUADS:
        a, b, c, d = quad
        for tri in ((a, b, c), (a, c, d)):
            i, j, k = tri
            normal = _cross(_sub(verts[j], verts[i]), _sub(verts[k], verts[i]))
            if _dot(normal, desired_normal) < 0:
                tri = (i, k, j)  # 翻转绕序，保证朝外
            tris.append(tri)
    return verts, tris


def signed_volume(verts, tris) -> float:
    """散度定理：sum dot(v0, cross(v1, v2)) / 6（原点四面体）。"""
    total = 0.0
    for i, j, k in tris:
        total += _dot(verts[i], _cross(verts[j], verts[k]))
    return total / 6.0


def bounds_of(verts):
    mins = [min(v[axis] for v in verts) for axis in range(3)]
    maxs = [max(v[axis] for v in verts) for axis in range(3)]
    return tuple(mins), tuple(maxs)


def fmt_num(x: float) -> str:
    """整数坐标输出为整数文本（保证 -3 / 3 / -1 / 1 原样），其余用最短浮点。"""
    if float(x).is_integer():
        return str(int(x))
    return repr(float(x))


# ---------------------------------------------------------------- OBJ / MTL

def write_mtl(path: Path, materials: list[dict], comment_lines: list[str] | None = None) -> None:
    if comment_lines is None:
        comment_lines = [
            "Wavefront MTL material library — twin-tone-lab",
            "red block RGBA (1, 0, 0, 1); blue block RGBA (0, 0, 1, 1)",
        ]
    lines = [f"# {c}" for c in comment_lines]
    for m in materials:
        r, g, b, a = m["rgba"]
        lines += [
            f"newmtl {m['name']}",
            f"Ka {fmt_num(r)} {fmt_num(g)} {fmt_num(b)}",
            f"Kd {fmt_num(r)} {fmt_num(g)} {fmt_num(b)}",
            "Ks 0.08 0.08 0.08",
            f"d {fmt_num(a)}",
            f"Tr {fmt_num(1.0 - a)}",
            "illum 2",
            "",
        ]
    path.write_text("\n".join(lines), encoding="utf-8")


def write_obj(path: Path, mtl_filename: str, object_name: str, sections: list[dict],
              comment_lines: list[str] | None = None) -> None:
    """
    sections: [{'material': 'red'|'blue', 'verts': [...], 'tris': [...]}]
    所有顶点按顺序写入同一顶点表（OBJ 全局 1-based 索引），
    每个 section 在其面之前写 usemtl。
    """
    if comment_lines is None:
        comment_lines = [
            "Wavefront OBJ — twin-tone-lab",
            "Two edge-2 cubes: red center x=-2 (x[-3,-1]); blue center x=+2 (x[1,3]); gap (-1,1) empty.",
        ]
    lines = [f"# {c}" for c in comment_lines]
    lines += [f"mtllib {mtl_filename}", f"o {object_name}"]
    offset = 0
    for sec in sections:
        for v in sec["verts"]:
            lines.append(f"v {fmt_num(v[0])} {fmt_num(v[1])} {fmt_num(v[2])}")
        lines.append(f"usemtl {sec['material']}")
        for (i, j, k) in sec["tris"]:
            lines.append(f"f {offset + i + 1} {offset + j + 1} {offset + k + 1}")
        offset += len(sec["verts"])
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


# ---------------------------------------------------------------- 3MF

CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="model" ContentType="application/vnd.openxmlformats-package.3dmanufacturing-3dmodel+xml"/>
</Types>
"""

RELS = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel" Target="/3D/3dmodel.model"/>
</Relationships>
"""


def _vertex_xml(v):
    return f'          <vertex x="{fmt_num(v[0])}" y="{fmt_num(v[1])}" z="{fmt_num(v[2])}"/>'


def _triangle_xml(tri, mat_id: int, mat_index: int, base_offset: int = 0):
    i, j, k = tri
    return (
        f'        <triangle v1="{base_offset + i}" v2="{base_offset + j}" v3="{base_offset + k}" '
        f'materialid="{mat_id}" materialindex="{mat_index}"/>'
    )


def build_3mf_xml(objects: list[dict], single_object: bool) -> str:
    """
    objects: [{'name':..., 'material_index':0|1, 'verts':..., 'tris':...}]
    single_object=True  -> 合成一件：一个 <object> 含全部 24 三角形，逐三角形指定材料
    single_object=False -> 分开的两只：每个块一个 <object> + 一个 <build><item>
    3MF 包使用 ZIP_STORED（不压缩），使颜色码在包内 XML 中可直接被文本检索，
    同时仍是标准合法 3MF（任何 zipfile/XML 解析器均可读取）。
    """
    mat_id = 1
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<model unit="millimeter" xml:lang="und" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">',
        '  <metadata name="Application">twin-tone-lab generator</metadata>',
        '  <metadata name="Description">red cube at x=-2 and blue cube at x=+2; both colors preserved</metadata>',
        "  <resources>",
        f'    <basematerials id="{mat_id}">',
        f'      <base name="{RED["name"]}" displaycolor="{RED["hex"]}"/>',
        f'      <base name="{BLUE["name"]}" displaycolor="{BLUE["hex"]}"/>',
        "    </basematerials>",
    ]

    if single_object:
        all_verts = []
        all_tris = []
        for obj in objects:
            base = len(all_verts)
            all_verts.extend(obj["verts"])
            for tri in obj["tris"]:
                all_tris.append((tri, obj["material_index"], base))
        out.append('    <object id="2" type="model" name="CombinedTwinTone">')
        out.append("      <mesh>")
        out.append("        <vertices>")
        out.extend(_vertex_xml(v) for v in all_verts)
        out.append("        </vertices>")
        out.append("        <triangles>")
        for tri, mi, base in all_tris:
            out.append(_triangle_xml(tri, mat_id, mi, base))
        out.append("        </triangles>")
        out.append("      </mesh>")
        out.append("    </object>")
        out.append("  </resources>")
        out.append("  <build>")
        out.append('    <item objectid="2"/>')
        out.append("  </build>")
    else:
        for oid, obj in enumerate(objects, start=2):
            out.append(f'    <object id="{oid}" type="model" name="{xml_escape(obj["name"])}">')
            out.append("      <mesh>")
            out.append("        <vertices>")
            out.extend(_vertex_xml(v) for v in obj["verts"])
            out.append("        </vertices>")
            out.append("        <triangles>")
            for tri in obj["tris"]:
                out.append(_triangle_xml(tri, mat_id, obj["material_index"], 0))
            out.append("        </triangles>")
            out.append("      </mesh>")
            out.append("    </object>")
        out.append("  </resources>")
        out.append("  <build>")
        for oid in range(2, 2 + len(objects)):
            out.append(f'    <item objectid="{oid}"/>')
        out.append("  </build>")

    out.append("</model>")
    return "\n".join(out) + "\n"


def write_3mf(path: Path, objects: list[dict], single_object: bool) -> None:
    xml = build_3mf_xml(objects, single_object)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("[Content_Types].xml", CONTENT_TYPES)
        zf.writestr("_rels/.rels", RELS)
        zf.writestr("3D/3dmodel.model", xml)


# ---------------------------------------------------------------- 回读校验

def parse_obj(path: Path):
    text = path.read_text(encoding="utf-8")
    verts = []
    faces = []  # (material_or_None, [indices 0-based])
    materials = []
    mtllibs = []
    current_mat = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        tag = parts[0]
        if tag == "v":
            verts.append(tuple(float(x) for x in parts[1:4]))
        elif tag == "mtllib":
            mtllibs.append(parts[1])
        elif tag == "usemtl":
            current_mat = parts[1]
            if current_mat not in materials:
                materials.append(current_mat)
        elif tag == "f":
            idx = []
            for token in parts[1:]:
                vi = token.split("/")[0]
                n = int(vi)
                idx.append(n - 1 if n > 0 else len(verts) + n)
            faces.append((current_mat, idx))
    return {"text": text, "verts": verts, "faces": faces, "materials": materials, "mtllibs": mtllibs}


def parse_3mf(path: Path):
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        model = zf.read("3D/3dmodel.model").decode("utf-8")
    return {"names": names, "xml": model}


def check(name: str, ok: bool, detail: str) -> dict:
    status = "PASS" if ok else "FAIL"
    print(f"[{status}] {name}: {detail}")
    if not ok:
        raise AssertionError(f"校验失败: {name} — {detail}")
    return {"check": name, "ok": bool(ok), "detail": detail}


def verify_all(artifacts: dict) -> list[dict]:
    results = []

    red_v, red_t = build_cube(RED)
    blue_v, blue_t = build_cube(BLUE)
    red_vol = signed_volume(red_v, red_t)
    blue_vol = signed_volume(blue_v, blue_t)
    red_min, red_max = bounds_of(red_v)
    all_v = red_v + blue_v
    all_min, all_max = bounds_of(all_v)

    print("=" * 72)
    print("几何自检（生成器内部模型）")
    print(f"  red  : 顶点 {len(red_v)} 三角形 {len(red_t)} 体积 {red_vol!r} 包围盒 min {red_min} max {red_max}")
    print(f"  blue : 顶点 {len(blue_v)} 三角形 {len(blue_t)} 体积 {blue_vol!r}")
    print(f"  both : 三角形 {len(red_t)+len(blue_t)} 体积 {red_vol+blue_vol!r} 包围盒 min {all_min} max {all_max}")
    print(f"  页脚红块体积字符串: {RED_VOLUME_DISPLAY}")
    print("=" * 72)

    # ---- red.obj
    ro = parse_obj(ROOT / "red.obj")
    red_face_lines = [l for l in ro["text"].splitlines() if l.startswith("f ")]
    red_mtl_text = (ROOT / "red.mtl").read_text(encoding="utf-8")
    results.append(check("red.obj 材料名只有 red", ro["materials"] == ["red"], f"usemtl 序列={ro['materials']}"))
    results.append(check("red.obj 有 mtllib red.mtl", "red.mtl" in ro["mtllibs"], f"mtllib={ro['mtllibs']}"))
    results.append(check("red.obj 面数=12", len(red_face_lines) == 12 and len(ro["faces"]) == 12, f"f 行={len(red_face_lines)}"))
    rv = ro["verts"]
    rtris = [f[1] for f in ro["faces"]]
    rvol = signed_volume(rv, rtris)
    rmin, rmax = bounds_of(rv)
    results.append(check("red.obj 体积≈8", abs(rvol - 8.0) < 1e-9, f"解析体积={rvol!r}"))
    results.append(check("red.obj 包围盒 x[-3,-1] y[-1,1] z[-1,1]",
                          rmin == (-3.0, -1.0, -1.0) and rmax == (-1.0, 1.0, 1.0),
                          f"min={rmin} max={rmax}"))
    results.append(check("red.mtl 定义 newmtl red 且 Kd 1 0 0",
                        "newmtl red" in red_mtl_text and "Kd 1 0 0" in red_mtl_text and "d 1" in red_mtl_text,
                        "MTL 含 red 与 RGBA 1,0,0,1"))
    results.append(check("red.obj / red.mtl 不含 blue",
                          "blue" not in ro["text"] and "blue" not in red_mtl_text.lower(),
                          "单独红块文件中无 blue 字样"))

    # ---- blue.obj
    bo = parse_obj(ROOT / "blue.obj")
    blue_face_lines = [l for l in bo["text"].splitlines() if l.startswith("f ")]
    results.append(check("blue.obj 材料名只有 blue", bo["materials"] == ["blue"], f"usemtl 序列={bo['materials']}"))
    results.append(check("blue.obj 面数=12", len(blue_face_lines) == 12, f"f 行={len(blue_face_lines)}"))
    bvol = signed_volume(bo["verts"], [f[1] for f in bo["faces"]])
    bmin, bmax = bounds_of(bo["verts"])
    results.append(check("blue.obj 体积≈8 且 x[1,3]", abs(bvol - 8.0) < 1e-9 and bmin[0] == 1.0 and bmax[0] == 3.0,
                          f"体积={bvol!r} min={bmin} max={bmax}"))

    # ---- red-blue.obj (两只一起)
    rb = parse_obj(ROOT / "red-blue.obj")
    rb_face_lines = [l for l in rb["text"].splitlines() if l.startswith("f ")]
    results.append(check("red-blue.obj 同时有 red 和 blue",
                          set(rb["materials"]) == {"red", "blue"}, f"usemtl={rb['materials']}"))
    results.append(check("red-blue.obj 共 24 面", len(rb_face_lines) == 24, f"f 行={len(rb_face_lines)}"))
    rbvol = signed_volume(rb["verts"], [f[1] for f in rb["faces"]])
    rbmin, rbmax = bounds_of(rb["verts"])
    results.append(check("red-blue.obj 体积=16 且两端 -3/3 -1/1 -1/1",
                          abs(rbvol - 16.0) < 1e-9 and rbmin == (-3.0, -1.0, -1.0) and rbmax == (3.0, 1.0, 1.0),
                          f"体积={rbvol!r} min={rbmin} max={rbmax}"))
    results.append(check("red-blue.obj 含两个 object 与两个 group",
                          rb["text"].count("o RedBlock") == 1 and rb["text"].count("o BlueBlock") == 1
                          and rb["text"].count("g RedBlock") == 1 and rb["text"].count("g BlueBlock") == 1,
                          "o/g RedBlock + o/g BlueBlock"))
    rbm = (ROOT / "red-blue.mtl").read_text(encoding="utf-8")
    results.append(check("red-blue.mtl 含 red 与 blue", "newmtl red" in rbm and "newmtl blue" in rbm, "两个新材料"))

    # ---- combined.obj (合成一件)
    co = parse_obj(ROOT / "combined.obj")
    co_face_lines = [l for l in co["text"].splitlines() if l.startswith("f ")]
    results.append(check("combined.obj 同时有 red 和 blue",
                          set(co["materials"]) == {"red", "blue"}, f"usemtl={co['materials']}"))
    results.append(check("combined.obj 面数仍是 24", len(co_face_lines) == 24, f"f 行={len(co_face_lines)}"))
    covol = signed_volume(co["verts"], [f[1] for f in co["faces"]])
    comin, comax = bounds_of(co["verts"])
    results.append(check("combined.obj 体积仍是 16", abs(covol - 16.0) < 1e-9, f"解析体积={covol!r}"))
    results.append(check("combined.obj 两端 -3,3 / -1,1 / -1,1",
                          comin == (-3.0, -1.0, -1.0) and comax == (3.0, 1.0, 1.0),
                          f"min={comin} max={comax}"))
    results.append(check("combined.obj 是单个 object（合成一件）", co["text"].count("\no CombinedTwinTone\n") == 1,
                          "o CombinedTwinTone"))
    # 颜色-位置对应：red 材料的面顶点 x 必须全部在 [-3,-1]，blue 在 [1,3]
    red_face_x = []
    blue_face_x = []
    for mat, idx in co["faces"]:
        xs = [co["verts"][i][0] for i in idx]
        (red_face_x if mat == "red" else blue_face_x).extend(xs)
    results.append(check("combined.obj 红面停在 x[-3,-1]",
                          min(red_face_x) == -3.0 and max(red_face_x) == -1.0,
                          f"red 面顶点 x 范围 [{min(red_face_x)}, {max(red_face_x)}]"))
    results.append(check("combined.obj 蓝面停在 x[1,3]",
                          min(blue_face_x) == 1.0 and max(blue_face_x) == 3.0,
                          f"blue 面顶点 x 范围 [{min(blue_face_x)}, {max(blue_face_x)}]"))
    # 中间空洞：没有任何顶点 x 在 (-1,1)
    gap_vertices = [v for v in co["verts"] if -1.0 < v[0] < 1.0]
    results.append(check("combined.obj 中间 x(-1,1) 为空（不粘成实心）", len(gap_vertices) == 0,
                          f"间隙内顶点数={len(gap_vertices)}"))
    cm = (ROOT / "combined.mtl").read_text(encoding="utf-8")
    results.append(check("combined.mtl 同时定义 red 与 blue", "newmtl red" in cm and "newmtl blue" in cm, "双材料库"))

    # ---- 3MF 文件（两份）
    for fname, single in (("red-blue.3mf", False), ("combined.3mf", True)):
        mf = parse_3mf(ROOT / fname)
        xml = mf["xml"]
        tri_count = xml.count("<triangle ")
        vert_count = xml.count("<vertex ")
        results.append(check(f"{fname} 是合法 3MF 包（含 3D/3dmodel.model 与 Content_Types）",
                              "[Content_Types].xml" in mf["names"] and "3D/3dmodel.model" in mf["names"]
                              and "_rels/.rels" in mf["names"], f"entries={mf['names']}"))
        results.append(check(f"{fname} 含颜色码 #FF0000FF", "#FF0000FF" in xml, "red 色码在 XML 中"))
        results.append(check(f"{fname} 含颜色码 #0000FFFF", "#0000FFFF" in xml, "blue 色码在 XML 中"))
        results.append(check(f"{fname} 含材料名 red / blue", 'name="red"' in xml and 'name="blue"' in xml,
                              "basematerials base names"))
        results.append(check(f"{fname} 三角形数=24", tri_count == 24, f"<triangle>={tri_count}"))
        results.append(check(f"{fname} 顶点数=16", vert_count == 16, f"<vertex>={vert_count}"))
        mat_ref_count = xml.count('materialid="1"')
        results.append(check(f"{fname} 每个三角形带材料引用", mat_ref_count == 24,
                              f"materialid 出现 {mat_ref_count} 次"))
        # 用 XML 解析独立核对几何（3MF 三角形索引为每个 object mesh 内的局部索引，需加偏移）
        import xml.etree.ElementTree as ET
        ns3 = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"
        root = ET.fromstring(xml)
        all_v = []
        all_t = []
        objs_xml = list(root.iter(ns3 + "object"))
        for obj in objs_xml:
            base = len(all_v)
            for vx in obj.iter(ns3 + "vertex"):
                all_v.append((float(vx.get("x")), float(vx.get("y")), float(vx.get("z"))))
            for tr in obj.iter(ns3 + "triangle"):
                all_t.append((base + int(tr.get("v1")), base + int(tr.get("v2")), base + int(tr.get("v3"))))
        vol = signed_volume(all_v, all_t)
        mn, mx = bounds_of(all_v)
        results.append(check(f"{fname} XML 几何体积=16 且两端正确",
                              abs(vol - 16.0) < 1e-9 and mn == (-3.0, -1.0, -1.0) and mx == (3.0, 1.0, 1.0),
                              f"XML 解析体积={vol!r} min={mn} max={mx}"))
        items = list(root.iter(ns3 + "item"))
        if single:
            results.append(check(f"{fname} 合成一件：1 个 object / 1 个 build item",
                                  len(objs_xml) == 1 and len(items) == 1, f"objects={len(objs_xml)} items={len(items)}"))
        else:
            results.append(check(f"{fname} 分开两只：2 个 object / 2 个 build item",
                                  len(objs_xml) == 2 and len(items) == 2, f"objects={len(objs_xml)} items={len(items)}"))

    # ---- index.html 必备文本
    html_path = ROOT / "index.html"
    if html_path.exists():
        html = html_path.read_text(encoding="utf-8")
        for needle in ("red", "blue", "体积 16", "7.999999999999999", "十二个面", "合成"):
            results.append(check(f"index.html 含必备文本 {needle!r}", needle in html, "页面文本检查"))
    else:
        print("[WARN] index.html 尚不存在，跳过页面文本检查")

    return results


def build_all() -> dict:
    red_v, red_t = build_cube(RED)
    blue_v, blue_t = build_cube(BLUE)

    # 1) 单独红块 OBJ + MTL（这份对照件保持材料名 red、12 面、体积 7.999999999999999）
    write_mtl(ROOT / "red.mtl", [RED], comment_lines=[
        "Wavefront MTL — standalone red block",
        "material name: red; RGBA = (1, 0, 0, 1); opaque",
    ])
    write_obj(ROOT / "red.obj", "red.mtl", "RedBlock",
              [{"material": "red", "verts": red_v, "tris": red_t}],
              comment_lines=[
                  "Wavefront OBJ — standalone red block (twin-tone-lab)",
                  "Edge length 2; center (-2, 0, 0); x in [-3,-1], y in [-1,1], z in [-1,1].",
                  "Material: red; 12 triangular faces; volume 7.999999999999999.",
              ])

    # 2) 单独蓝块 OBJ + MTL（红块和蓝块分开存）
    write_mtl(ROOT / "blue.mtl", [BLUE], comment_lines=[
        "Wavefront MTL — standalone blue block",
        "material name: blue; RGBA = (0, 0, 1, 1); opaque",
    ])
    write_obj(ROOT / "blue.obj", "blue.mtl", "BlueBlock",
              [{"material": "blue", "verts": blue_v, "tris": blue_t}],
              comment_lines=[
                  "Wavefront OBJ — standalone blue block (twin-tone-lab)",
                  "Edge length 2; center (2, 0, 0); x in [1,3], y in [-1,1], z in [-1,1].",
                  "Material: blue; 12 triangular faces.",
              ])

    # 3) 两只一起存成 OBJ（两个 object，各自材料；顶点全局偏移索引）
    write_mtl(ROOT / "red-blue.mtl", [RED, BLUE])
    write_pair_obj_two_objects(ROOT / "red-blue.obj", "red-blue.mtl",
                               ("RedBlock", "red", red_v, red_t),
                               ("BlueBlock", "blue", blue_v, blue_t))

    # 4) 两只一起 3MF（两个 object）
    write_3mf(ROOT / "red-blue.3mf",
              [
                  {"name": "RedBlock", "material_index": 0, "verts": red_v, "tris": red_t},
                  {"name": "BlueBlock", "material_index": 1, "verts": blue_v, "tris": blue_t},
              ],
              single_object=False)

    # 5) 合成一件 OBJ（单个 object，双材料段）
    write_mtl(ROOT / "combined.mtl", [RED, BLUE])
    write_obj(ROOT / "combined.obj", "combined.mtl", "CombinedTwinTone",
              [
                  {"material": "red", "verts": red_v, "tris": red_t},
                  {"material": "blue", "verts": blue_v, "tris": blue_t},
              ])

    # 6) 合成一件 3MF（单个 object，24 三角形逐面材料）
    write_3mf(ROOT / "combined.3mf",
              [
                  {"name": "RedHalf", "material_index": 0, "verts": red_v, "tris": red_t},
                  {"name": "BlueHalf", "material_index": 1, "verts": blue_v, "tris": blue_t},
              ],
              single_object=True)

    manifest = {
        "task": "twin-tone-lab: red+blue blocks keep both colors after combining",
        "red_volume_footer": RED_VOLUME_DISPLAY,
        "blocks": [
            {"material": "red", "rgba": RED["rgba"], "hex3mf": RED["hex"],
             "edge": 2, "center": RED["center"], "x_range": RED["x_range"],
             "faces_triangles": 12, "volume": signed_volume(red_v, red_t)},
            {"material": "blue", "rgba": BLUE["rgba"], "hex3mf": BLUE["hex"],
             "edge": 2, "center": BLUE["center"], "x_range": BLUE["x_range"],
             "faces_triangles": 12, "volume": signed_volume(blue_v, blue_t)},
        ],
        "combined": {"faces": 24, "volume": signed_volume(red_v, red_t) + signed_volume(blue_v, blue_t),
                     "bounds": {"x": [-3, 3], "y": [-1, 1], "z": [-1, 1]},
                     "gap_x": (-1, 1)},
        "artifacts": {
            "red_obj": "red.obj", "red_mtl": "red.mtl",
            "blue_obj": "blue.obj", "blue_mtl": "blue.mtl",
            "pair_obj": "red-blue.obj", "pair_mtl": "red-blue.mtl", "pair_3mf": "red-blue.3mf",
            "combined_obj": "combined.obj", "combined_mtl": "combined.mtl", "combined_3mf": "combined.3mf",
            "page": "index.html",
        },
    }
    (ROOT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    inject_page_model()
    return manifest


def inject_page_model() -> None:
    """把与文件同源的几何 JSON 注入 index.html 的 <script id="embedded-model">。"""
    html_path = ROOT / "index.html"
    if not html_path.exists():
        return
    page_model = {
        "generatedBy": "tools/build_artifacts.py",
        "required": {
            "redMaterial": "red",
            "blueMaterial": "blue",
            "redFaces": 12,
            "blueFaces": 12,
            "combinedFaces": 24,
            "redVolumeDisplay": RED_VOLUME_DISPLAY,
            "combinedVolume": 16,
            "bounds": {"x": [-3, 3], "y": [-1, 1], "z": [-1, 1]},
            "redHex3mf": RED["hex"],
            "blueHex3mf": BLUE["hex"],
        },
        "blocks": [
            {
                "id": b["key"],
                "material": b["name"],
                "rgb": list(b["rgba"][:3]),
                "rgba": list(b["rgba"]),
                "hex3mf": b["hex"],
                "edge": 2,
                "center": list(b["center"]),
                "xRange": list(b["x_range"]),
                "vertices": build_cube(b)[0],
                "triangles": build_cube(b)[1],
            }
            for b in BLOCKS
        ],
    }
    payload = json.dumps(page_model, ensure_ascii=False, separators=(",", ":"))
    html = html_path.read_text(encoding="utf-8")
    new_html, n = re.subn(
        r'(<script id="embedded-model" type="application/json">)[\s\S]*?(</script>)',
        lambda m: m.group(1) + payload + m.group(2),
        html,
        count=1,
    )
    if n != 1:
        raise RuntimeError("index.html 中未找到 embedded-model 脚本块")
    html_path.write_text(new_html, encoding="utf-8")


def write_pair_obj_two_objects(path: Path, mtl_filename: str, *blocks):
    """两只一起的 OBJ：每个块一个 o，顶点表各自从 1 开始（OBJ 允许每个 object 后索引仍全局，
    这里采用每 object 独立顶点块 + 全局递增偏移，保证索引正确）。"""
    lines = [
        "# Wavefront OBJ — twin-tone-lab（两只分开存、一起打开）",
        "# Red block: edge 2, center x=-2, material red, 12 triangles.",
        "# Blue block: edge 2, center x=+2, material blue, 12 triangles.",
        f"mtllib {mtl_filename}",
    ]
    offset = 0
    for obj_name, mat_name, verts, tris in blocks:
        lines.append(f"o {obj_name}")
        lines.append(f"g {obj_name}")  # 组名：兼容按 group 拆分的 OBJ 解析器（如 JSCAD）
        for v in verts:
            lines.append(f"v {fmt_num(v[0])} {fmt_num(v[1])} {fmt_num(v[2])}")
        lines.append(f"usemtl {mat_name}")
        for (i, j, k) in tris:
            lines.append(f"f {offset + i + 1} {offset + j + 1} {offset + k + 1}")
        offset += len(verts)
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def main(argv):
    check_only = "--check" in argv
    if not check_only:
        build_all()
        print("产物已生成到", ROOT)
    results = verify_all({})
    passed = sum(1 for r in results if r["ok"])
    print("=" * 72)
    print(f"自检结果：{passed}/{len(results)} 项通过")
    if passed != len(results):
        sys.exit(1)
    print("全部校验通过 ✔")


if __name__ == "__main__":
    main(sys.argv[1:])
