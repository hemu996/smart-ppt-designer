# -*- coding: utf-8 -*-
"""主链出稿后叠加动效内核（v9.0.4；v9.0.7 适配 15 条配方）。

v9.0.7：上游 ppt-effects v1.1.0 新增 011–015 后，本脚本对 15 条全部给出
**明确的落点**，不再静默只加转场：
  · conditional（效果11/13）→ 打印素材条件，提醒先核对
  · unit_kind=B/C（效果12/14/15）→ 提示还有动画单元待 apply_effect_unit.py 注入
  · equivalent / overlayable=False → 明确的错误或等价说明

与 ppt-master 链的区别：本脚本**不换链、不加页、不改版式**，
只在已生成的 .pptx 上做两件事：
  L1 转场层：把每页的转场改成 p159:morph byObject（或自动换片），
             并写 mc:AlternateContent + fade 兜底（旧版 PowerPoint 不会打不开）。
  L2 延续对象层（可选）：给每页注入一个同名 morph_ribbon 细带，
             宽度按页序线性递增 —— Morph 靠同名对象跨页插值，
             翻页时进度带连续生长（V14 先例）。

用法：
  python scripts/apply_motion.py --in deck.pptx --out out.pptx --recipe 效果5
  python scripts/apply_motion.py --in deck.pptx --out out.pptx --recipe 效果5 --no-ribbon
  python scripts/apply_motion.py --in deck.pptx --verify
  python scripts/apply_motion.py --in deck.pptx --restore   # 从 .bak_motion 还原

幂等：重复运行先清旧转场/旧 ribbon 再写。
安全：不删任何形状、不动 rels、不碰 notesSlide（避免 PowerPoint 拒绝打开）。
"""
import argparse
import hashlib
import io
import json
import os
import re
import shutil
import sys
import zipfile

sys.stdout.reconfigure(encoding="utf-8")

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
RECIPES = os.path.join(ROOT, "assets", "motion-recipes.json")

P = "http://schemas.openxmlformats.org/presentationml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
P14 = "http://schemas.microsoft.com/office/powerpoint/2010/main"
P159 = "http://schemas.microsoft.com/office/powerpoint/2015/09/main"

# 画布 13.333 × 7.5 in
W_EMU, H_EMU = 12192000, 6858000
RIBBON_X, RIBBON_Y = 1417320, 6752844
RIBBON_W0, RIBBON_W1 = 1097280, 10223520   # 1.20 → 11.18 in
RIBBON_H = 50292

MORPH = (
    '<mc:AlternateContent xmlns:mc="{mc}" xmlns:p="{p}" xmlns:p14="{p14}" xmlns:p159="{p159}">'
    '<mc:Choice Requires="p159">'
    '<p:transition spd="{spd}" p14:dur="{dur}"><p159:morph option="byObject"/></p:transition>'
    '</mc:Choice>'
    '<mc:Fallback><p:transition spd="{spd}"><p:fade/></p:transition></mc:Fallback>'
    '</mc:AlternateContent>'
)
AUTO = (
    '<mc:AlternateContent xmlns:mc="{mc}" xmlns:p="{p}" xmlns:p14="{p14}">'
    '<mc:Choice Requires="p14">'
    '<p:transition spd="{spd}" p14:dur="{dur}" advTm="{adv}"><p:fade/></p:transition>'
    '</mc:Choice>'
    '<mc:Fallback><p:transition spd="{spd}" advTm="{adv}"><p:fade/></p:transition></mc:Fallback>'
    '</mc:AlternateContent>'
)
FADE = '<p:transition xmlns:p="{p}" spd="med"><p:fade/></p:transition>'

RIBBON_SP = (
    '<p:pic xmlns:p="{p}" xmlns:a="{a}" xmlns:r="{r}">'
    '<p:nvPicPr><p:cNvPr id="{id}" name="morph_ribbon"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr>'
    '<p:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></p:blipFill>'
    '<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
    '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
    '<a:solidFill><a:srgbClr val="C9A227"/></a:solidFill><a:ln><a:noFill/></a:ln>'
    '</p:spPr></p:pic>'
)


def load_recipes():
    with io.open(RECIPES, encoding="utf-8") as f:
        return json.load(f)


def slide_files(z):
    ns = [n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
    return sorted(ns, key=lambda n: int(re.search(r"(\d+)", n).group(1)))


def strip_transition(x):
    x = re.sub(r"<mc:AlternateContent.*?</mc:AlternateContent>", "", x, flags=re.S)
    x = re.sub(r"<p:transition\b.*?</p:transition>", "", x, flags=re.S)
    x = re.sub(r"<p:transition\b[^>]*/>", "", x)
    return x


def strip_ribbon(x):
    return re.sub(r"<p:pic>(?:(?!</p:pic>).)*?name=\"morph_ribbon\".*?</p:pic>", "", x, flags=re.S)


def find_first_image_rid(z, slide_name):
    rel = "ppt/slides/_rels/" + os.path.basename(slide_name) + ".rels"
    if rel not in z.namelist():
        return None
    s = z.read(rel).decode("utf-8", "ignore")
    m = re.search(r'Id="(rId\d+)"[^>]*Type="[^"]*/image"', s)
    return m.group(1) if m else None


def next_shape_id(x):
    ids = [int(i) for i in re.findall(r'<p:cNvPr id="(\d+)"', x)]
    return max(ids) + 1 if ids else 2


def transition_xml(recipe):
    tr = recipe["transition"]
    dur = tr.get("duration_ms", 800)
    spd = tr.get("spd", "slow")
    vals = dict(mc=MC, p=P, p14=P14, p159=P159, spd=spd, dur=dur,
                adv=tr.get("auto_advance_ms", 2000))
    if tr.get("advance") == "auto" and tr.get("effect") == "slow_fade":
        return AUTO.format(**vals)
    if tr.get("effect") == "morph":
        return MORPH.format(**vals)
    return FADE.format(**vals)


def apply(src, dst, recipe_id, with_ribbon):
    db = load_recipes()
    recipe = next((r for r in db["recipes"] if r["id"] == recipe_id), None)
    if recipe is None:
        raise SystemExit("找不到配方 " + recipe_id)
    if recipe["overlayable"] is False:
        raise SystemExit("%s 属于 L3 整套版式层，主链不能叠加；请走 ppt-master 链" % recipe_id)
    if recipe["overlayable"] == "equivalent":
        raise SystemExit("%s 无独特动画内核（本包淡入+morph 已覆盖）；要整套版式请用 motion_mode=route"
                         % recipe_id)

    # v9.0.7：条件类与动画单元类，明确告知落点，避免「只加转场就算适配」
    conds = recipe.get("conditions") or []
    if conds:
        print("[条件] %s 叠加前请核对素材：" % recipe_id)
        for c in conds:
            print("   ·", c)
    uk = recipe.get("unit_kind") or ""
    if uk.startswith(("B", "C")) and recipe["overlayable"] == "unit":
        print("[提示] %s 还含 %s 动画单元；本脚本只写转场层（L1）。"
              "完整效果请再跑：python scripts/apply_effect_unit.py --in <稿> --out <成片> --effect %s"
              % (recipe_id, uk, recipe_id))

    zin = zipfile.ZipFile(src, "r")
    items = {n: zin.read(n) for n in zin.namelist()}
    slides = slide_files(zin)
    trans = transition_xml(recipe)
    patched = ribbons = 0
    # effect=none 的配方（如效果15 单页路径动画）不该给每页加转场
    no_transition = recipe["transition"].get("effect") == "none"

    for i, name in enumerate(slides):
        x = items[name].decode("utf-8", "ignore")
        x = strip_transition(x)
        if not no_transition:
            # OOXML 顺序：p:cSld → p:clrMapOvr → p:transition → p:timing
            # 转场必须插在 clrMapOvr 之前，插到 </p:sld> 前会让 PowerPoint 拒绝打开（v9.0.7 实测）
            if "<p:clrMapOvr" in x:
                x = x.replace("<p:clrMapOvr", trans + "<p:clrMapOvr", 1)
            else:
                x = x.replace("</p:cSld>", "</p:cSld>" + trans, 1)
            patched += 1
        if with_ribbon:
            x = strip_ribbon(x)
            w = int(RIBBON_W0 + (RIBBON_W1 - RIBBON_W0) * (i / max(1, len(slides) - 1)))
            rid = find_first_image_rid(zin, name)
            if rid:
                sp = RIBBON_SP.format(p=P, a=A, r=R, id=next_shape_id(x),
                                      rid=rid, x=RIBBON_X, y=RIBBON_Y,
                                      cx=w, cy=RIBBON_H)
                x = x.replace("</p:spTree>", sp + "</p:spTree>")
                ribbons += 1
        items[name] = x.encode("utf-8")

    bak = src + ".bak_motion"
    if not os.path.exists(bak):
        shutil.copy2(src, bak)
    if os.path.exists(dst):
        os.remove(dst)
    zo = zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED)
    for n, d in items.items():
        zo.writestr(n, d)
    zo.close()
    zin.close()
    print("配方 %s（%s）" % (recipe_id, recipe["name"]))
    if no_transition:
        print("  转场：跳过（effect=none，单页路径动画配方；动画单元请用 apply_effect_unit.py）")
    else:
        print("  转场写入 %d 页（%s）" % (patched, recipe["transition"]["effect"]))
    print("  延续对象 morph_ribbon %d 页" % ribbons)
    print("  原文件已备份 →", bak)
    print("  输出 →", dst)


def verify(path):
    z = zipfile.ZipFile(path)
    slides = slide_files(z)
    morph = auto = fade = ribbon = 0
    for n in slides:
        x = z.read(n).decode("utf-8", "ignore")
        morph += 1 if "p159:morph" in x else 0
        auto += 1 if "advTm=" in x else 0
        fade += 1 if ("<p:fade/>" in x and "AlternateContent" not in x) else 0
        ribbon += 1 if 'name="morph_ribbon"' in x else 0
    print("页数 %d | morph %d | 自动换片 %d | 纯fade %d | ribbon %d | CRC %s" % (
        len(slides), morph, auto, fade, ribbon, "OK" if z.testzip() is None else "BAD"))
    return 0 if morph or auto else 1


def restore(src):
    bak = src + ".bak_motion"
    if not os.path.exists(bak):
        raise SystemExit("没有备份 " + bak)
    shutil.copy2(bak, src)
    print("已从备份还原 →", src)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="src", required=True)
    ap.add_argument("--out", dest="dst")
    ap.add_argument("--recipe", default="效果5")
    ap.add_argument("--no-ribbon", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--restore", action="store_true")
    a = ap.parse_args()
    if a.verify:
        return verify(a.src)
    if a.restore:
        return restore(a.src)
    if not a.dst:
        raise SystemExit("需要 --out")
    apply(a.src, a.dst, a.recipe, not a.no_ribbon)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
