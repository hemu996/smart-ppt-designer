#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
extract_style_brief.py — 从参考件提炼结构化 style_brief（v13 新增）

为什么需要它：
  以前"看参考稿"靠人眼，结果只能抓到几个颜色，换个题材风格就散了。
  这个脚本把参考件拆成可核对的字段：配色、字体气质、背景材质、光影、装饰元素、
  图片处理、留白比例、标题层级、图表样式、禁止元素，并明确区分
  「保留的版式骨架」与「替换的题材元素」——换题材不换风格。

输入：
  --pptx <参考稿.pptx>     读主题色、字体、版式母版、形状分布
  --image <参考图.png> ... 读主色、明暗、留白（需要 Pillow）
  --out <style_brief.json>

输出（style_brief.json）：
  {
    "palette": {...},       配色
    "typography": {...},    字体气质与层级
    "background": {...},    背景材质与光影
    "decoration": {...},    装饰元素
    "image_treatment": {...},  图片处理
    "whitespace": {...},    留白比例
    "chart_style": {...},   图表样式
    "forbidden": [...],     禁止元素
    "skeleton": [...],      保留的版式骨架（换题材不动）
    "subject_slots": [...], 替换的题材元素（换题材要换）
    "page_rules": {...},    按页型的构图规则
    "confidence": {...}     每个字段的证据强度
  }

降级：没有 Pillow 时 --image 分支跳过并在 confidence 里标 low；
      pptx 读不到主题时报 warn，仍输出可用骨架。
"""
import argparse
import io
import json
import os
import re
import sys
import zipfile

# ── 页型规则（v13）：不同页型不同构图，避免全套一个模板 ──────────────────
PAGE_RULES = {
    "cover": {
        "label": "封面",
        "composition": "主视觉偏一侧 + 大标题 + 信息行；允许书法主标",
        "anchors": ["书法/大号主标", "副标", "信息行", "装饰弧或色块"],
        "density": "低",
        "image_role": "整页背景或右侧主视觉",
        "why": ("左侧大字先让人知道这是什么事，右侧人物建立第一眼的重心与身份——"
                "两者分工，读者不读小字也能认出这是谁在讲什么。"),
        "must": ["标题必须是完整结论句或书名号主题", "有且只有一个视觉焦点"],
    },
    "toc": {
        "label": "目录",
        "composition": "左编号列表 + 右侧留白或小图；编号与章节名对齐",
        "anchors": ["章节编号", "章节名", "当前章节高亮"],
        "density": "低-中",
        "image_role": "可选小图，不抢主体",
        "must": ["编号与正文章节数一致"],
    },
    "section_divider": {
        "label": "章节页",
        "composition": "超大编号/大字 + 一句引子；背景可整页图",
        "anchors": ["超大章节编号", "章节标题", "引子一句"],
        "density": "极低",
        "image_role": "整页背景",
        "must": ["不能与目录页雷同"],
    },
    "concept": {
        "label": "核心判断页",
        "composition": "一句判断占主位 + 2–4 个支撑块；强调对比而非罗列",
        "anchors": ["判断句", "支撑块", "数据或案例"],
        "density": "中",
        "image_role": "概念插图或留白",
        "must": ["页面必须能一眼读出结论"],
    },
    "content": {
        "label": "内容/流程页",
        "composition": "栅格化的模块或流程带；模块之间要有亲密性分组",
        "anchors": ["模块标题", "流程箭头或序号", "关键数字"],
        "density": "中-高",
        "image_role": "局部示意图或图标",
        "why": ("大图先让人看懂「这一步在做什么」，细节图和数字再说明「做到了哪一步」——"
                "先给结论再给证据，不要反过来。"),
        "must": ["模块间距明显大于模块内间距"],
    },
    "data_chart": {
        "label": "数据/证据页",
        "composition": "大字数据或原生图表为主 + 一行解读；表格要有表头与对齐",
        "anchors": ["主数据大字", "图表", "解读一句"],
        "density": "中",
        "image_role": "只允许真实证据图，禁止生成图冒充",
        "why": ("数字要紧贴它对应的现场或证据，而不是把数字和照片分成两块——"
                "读者看到数字的同时能看到它从哪来。"),
        "must": ["数字必须可核对", "图表用原生对象而非截图"],
    },
    "closing": {
        "label": "结尾页",
        "composition": "一句话回扣开场问题 + 联系方式；不堆致谢语",
        "anchors": ["回扣句", "联系方式"],
        "density": "极低",
        "image_role": "整页背景或纯色+纹理",
        "must": ["不能只是\u201c谢谢\u201d两个字"],
    },
}

# 题材元素 vs 骨架：换题材时前者要换、后者不动
SKELETON_FIELDS = [
    "页边距与安全区", "标题基线与字号层级", "模块间距节奏", "导航位置",
    "页码与页脚位置", "图片容器比例", "色相数量上限", "留白率区间",
]
SUBJECT_SLOTS = [
    "主题名词与专有称谓", "配图内容与人物", "图标语义", "数据与案例",
    "装饰纹样题材", "章节命名",
]

# 功能位映射（v13.2，学自参考案例）：
# 「原图里什么东西，承担了什么视觉作用 → 新题材里用什么东西去承担同一个作用」。
# 这是换题材不换风格的关键：比只调色号高一个层级。
FUNCTIONAL_SLOTS = [
    {"original": "封面左侧大字", "function": "第一眼重心 + 说明这是什么",
     "replacement_hint": "新题材的主名词做成大字块，不用书法也可以"},
    {"original": "封面右侧人物", "function": "建立身份与信任",
     "replacement_hint": "换成新题材的主角（人物/器物/场景），保持半身或局部"},
    {"original": "内页顶部栏目条", "function": "统一整套的骨架与阅读起点",
     "replacement_hint": "保留位置与宽度，只换颜色与文字"},
    {"original": "细边框", "function": "给版面加被设计过的边界感",
     "replacement_hint": "保留线宽与内缩量，不换成粗描边"},
    {"original": "实拍材料特写", "function": "证明真实性与质感",
     "replacement_hint": "换成新题材的真实特写，不要用生成图冒充"},
    {"original": "光带/光束", "function": "引导视线、制造纵深",
     "replacement_hint": "换成新题材的材质性元素（纤维、经线、机械构件）"},
    {"original": "网格/矩阵", "function": "秩序感与信息分区",
     "replacement_hint": "换成新题材的结构性元素（纹理、织线、电路）"},
    {"original": "机械装置", "function": "复杂度与专业性",
     "replacement_hint": "换成新题材的工艺或设备细节"},
    {"original": "章节大编号", "function": "节奏标记与进度感",
     "replacement_hint": "保留编号字号与位置，只换配色"},
    {"original": "数据大字", "function": "结论的视觉落点",
     "replacement_hint": "换成新题材的关键数字，字号不降"},
]


def _read_theme(pptx_path):
    """从 ppt/theme/themeN.xml 抽配色与字体。返回 (colors, fonts, warn)。"""
    colors, fonts, warn = {}, {}, []
    try:
        z = zipfile.ZipFile(pptx_path)
    except Exception as e:
        return colors, fonts, ["打不开 %s: %s" % (os.path.basename(pptx_path), e)]

    themes = sorted(n for n in z.namelist() if re.match(r"ppt/theme/theme\d+\.xml$", n))
    if not themes:
        return colors, fonts, ["没有 ppt/theme，无法读配色"]

    try:
        xml = z.read(themes[0]).decode("utf-8", "replace")
    except Exception as e:
        return colors, fonts, ["主题读取失败: %s" % e]

    # a:srgbClr val="RRGGBB" 按出现顺序对应 dk1/lt1/dk2/lt2/accent1..6
    slots = ["dk1", "lt1", "dk2", "lt2", "accent1", "accent2",
             "accent3", "accent4", "accent5", "accent6"]
    found = re.findall(r'<a:srgbClr val="([0-9A-Fa-f]{6})"', xml)
    seen = []
    for c in found:
        c = c.upper()
        if c not in seen:
            seen.append(c)
    for i, c in enumerate(seen[:len(slots)]):
        colors[slots[i]] = "#" + c

    # 字体：a:latin typeface
    faces = re.findall(r'<a:latin typeface="([^"]+)"', xml)
    if faces:
        fonts["latin"] = faces[0]
    ea = re.findall(r'<a:ea typeface="([^"]+)"', xml)
    if ea:
        fonts["ea"] = ea[0]
    return colors, fonts, warn


def _read_layers(pptx_path):
    """统计每页形状/图片/文字数量，用于推断密度与图片处理方式。"""
    stats = {"slides": 0, "avg_shapes": 0, "avg_pics": 0, "avg_texts": 0,
             "cover_like": 0}
    try:
        z = zipfile.ZipFile(pptx_path)
    except Exception:
        return stats
    slides = [n for n in z.namelist()
              if re.match(r"ppt/slides/slide\d+\.xml$", n)]
    if not slides:
        return stats
    shapes = pics = texts = 0
    for n in slides:
        try:
            xml = z.read(n).decode("utf-8", "replace")
        except Exception:
            continue
        shapes += xml.count("<p:sp>")
        pics += xml.count("<p:pic>")
        texts += xml.count("<a:t>")
        # 整页图判据：只有 1 个 pic 且文字少于 4
        if xml.count("<p:pic>") == 1 and xml.count("<a:t>") < 4:
            stats["cover_like"] += 1
    n_slides = len(slides)
    stats["slides"] = n_slides
    stats["avg_shapes"] = round(shapes / n_slides, 1)
    stats["avg_pics"] = round(pics / n_slides, 1)
    stats["avg_texts"] = round(texts / n_slides, 1)
    return stats


def _read_images(paths):
    """从参考图抽主色与明暗。没有 Pillow 就跳过。"""
    out = {"colors": [], "brightness": None, "warn": []}
    try:
        from PIL import Image
    except ImportError:
        out["warn"].append("没有 Pillow，跳过参考图配色提取")
        return out

    from collections import Counter
    buckets = Counter()
    total = 0
    luma_sum = 0.0
    for p in paths:
        try:
            im = Image.open(p).convert("RGB")
        except Exception as e:
            out["warn"].append("%s 打不开: %s" % (os.path.basename(p), e))
            continue
        im.thumbnail((160, 160))
        for r, g, b in im.getdata():
            # 量化到 32 级，避免噪声
            buckets[(r // 32 * 32, g // 32 * 32, b // 32 * 32)] += 1
            luma_sum += 0.299 * r + 0.587 * g + 0.114 * b
            total += 1
    if total:
        for (r, g, b), _ in buckets.most_common(6):
            out["colors"].append("#%02X%02X%02X" % (r, g, b))
        avg = luma_sum / total
        out["brightness"] = "light" if avg > 140 else ("dark" if avg < 90 else "mid")
    return out


def build(pptx_paths, image_paths):
    colors, fonts, warn = {}, {}, []
    layer_stats = {"slides": 0, "avg_shapes": 0, "avg_pics": 0,
                   "avg_texts": 0, "cover_like": 0}
    for p in pptx_paths:
        c, f, w = _read_theme(p)
        warn.extend(w)
        if c and not colors:
            colors = c
        if f and not fonts:
            fonts = f
        ls = _read_layers(p)
        for k in layer_stats:
            layer_stats[k] += ls.get(k, 0)

    img = _read_images(image_paths)
    warn.extend(img["warn"])

    # 主色：优先主题 accent，其次参考图
    palette = {
        "primary": colors.get("dk2") or colors.get("accent1") or (img["colors"][0] if img["colors"] else None),
        "secondary": colors.get("accent1") or (img["colors"][1] if len(img["colors"]) > 1 else None),
        "accent": colors.get("accent2") or (img["colors"][2] if len(img["colors"]) > 2 else None),
        "background": colors.get("lt1"),
        "text": colors.get("dk1"),
        "extracted_from_images": img["colors"],
        "_rule": "色相不超过 2 个主色相；accent 只做点缀，不铺面",
    }

    brightness = img["brightness"]
    if not brightness and palette["background"]:
        try:
            v = int(palette["background"][1:3], 16)
            brightness = "light" if v > 140 else ("dark" if v < 90 else "mid")
        except Exception:
            brightness = "mid"

    density = "中"
    if layer_stats["avg_shapes"] >= 18:
        density = "高"
    elif layer_stats["avg_shapes"] <= 6:
        density = "低"

    brief = {
        "_note": ("v13 style_brief：从参考件提炼的可核对字段。"
                  "skeleton 换题材不动，subject_slots 换题材要换。"),
        "palette": palette,
        "typography": {
            "ea_face": fonts.get("ea"),
            "latin_face": fonts.get("latin"),
            "temper": "稳重" if (fonts.get("ea") or "").find("黑") >= 0 else "待定",
            "title_hierarchy": ["封面主标 40–54pt", "页标题 24–28pt",
                                "模块标题 16–18pt", "正文 14–16pt", "注释 10–11pt"],
            "_rule": "同一页最多 2 个字族；字号层级差 ≥ 1.6 倍才读得出主次",
        },
        "background": {
            "brightness": brightness,
            "material": "渐变/纹理/淡纹样三选一，禁止纯平白底",
            "light_and_shadow": "主光来自上方或侧上；投影克制，不用重阴影",
        },
        "decoration": {
            "kinds": ["细线框", "局部色块", "弧线或切角", "纹理带", "角标/印章位"],
            "rule": "每页 2–4 个装饰，面积不超过页面 1/5；装饰不得压正文",
        },
        "image_treatment": {
            "avg_pics_per_slide": layer_stats["avg_pics"],
            "whole_page_images": layer_stats["cover_like"],
            "rule": ("只把背景、场景、纹理、装饰和无文字视觉层交给生图；"
                     "标题/正文/数据/表格/图表文字一律原生对象"),
            "photo_priority": "真实照片优先；生成图不得冒充真实人物、场景或证据",
        },
        "whitespace": {
            "target_ratio": "0.35–0.5",
            "rule": "留白靠不对称实现（主体偏侧、大片留空），不靠四边等距",
        },
        "chart_style": {
            "kind": "原生图表，禁止截图",
            "labels": "数据标签直接标值，不做图例猜谜",
            "max_series": 4,
        },
        "forbidden": [
            "整页图片压标题（除非是封面/章节页的整页背景）",
            "纯平白底 + 大标题的单薄封面",
            "整页只有卡片阵列，没有主视觉",
            "装饰与内容无关（纯凑数）",
            "同一份内重复使用同一张图",
            "把文字烘焙进图片",
            "深色底大面积铺开（除非内容要求）",
        ],
        "skeleton": SKELETON_FIELDS,
        "subject_slots": SUBJECT_SLOTS,
        "functional_map": FUNCTIONAL_SLOTS,
        "_functional_map_rule": ("换题材不换风格的关键：先看原设计里每个元素在承担什么视觉作用，"
                                 "再决定新题材用什么去承担同一个作用。只换色号会散。"),
        "density": {"level": density,
                    "avg_shapes_per_slide": layer_stats["avg_shapes"],
                    "avg_texts_per_slide": layer_stats["avg_texts"]},
        "page_rules": PAGE_RULES,
        "confidence": {
            "palette": "high" if colors else ("mid" if img["colors"] else "low"),
            "typography": "high" if fonts else "low",
            "density": "high" if layer_stats["slides"] else "low",
            "page_rules": "high",
        },
        "source": {
            "pptx": [os.path.basename(p) for p in pptx_paths],
            "images": [os.path.basename(p) for p in image_paths],
            "slides_seen": layer_stats["slides"],
        },
        "warnings": warn,
    }
    return brief


def main(argv):
    ap = argparse.ArgumentParser(
        description="从参考 PPT / 参考图提炼结构化 style_brief")
    ap.add_argument("--pptx", action="append", default=[],
                    help="参考稿 .pptx（可多次给）")
    ap.add_argument("--image", action="append", default=[],
                    help="参考图（可多次给）")
    ap.add_argument("--out", required=True, help="输出 style_brief.json")
    ap.add_argument("--stdout", action="store_true", help="同时打印到标准输出")
    a = ap.parse_args(argv[1:])

    if not a.pptx and not a.image:
        print(json.dumps({"ok": False,
                          "error": "至少给一个 --pptx 或 --image"}, ensure_ascii=False))
        return 2

    missing = [p for p in a.pptx + a.image if not os.path.isfile(p)]
    if missing:
        print(json.dumps({"ok": False, "error": "文件不存在: %s" % missing},
                         ensure_ascii=False))
        return 2

    brief = build(a.pptx, a.image)
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with io.open(a.out, "w", encoding="utf-8") as f:
        json.dump(brief, f, ensure_ascii=False, indent=1)
    payload = {"ok": True, "out": a.out,
               "palette_confidence": brief["confidence"]["palette"],
               "density": brief["density"]["level"],
               "warnings": brief["warnings"]}
    print(json.dumps(payload, ensure_ascii=False))
    if a.stdout:
        print(json.dumps(brief, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
