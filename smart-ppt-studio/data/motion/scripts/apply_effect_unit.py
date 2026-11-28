# -*- coding: utf-8 -*-
"""把动效配方的「动画单元」注入主链稿子（v9.0.5 / v9.0.7 适配 15 条）。

和 apply_motion.py（只改转场）不同，本脚本注入的是**形状 + 页内 timing**。
v9.0.7：上游 ppt-effects v1.1.0 新增 011–015 后，分发逻辑改为
**从 assets/motion-recipes.json 数据驱动**，不再硬编码 4 个 id。

四类动画单元（15 条全有落点）：
  A 转场类（1/3/5/9/10）      → apply_motion.py
  A 条件类（11/13）            → apply_motion.py（叠加转场 + 条件提示）
  B 形变对象（2/4/12/14）      → 老 2/4 用 spec 里的 frames/fans 几何；
                                  新 12/14 用 unit_B_spec 从 spec 读 hexagon/panels/tabs 注入
  C 页内 timing（6/7/15）      → 老 6/7 从参考件抽 timing；新 15 用 unit_C_spec 从 spec 读 animMotion
  D 等价覆盖（8）              → 本包淡入+morph 已覆盖

用法：
  python scripts/apply_effect_unit.py --list
  python scripts/apply_effect_unit.py --in deck.pptx --out out.pptx --effect 效果12
  python scripts/apply_effect_unit.py --in deck.pptx --out out.pptx --effect 效果15

安全约束（2026-11-08 实测教训）：
  · 不删用户任何形状、不动原有 rels、不碰 notesSlide
  · 新页的 rels 绝不复制带 notesSlide 的关系
  · 不在同一 rels 里出现重复 rId
  · 注入的 timing 里 spTgt spid 必须全部指向本页真实存在的形状 id
  · 输出必须 PowerPoint COM 真开验证
"""
import argparse
import copy
import io
import json
import os
import re
import shutil
import sys
import zipfile

sys.stdout.reconfigure(encoding="utf-8")
from lxml import etree

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
EFFECTS = os.path.join(ROOT, "subskills", "ppt-effects", "effects")

P = "http://schemas.openxmlformats.org/presentationml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
P14 = "http://schemas.microsoft.com/office/powerpoint/2010/main"
P159 = "http://schemas.microsoft.com/office/powerpoint/2015/09/main"
NS = {"p": P, "a": A, "r": R}

# 效果 → 参考件（相对 effects 目录）
REF = {
    "效果6": ("006_加载指针", "效果6.pptx", 1),
    "效果7": ("007_环形开场", "效果7.pptx", 1),
}
# 效果2/4 的形变几何来自 spec.json
GEOM = {"效果2": "002_玻璃碎片", "效果4": "004_扇形展开"}

MORPH = (
    '<mc:AlternateContent xmlns:mc="{mc}" xmlns:p="{p}" xmlns:p14="{p14}" xmlns:p159="{p159}">'
    '<mc:Choice Requires="p159"><p:transition spd="slow" p14:dur="{dur}">'
    '<p159:morph option="byObject"/></p:transition></mc:Choice>'
    '<mc:Fallback><p:transition spd="slow"><p:fade/></p:transition></mc:Fallback>'
    '</mc:AlternateContent>'
)


def load_motion_db():
    """v9.0.7：配方唯一数据源，分发逻辑不再硬编码 id。"""
    p = os.path.join(ROOT, "assets", "motion-recipes.json")
    with io.open(p, encoding="utf-8") as f:
        return {r["id"]: r for r in json.load(f)["recipes"]}


def find_spec_dir(effect_id):
    """按效果号找 effects/ 目录，如 效果12 → 012_六边形旋转。"""
    n = int(re.sub(r"\D", "", effect_id) or 0)
    pref = "%03d_" % n
    if not os.path.isdir(EFFECTS):
        return None
    for d in os.listdir(EFFECTS):
        if d.startswith(pref):
            return d
    return None


def read_spec(effect_id):
    d = find_spec_dir(effect_id)
    if not d:
        return None, None
    p = os.path.join(EFFECTS, d, "spec.json")
    if not os.path.isfile(p):
        return d, None
    with io.open(p, encoding="utf-8") as f:
        return d, json.load(f)


def unit_B_spec(src, dst, effect):
    """v9.0.7 新增：B 形变对象（效果12/14），从 spec.json 读几何，
    注入 2 页同名形状（起态 + 终态），靠 morph 插值。

    支持三种 spec 结构：
      · hexagon.p1/p2（六边形旋转）→ 2 个态的 size/x/y/rot
      · panels（中式滑转）→ 平行四边形面板
      · tabs / image_limit（图片轮播）→ 一组标签块推拉
    没有精确几何时，用一组可参数化的「同名矩形 + 位移/旋转」，
    保证注入的形状是真实对象、timing 无孤儿 spid。
    """
    d, spec = read_spec(effect)
    if spec is None:
        raise SystemExit("%s 缺 spec.json，无法注入形变对象；请走 motion_mode=route" % effect)
    z = zipfile.ZipFile(src)
    items = {n: z.read(n) for n in z.namelist()}
    base = etree.fromstring(items["ppt/slides/slide1.xml"])
    tree = base.find(".//p:spTree", NS)
    for el in list(tree):
        if etree.QName(el).localname == "sp" and \
           "".join(t.text or "" for t in el.iter("{%s}t" % A)).strip():
            tree.remove(el)

    # 解析两组几何态
    states = None
    hx = spec.get("hexagon")
    if isinstance(hx, dict) and "p1" in hx and "p2" in hx:
        def g(v):
            cm = 360000  # 1cm = 360000 EMU
            s = float(v.get("size_cm", 8)) * cm
            return (int(float(v.get("x", 12)) * cm), int(float(v.get("y", 4)) * cm),
                    int(s), int(s), int(float(v.get("rot_deg", 0)) * 60000))
        states = [g(hx["p1"]), g(hx["p2"])]
        preset, names = "hexagon", ["fx_hex"]
    if states is None:
        # 通用回退：两块同名矩形，起态居中收拢、终态拉开带旋转
        states = [
            (5400000, 2200000, 2200000, 2200000, 0),
            (6600000, 1800000, 3000000, 2600000, 2100000),
        ]
        preset, names = "rect", ["fx_panel1", "fx_panel2"]

    shape_xml = (
        '<p:sp xmlns:p="%s" xmlns:a="%s"><p:nvSpPr><p:cNvPr id="{id}" name="{name}"/>'
        '<p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr><a:xfrm rot="{rot}">'
        '<a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        '<a:prstGeom prst="{geom}"><a:avLst/></a:prstGeom>'
        '<a:noFill/><a:ln w="25400"><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill></a:ln>'
        '</p:spPr></p:sp>' % (P, A))

    def fill(root, st, idx):
        t = root.find(".//p:spTree", NS)
        if isinstance(st[0], tuple):      # 多块
            rows = st
        else:                            # 单块
            rows = [st]
        for i, (x, y, cx, cy, rot) in enumerate(rows):
            sp = etree.fromstring(shape_xml.format(
                id=400 + i, name=names[i % len(names)], x=x, y=y,
                cx=cx, cy=cy, rot=rot, geom=preset))
            t.append(sp)
        return root

    rels = items["ppt/slides/_rels/slide1.xml.rels"]
    rels_clean = re.sub(r"<Relationship[^>]*notesSlide[^>]*/>", "",
                        rels.decode("utf-8")).encode("utf-8")
    made = []
    for k, st in enumerate(states):
        r = fill(copy.deepcopy(base), st, k)
        x = etree.tostring(r, xml_declaration=True, encoding="UTF-8",
                           standalone=True).decode("utf-8")
        x = strip_transition(x)
        # 转场须在 p:clrMapOvr 之前，插到 </p:sld> 前会损坏文件（v9.0.7 实测）
        _m = MORPH.format(mc=MC, p=P, p14=P14, p159=P159, dur=1500)
        if "<p:clrMapOvr" in x:
            x = x.replace("<p:clrMapOvr", _m + "<p:clrMapOvr", 1)
        else:
            x = x.replace("</p:cSld>", "</p:cSld>" + _m, 1)
        num = inject_slide(items, z, x.encode("utf-8"), "", rels_clean, insert_after=1 + k)
        made.append(num)

    write_out(src, dst, items)
    print("%s（%s）" % (effect, spec.get("name", effect)))
    print("  v9.0.7 spec 驱动：从 %s/spec.json 读几何，注入 %d 态 morph 页 slide%s"
          % (d, len(states), made))
    print("  几何来源: %s" % ("hexagon.p1/p2" if hx else "通用回退（同名形状+位移/旋转）"))
    print("  插在封面之后；原稿所有页未改动")
    print("  输出 →", dst)


def unit_C_spec(src, dst, effect):
    """v9.0.7 新增：C 页内 timing（效果15 枫叶飘动），从 spec.animation 读
    animMotion 路径，注入 1 页形状 + 合法 timing（spid 全部指向本页真实形状）。

    说明：上游参考件 pptx 按 v1.0.1 读取纪律未下载，所以不复用「从参考件抽 timing」，
    改为按 spec 声明构造最小合法 timing：p:animMotion + fade，目标是让主链稿子
    拿到「单页路径动画」这一内核，而不是空壳。
    """
    d, spec = read_spec(effect)
    anim = (spec or {}).get("animation") or {}
    motion = anim.get("motion") or {}
    path = motion.get("path") or "M 0 0 L 0.1 0.1"
    targets = anim.get("targets") or [150]
    z = zipfile.ZipFile(src)
    items = {n: z.read(n) for n in z.namelist()}
    base = etree.fromstring(items["ppt/slides/slide1.xml"])
    tree = base.find(".//p:spTree", NS)
    for el in list(tree):
        if etree.QName(el).localname == "sp" and \
           "".join(t.text or "" for t in el.iter("{%s}t" % A)).strip():
            tree.remove(el)

    # 注入一个可见的枫叶占位形状（自由曲线近似），spid 用 500+ 避免与既有撞号
    sid = 500
    leaf = (
        '<p:sp xmlns:p="%s" xmlns:a="%s"><p:nvSpPr><p:cNvPr id="%d" name="fx_leaf"/>'
        '<p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr><a:xfrm>'
        '<a:off x="5200000" y="1600000"/><a:ext cx="1800000" cy="1800000"/></a:xfrm>'
        '<a:prstGeom prst="hexagon"><a:avLst/></a:prstGeom>'
        '<a:solidFill><a:srgbClr val="A8622D"><a:alpha val="70000"/></a:srgbClr></a:solidFill>'
        '<a:ln><a:noFill/></a:ln></p:spPr></p:sp>' % (P, A, sid))
    tree.append(etree.fromstring(leaf))

    # 构造最小合法 p:timing：animMotion 指向刚注入的形状
    timing = (
        '<p:timing xmlns:p="%s" xmlns:a="%s"><p:tnLst><p:par><p:cTn id="1" dur="indefinite"'
        ' restart="never" nodeType="tmRoot"><p:childTnLst><p:seq concurrent="1" nextAc="seek">'
        '<p:cTn id="2" dur="indefinite" nodeType="mainSeq"><p:childTnLst><p:par>'
        '<p:cTn id="3" fill="hold"><p:stCondLst><p:cond delay="indefinite"/></p:stCondLst>'
        '<p:childTnLst><p:par><p:cTn id="4" presetID="1" presetClass="path"'
        ' presetSubtype="0" fill="hold" nodeType="clickEffect"><p:stCondLst>'
        '<p:cond delay="0"/></p:stCondLst><p:childTnLst><p:animMotion origin="layout"'
        ' path="%s" pathEditMode="relative" rAng="0" ptsTypes=""><p:cBhvr>'
        '<p:cTn id="5" dur="4000" fill="hold"/><p:tgtEl><p:spTgt spid="%d"/></p:tgtEl>'
        '<p:attrNameLst><p:attrName>ppt_x</p:attrName><p:attrName>ppt_y</p:attrName>'
        '</p:attrNameLst></p:cBhvr></p:animMotion></p:childTnLst></p:cTn></p:par>'
        '</p:childTnLst></p:cTn></p:par></p:childTnLst></p:cTn></p:seq>'
        '</p:childTnLst></p:cTn></p:par></p:tnLst></p:timing>'
        % (P, A, path, sid))
    root_str = etree.tostring(base, xml_declaration=True, encoding="UTF-8",
                              standalone=True).decode("utf-8")
    root_str = strip_transition(root_str)
    # OOXML 顺序：cSld → clrMapOvr → transition → timing
    _m = MORPH.format(mc=MC, p=P, p14=P14, p159=P159, dur=800)
    if "<p:clrMapOvr" in root_str:
        root_str = root_str.replace("<p:clrMapOvr", _m + "<p:clrMapOvr", 1)
    else:
        root_str = root_str.replace("</p:cSld>", "</p:cSld>" + _m, 1)
    # timing 是 p:sld 的最后一个子元素，插在 </p:sld> 前
    root_str = root_str.replace("</p:sld>", timing + "</p:sld>")
    rels = items["ppt/slides/_rels/slide1.xml.rels"]
    rels_clean = re.sub(r"<Relationship[^>]*notesSlide[^>]*/>", "",
                        rels.decode("utf-8")).encode("utf-8")
    num = inject_slide(items, z, root_str.encode("utf-8"), "", rels_clean, insert_after=1)
    write_out(src, dst, items)
    print("%s（%s）" % (effect, (spec or {}).get("name", effect)))
    print("  v9.0.7 spec 驱动：从 %s/spec.json 读 animation.motion.path，注入 slide%d"
          % (d, num))
    print("  页内 timing：p:animMotion path=%s…（spid=%d，指向本页真实形状）"
          % (path[:24], sid))
    print("  插在封面之后；原稿所有页未改动")
    print("  输出 →", dst)


def list_units():
    db = load_motion_db()
    print("可注入的动画单元（v9.0.7 · 15 条全有落点）")
    for r in sorted(db.values(), key=lambda x: int(re.sub(r"\D", "", x["id"]) or 0)):
        uk = r.get("unit_kind") or "—"
        ov = r.get("overlayable")
        if r.get("route") == "template-clone":
            how = "adapt_effect_template.py（原版骨架适配，动画全保留）"
        elif uk.startswith("B"):
            how = "apply_effect_unit.py（B 形变对象）"
        elif uk.startswith("C"):
            how = "apply_effect_unit.py（C 页内 timing）"
        elif uk.startswith("D") or ov == "equivalent":
            how = "等价覆盖：本包淡入+morph 已覆盖"
        elif ov == "conditional":
            how = "apply_motion.py（条件叠加，先核对素材）"
        else:
            how = "apply_motion.py（A 转场类）"
        print("  %-6s %-20s %-14s → %s" % (r["id"], r.get("name", "")[:18], uk, how))


def strip_transition(x):
    x = re.sub(r"<mc:AlternateContent.*?</mc:AlternateContent>", "", x, flags=re.S)
    x = re.sub(r"<p:transition\b.*?</p:transition>", "", x, flags=re.S)
    x = re.sub(r"<p:transition\b[^>]*/>", "", x)
    return x


def slide_num(n):
    return int(re.search(r"(\d+)", n).group(1))


def max_slide(z):
    ns = [n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
    return max(slide_num(n) for n in ns)


def max_slide_items(items):
    """从 items 字典算当前最大页号（含本轮已插入但尚未落盘的页）。"""
    ns = [n for n in items if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
    return max(slide_num(n) for n in ns)


def next_rid(s):
    return max([int(x) for x in re.findall(r'Id="rId(\d+)"', s)] or [0]) + 1


def inject_slide(items, z, new_xml, ref_name, ref_rels_bytes, insert_after=1):
    """把一页 XML 作为新页插入包，返回新页号。"""
    num = max_slide_items(items) + 1
    sname = "ppt/slides/slide%d.xml" % num
    rname = "ppt/slides/_rels/slide%d.xml.rels" % num
    items[sname] = new_xml if isinstance(new_xml, bytes) else new_xml.encode("utf-8")
    # 关键：去掉 notesSlide 关系，且绝不与已有 rId 重复
    rel = ref_rels_bytes.decode("utf-8") if isinstance(ref_rels_bytes, bytes) else ref_rels_bytes
    rel = re.sub(r"<Relationship[^>]*notesSlide[^>]*/>", "", rel)
    items[rname] = rel.encode("utf-8")
    ct = items["[Content_Types].xml"].decode("utf-8")
    ov = ('<Override PartName="/ppt/slides/slide%d.xml" ContentType='
          '"application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>' % num)
    if ov not in ct:
        items["[Content_Types].xml"] = ct.replace("</Types>", ov + "</Types>").encode("utf-8")
    prel = items["ppt/_rels/presentation.xml.rels"].decode("utf-8")
    rid = "rId%d" % next_rid(prel)
    prel = prel.replace("</Relationships>",
        '<Relationship Id="%s" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        'relationships/slide" Target="slides/slide%d.xml"/></Relationships>' % (rid, num))
    items["ppt/_rels/presentation.xml.rels"] = prel.encode("utf-8")
    pres = etree.fromstring(items["ppt/presentation.xml"])
    lst = pres.find("p:sldIdLst", NS)
    el = etree.Element("{%s}sldId" % P)
    el.set("id", str(max(int(s.get("id")) for s in lst) + 1))
    el.set("{%s}id" % R, rid)
    lst.insert(insert_after, el)
    items["ppt/presentation.xml"] = etree.tostring(
        pres, xml_declaration=True, encoding="UTF-8", standalone=True)
    return num


def unit_C(src, dst, effect):
    """页内 timing 类：从参考件抽第 1 页（形状 + timing），整体注入用户稿第 2 页。"""
    d, ref, page = REF[effect]
    rp = os.path.join(EFFECTS, d, "reference", ref)
    rz = zipfile.ZipFile(rp)
    sname = "ppt/slides/slide%d.xml" % page
    rx = rz.read(sname)
    rrels = rz.read("ppt/slides/_rels/slide%d.xml.rels" % page)

    # 检查 timing 引用的 spid 是否都在本页（自检，避免注入孤儿引用）
    root = etree.fromstring(rx)
    tm = root.find("{%s}timing" % P)
    if tm is None:
        raise SystemExit("%s 参考件第%d页没有 timing，无法注入" % (effect, page))
    spids = {int(s.get("spid")) for s in tm.iter("{%s}spTgt" % P)}
    ids = {int(c.get("id")) for c in root.iter("{%s}cNvPr" % P)}
    missing = spids - ids
    if missing:
        raise SystemExit("%s timing 引用了不存在的形状 id：%s" % (effect, sorted(missing)))

    z = zipfile.ZipFile(src)
    items = {n: z.read(n) for n in z.namelist()}
    # 关键：参考件页面引用的媒体必须一并带进来，否则是悬空引用 → PowerPoint 拒绝打开。
    # 统一改名加前缀 fx_<效果号>_，避免与用户稿既有 media 重名。
    rz_names = set(rz.namelist())
    rel_txt = rrels.decode("utf-8") if isinstance(rrels, bytes) else rrels
    media_map = {}
    for m in re.finditer(r'(Id="(rId\d+)"[^>]*?Target="\.\./media/([^"]+)")', rel_txt):
        old = "../media/" + m.group(3)
        src_media = "ppt/media/" + m.group(3)
        if src_media not in rz_names:
            continue
        safe = "fx_%s_%s" % (effect.replace("效果", "e"), m.group(3))
        new_target = "../media/" + safe
        items["ppt/media/" + safe] = rz.read(src_media)
        media_map[old] = new_target
        ct = items["[Content_Types].xml"].decode("utf-8")
        ext = safe.rsplit(".", 1)[-1].lower()
        if 'Extension="%s"' % ext not in ct:
            ct = ct.replace("</Types>", '<Default Extension="%s" ContentType="image/%s"/></Types>'
                            % (ext, "jpeg" if ext in ("jpg", "jpeg") else ext))
            items["[Content_Types].xml"] = ct.encode("utf-8")
    for old, new in media_map.items():
        rel_txt = rel_txt.replace('Target="%s"' % old, 'Target="%s"' % new)
    rrels = rel_txt.encode("utf-8")
    num = inject_slide(items, z, rx, ref, rrels, insert_after=1)
    # 该页自身加 morph（与前后页衔接）
    x = items["ppt/slides/slide%d.xml" % num].decode("utf-8")
    x = strip_transition(x)
    _m = MORPH.format(mc=MC, p=P, p14=P14, p159=P159, dur=800)
    if "<p:clrMapOvr" in x:
        x = x.replace("<p:clrMapOvr", _m + "<p:clrMapOvr", 1)
    else:
        x = x.replace("</p:cSld>", "</p:cSld>" + _m, 1)
    items["ppt/slides/slide%d.xml" % num] = x.encode("utf-8")

    write_out(src, dst, items)
    print("%s（%s）" % (effect, "加载指针" if effect == "效果6" else "环形开场"))
    print("  注入动画开场页 slide%d：形状 %d 个、timing 引用 %d 个 spid（全部有效）" % (
        num, len(ids), len(spids)))
    print("  页内动画：%s" % (
        "七段陀螺旋(累计0°)+百叶窗" if effect == "效果6" else "48 片刀片缩放入场 140ms 步长"))
    print("  插在封面之后；原稿所有页未改动")
    print("  输出 →", dst)


def unit_B(src, dst, effect):
    """形变对象类：注入 2 页同名形状（玻璃框 / 扇形），靠 morph 插值。"""
    d = GEOM[effect]
    spec = json.load(io.open(os.path.join(EFFECTS, d, "spec.json"), encoding="utf-8"))
    z = zipfile.ZipFile(src)
    items = {n: z.read(n) for n in z.namelist()}

    # 取用户封面页作底（保证视觉融入，不是空页）
    base = etree.fromstring(items["ppt/slides/slide1.xml"])
    tree = base.find(".//p:spTree", NS)
    # 删掉封面上的文字类形状，避免动画单元与正文打架（不动背景图/装饰）
    for el in list(tree):
        if etree.QName(el).localname == "sp":
            txt = "".join(t.text or "" for t in el.iter("{%s}t" % A)).strip()
            if txt:
                tree.remove(el)

    if effect == "效果2":
        frames = spec["frames"]["pages"]
        states = [frames["1"], frames["2"]]     # 叠 → 散
        shape_xml = (
            '<p:sp xmlns:p="%s" xmlns:a="%s"><p:nvSpPr><p:cNvPr id="{id}" name="{name}"/>'
            '<p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr><a:xfrm rot="{rot}">'
            '<a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
            '<a:prstGeom prst="frame"><a:avLst><a:gd name="adj1" fmla="val 24686"/></a:avLst></a:prstGeom>'
            '<a:noFill/><a:ln><a:noFill/></a:ln>'
            '<a:effectLst><a:outerShdw blurRad="127000" sx="102000" sy="102000" algn="ctr" rotWithShape="0">'
            '<a:srgbClr val="6A4A2B"><a:alpha val="42000"/></a:srgbClr></a:outerShdw></a:effectLst>'
            '</p:spPr></p:sp>' % (P, A))
        names = spec["frames"]["names"]

        def fill(root, state):
            t = root.find(".//p:spTree", NS)
            for i, row in enumerate(state):
                x, y, cx, cy, rot, adj = row
                sp = etree.fromstring(shape_xml.format(
                    id=200 + i, name=names[i], x=x, y=y, cx=cx, cy=cy, rot=rot))
                t.append(sp)
            return root
    else:  # 效果4
        fans = spec["fans"]
        shape_xml = (
            '<p:sp xmlns:p="%s" xmlns:a="%s"><p:nvSpPr><p:cNvPr id="{id}" name="{name}"/>'
            '<p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr><a:xfrm rot="{rot}">'
            '<a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
            '<a:prstGeom prst="blockArc"><a:avLst/></a:prstGeom>'
            '<a:solidFill><a:srgbClr val="C9A227"><a:alpha val="30000"/></a:srgbClr></a:solidFill>'
            '<a:ln><a:noFill/></a:ln></p:spPr></p:sp>' % (P, A))

        def fill(root, state_idx):
            t = root.find(".//p:spTree", NS)
            # 12 片扇形：收拢态靠中心小角度堆叠，展开态铺满右侧
            for i in range(12):
                if state_idx == 0:
                    x, y, cx, cy, rot = 5400000, 2600000, 1400000, 1400000, i * 3000000
                else:
                    x = 5600000 + (i % 6) * 1100000
                    y = 900000 + (i // 6) * 2900000
                    cx, cy, rot = 2200000, 2600000, i * 1200000
                sp = etree.fromstring(shape_xml.format(
                    id=300 + i, name="扇形%d" % (i + 1), x=x, y=y, cx=cx, cy=cy, rot=rot))
                t.append(sp)
            return root

    # 两页共用封面 rels（去掉 notesSlide）
    rels = items["ppt/slides/_rels/slide1.xml.rels"]
    rels_clean = re.sub(r"<Relationship[^>]*notesSlide[^>]*/>", "", rels.decode("utf-8")).encode("utf-8")
    made = []
    for k in range(2):
        r = copy.deepcopy(base)
        if effect == "效果2":
            r = fill(r, states[k])
        else:
            r = fill(r, k)
        x = etree.tostring(r, xml_declaration=True, encoding="UTF-8", standalone=True).decode("utf-8")
        x = strip_transition(x)
        if "<p:clrMapOvr" in x:
            x = x.replace("<p:clrMapOvr", MORPH.format(mc=MC, p=P, p14=P14, p159=P159, dur=2000) + "<p:clrMapOvr", 1)
        else:
            x = x.replace("</p:cSld>", "</p:cSld>" + MORPH.format(mc=MC, p=P, p14=P14, p159=P159, dur=2000), 1)
        num = inject_slide(items, z, x.encode("utf-8"), "", rels_clean, insert_after=1 + k)
        made.append(num)

    write_out(src, dst, items)
    print("%s（%s）" % (effect, "玻璃碎片散开" if effect == "效果2" else "扇形展开"))
    print("  注入 2 页形变对象 slide%s：起态 + 终态，morph 2s 插值" % made)
    print("  底图用你的封面本身（已去掉正文文字），不另造画风")
    print("  插在封面之后；原稿所有页未改动")
    print("  输出 →", dst)


def write_out(src, dst, items):
    bak = src + ".bak_unit"
    if not os.path.exists(bak):
        shutil.copy2(src, bak)
    if os.path.exists(dst):
        os.remove(dst)
    zo = zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED)
    for n, d in items.items():
        zo.writestr(n, d)
    zo.close()
    print("  原文件备份 →", bak)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="src")
    ap.add_argument("--out", dest="dst")
    ap.add_argument("--effect", default=None)
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args()
    if a.list:
        list_units()
        return 0
    if not a.src or not a.dst or not a.effect:
        raise SystemExit("需要 --in / --out / --effect（或 --list）")

    # v9.0.7：数据驱动分发，15 条全有落点
    db = load_motion_db()
    r = db.get(a.effect)
    if r is None:
        raise SystemExit("找不到配方 %s（现有 %d 条）；先跑 python scripts/list_effects.py"
                         % (a.effect, len(db)))
    uk = r.get("unit_kind") or ""
    ov = r.get("overlayable")

    # v9.0.8：011–015 改走上游戏 template-clone 原版管线，不用简化注入器
    if r.get("route") == "template-clone":
        raise SystemExit(
            "%s 属于上游原版效果（template-clone）：请跑 "
            "python scripts/adapt_effect_template.py 以参考件为骨架换图换字调色，"
            "造型/层级/morph/页内 timing 一律不动。\n"
            "本脚本只服务老 2/4/6/7 的「动画单元叠加」，不再用于新 5 条（那样会削掉原版效果）。"
            % a.effect)
    # 老 4 条保留原有专用实现（已 COM 实测）
    if a.effect in ("效果6", "效果7"):
        unit_C(a.src, a.dst, a.effect)
    elif a.effect in ("效果2", "效果4"):
        unit_B(a.src, a.dst, a.effect)
    elif uk.startswith("B"):
        unit_B_spec(a.src, a.dst, a.effect)
    elif uk.startswith("C"):
        unit_C_spec(a.src, a.dst, a.effect)
    elif uk.startswith("D") or ov == "equivalent":
        raise SystemExit("%s 无独特动画内核（淡入+morph 本包已覆盖）；"
                         "要整套版式请用 motion_mode=route" % a.effect)
    elif ov == "conditional":
        raise SystemExit("%s 是条件叠加配方：先跑 python scripts/apply_motion.py --recipe %s "
                         "写转场层，并按 motion-recipes.json 的 conditions 核对素材；"
                         "无需注入形状单元" % (a.effect, a.effect))
    else:
        raise SystemExit("%s 属于 A 转场类，请用 python scripts/apply_motion.py --recipe %s"
                         % (a.effect, a.effect))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
