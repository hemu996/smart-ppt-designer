# -*- coding: utf-8 -*-
"""按上游原版 template-clone 管线做「内容适配」，不是往用户稿子上加占位形状。

做法（对齐上游 eff13_swap.py 的口径）：
  1) 以 013_模糊遮罩/reference/效果13.pptx 为骨架（自带 5 页 morph + 满页模糊图 + 大字位移）
  2) 换图：把《生涯发展报告》的 5 张图，按清晰层/模糊层角色整体替换（上游原逻辑）
  3) 换字：把参考件的占位文字（主标题/副标题/正文/标签/谢谢）换成生涯发展报告的真实内容
  4) 调色：把参考件的强调色往用户稿的宣纸米黄 / 墨褐 / 朱砂 / 金 靠
  5) 造型、层级、morph、页内 timing **一律不动** —— 这就是「按他原本那样来」

输出：一份独立成稿，可直接放映；用户原稿全程不动。
"""
import io
import json
import os
import re
import sys
import zipfile

sys.stdout.reconfigure(encoding="utf-8")
from lxml import etree
from PIL import Image, ImageEnhance, ImageFilter

P = "http://schemas.openxmlformats.org/presentationml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PR = "http://schemas.openxmlformats.org/package/2006/relationships"
NS = {"p": P, "a": A}

HERE = os.path.dirname(os.path.abspath(__file__))
SK = r"C:\Users\34787\.dsh\skills\smart-ppt-designer"
REF = os.path.join(SK, "subskills", "ppt-effects", "effects",
                   "013_模糊遮罩", "reference", "效果13.pptx")
ASSETS = r"D:\文档\deepseek-harness\default-workspace\_sy_assets"
OUT = r"D:\文档\deepseek-harness\default-workspace\技能包交付\试验_生涯发展报告_效果13_原版适配.pptx"

TW, TH = 1920, 1080

# 用户稿的视觉基底（实测）
PAPER = "DDD5C4"   # 宣纸米黄
INK = "23201A"     # 墨褐
CINNABAR = "B7372A"  # 朱砂
GOLD = "C9A227"    # 金

# 5 页的适配文案：取自《生涯发展报告》真实内容，按参考件的 4 个文字槽位
PAGES_TEXT = [
    {"主标题": "生涯发展报告", "副标题": "从一笔分录开始", "正文": "把审计师这条路拆成四年可核对的动作", "标签": "全国大学生职业规划大赛 · 成长赛道"},
    {"主标题": "自我认知", "副标题": "我在意的不是数字", "正文": "是数字背后那笔业务发生了什么", "标签": "01 / 05"},
    {"主标题": "职业认知", "副标题": "三份文件、四个数字", "正文": "一条新规，把行业口径说清楚", "标签": "02 / 05"},
    {"主标题": "计划与实施", "副标题": "四年动作", "正文": "与已经落地的四件事", "标签": "04 / 05"},
    {"主标题": "谢谢", "副标题": "评估与调整", "正文": "三个触发点与两个已知风险", "标签": "何敉宁 · 广东科技学院 会计学（2+2）"},
]

IMGS = ["image1.png", "image2.png", "image3.png", "image4.png", "image5.png"]


def tone_to_paper(im, target=196.0, weight=0.55):
    """把图片整体亮度往用户稿的宣纸米黄基底靠（避免上游参考件暗页/白页跳变）。"""
    a = __import__("numpy").asarray(im).astype("float32")
    lum = a.mean(axis=2).mean()
    f = (target / max(lum, 1.0)) ** weight
    a = a * f
    # 往米黄 (221,213,196) 轻微偏移，融入暖纸感
    paper = __import__("numpy").array([221, 213, 196], dtype="float32")
    a = a * 0.72 + paper * 0.28
    a = __import__("numpy").clip(a, 0, 255).astype("uint8")
    return Image.fromarray(a)


def variants(path):
    """原图 + 模糊压暗版（上游 eff13_swap.py 同款逻辑），再统一到宣纸基底。"""
    im = Image.open(path).convert("RGB")
    sc = max(TW / im.width, TH / im.height)
    im2 = im.resize((int(im.width * sc + .5), int(im.height * sc + .5)), Image.LANCZOS)
    l, t = (im2.width - TW) // 2, (im2.height - TH) // 2
    sharp = tone_to_paper(im2.crop((l, t, l + TW, t + TH)))
    blur = ImageEnhance.Brightness(
        sharp.filter(ImageFilter.GaussianBlur(50))).enhance(0.82)
    blur = tone_to_paper(blur, target=178.0, weight=0.45)
    b1, b2 = io.BytesIO(), io.BytesIO()
    sharp.save(b1, "JPEG", quality=92)
    blur.save(b2, "JPEG", quality=90)
    return b1.getvalue(), b2.getvalue()


def recolor(x):
    """把参考件的强调色往用户稿的宣纸/墨褐/朱砂靠，不动造型。"""
    # 参考件里的白色/浅色文字 → 纸白；深色 → 墨褐；亮金 → 用户稿的金
    x = x.replace('val="FFFFFF"', 'val="FDF6E9"')
    x = x.replace('val="000000"', 'val="%s"' % INK)
    x = x.replace('val="C9A227"', 'val="%s"' % GOLD)
    # 参考件自带的冷蓝/亮橙强调块 → 用户稿的墨褐/朱砂/金
    for cold in ("1F4E79","2E6E9E","4472C4","005BAC","2D6CB5"):
        x = x.replace('val="%s"' % cold, 'val="%s"' % INK)
    for hot in ("ED7D31","F79646","FFC000","E97132"):
        x = x.replace('val="%s"' % hot, 'val="%s"' % CINNABAR)
    return x


def replace_text(x, mapping):
    """按参考件占位文字逐槽替换，保留原有的 run 属性（字号/字体/颜色不动）。"""
    root = etree.fromstring(x.encode("utf-8") if isinstance(x, str) else x)
    for t in root.iter("{%s}t" % A):
        if t.text and t.text.strip() in mapping:
            t.text = mapping[t.text.strip()]
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    pairs = [variants(os.path.join(ASSETS, f)) for f in IMGS]
    z = zipfile.ZipFile(REF)
    items = {n: z.read(n) for n in z.namelist()}
    z.close()

    slides = sorted((n for n in items if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                    key=lambda s: int(re.search(r"slide(\d+)", s).group(1)))
    print("骨架页数:", len(slides))

    SHARP = {"image1.jpg", "image3.jpg", "image5.jpg",
             "hdphoto1.jpg", "hdphoto2.jpg", "hdphoto3.jpg"}
    BLUR = {"image2.jpg", "image4.jpg", "image6.jpg", "grass_blur.jpg"}

    for idx, sname in enumerate(slides):
        sharp, blur = pairs[idx % len(pairs)]
        rname = sname.replace("slides/", "slides/_rels/") + ".rels"
        if rname in items:
            rels = items[rname].decode("utf-8")
            for base in re.findall(r'Target="\.\./media/([^"]+)"', rels):
                if base in SHARP:
                    new = "ad_p%d_sharp.jpg" % (idx + 1)
                    items["ppt/media/" + new] = sharp
                elif base in BLUR:
                    new = "ad_p%d_blur.jpg" % (idx + 1)
                    items["ppt/media/" + new] = blur
                else:
                    continue
                rels = rels.replace('Target="../media/%s"' % base,
                                    'Target="../media/%s"' % new)
            rels = re.sub(r'Target="\.\./media/[^"]+\.wdp"',
                          'Target="../media/ad_p%d_sharp.jpg"' % (idx + 1), rels)
            items[rname] = rels.encode("utf-8")

        # 换字 + 调色（动画与造型一律不动）
        sx = items[sname].decode("utf-8", "ignore")
        sx = recolor(sx)
        sx = replace_text(sx.decode("utf-8") if isinstance(sx, bytes) else sx,
                          PAGES_TEXT[idx % len(PAGES_TEXT)])
        items[sname] = sx if isinstance(sx, bytes) else sx.encode("utf-8")
        print("  P%d 换图+换字: %s" % (idx + 1, PAGES_TEXT[idx % 5]["主标题"]))

    ct = items["[Content_Types].xml"].decode("utf-8")
    if 'Extension="jpg"' not in ct:
        ct = ct.replace("</Types>",
                        '<Default Extension="jpg" ContentType="image/jpeg"/></Types>')
    items["[Content_Types].xml"] = ct.encode("utf-8")

    if os.path.exists(OUT):
        os.remove(OUT)
    zo = zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED)
    for k, v in items.items():
        zo.writestr(k, v)
    zo.close()
    print("\n输出 →", OUT, "%.2f MB" % (os.path.getsize(OUT) / 1048576))
    # 自检：动画形态是否保留
    zz = zipfile.ZipFile(OUT)
    morph = sum(1 for n in slides if "p159:morph" in zz.read(n).decode("utf-8", "ignore"))
    print("保留 morph 页:", morph, "/", len(slides))
    print("CRC:", zz.testzip() or "OK")


if __name__ == "__main__":
    main()
