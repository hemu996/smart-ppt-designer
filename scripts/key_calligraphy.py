#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
key_calligraphy.py — 把白底书法图抠成透明底（v13.3 新增）

为什么需要它：
  生图模型产出的书法图是白底黑字。直接贴到深色封面上会出现一个白色方块，
  把整个封面的质感毁掉。config.cover_title 要求"透明底书法 PNG"，
  但生图工具给不了透明底，所以中间必须有一道抠白。

用法：
  python key_calligraphy.py --in 书法.png --out 书法_透明.png
  python key_calligraphy.py --in 书法.png --out 书法_透明.png --threshold 235 --feather 12

原理：
  逐像素判断"有多接近白"，用 soft alpha（不是硬切）避免锯齿：
    alpha = clamp((threshold - luminance) / feather_range, 0, 1)
  墨迹（暗）保留不透明，纸白（亮）变全透明，中间过渡带做羽化。
  黑墨本身不改变颜色，只改 alpha，所以书法笔画不会发灰。
"""
import argparse
import json
import sys


def key_white(src, dst, threshold=235, feather=18, darken=0):
    try:
        from PIL import Image
    except ImportError:
        return {"ok": False, "error": "需要 Pillow：pip install Pillow"}

    im = Image.open(src).convert("RGBA")
    w, h = im.size
    px = im.load()

    lo = threshold - feather   # 到这个亮度以下 = 完全不透明
    hi = threshold             # 到这个亮度以上 = 完全透明

    kept = 0
    for y in range(h):
        for x in range(w):
            r, g, b, a = px[x, y]
            lum = 0.299 * r + 0.587 * g + 0.114 * b
            if lum >= hi:
                alpha = 0
            elif lum <= lo:
                alpha = 255
            else:
                # 线性羽化
                alpha = int(255 * (hi - lum) / max(1, hi - lo))
            if alpha > 0:
                kept += 1
                # 可选：把墨迹压深，避免抠图后笔画发灰
                if darken:
                    r = max(0, int(r * (1 - darken)))
                    g = max(0, int(g * (1 - darken)))
                    b = max(0, int(b * (1 - darken)))
            px[x, y] = (r, g, b, alpha)

    im.save(dst, "PNG")
    ratio = kept / float(w * h)
    return {
        "ok": True, "out": dst, "size": [w, h],
        "ink_ratio": round(ratio, 4),
        "alpha_min": 0, "alpha_max": 255,
        "note": ("ink_ratio 是保留像素比例；书法字一般 0.05–0.25，"
                 "过小说明阈值太高把笔画也抠掉了，过大说明背景没清干净"),
    }


def main(argv):
    ap = argparse.ArgumentParser(description="白底书法图抠成透明底")
    ap.add_argument("--in", dest="src", required=True)
    ap.add_argument("--out", dest="dst", required=True)
    ap.add_argument("--threshold", type=int, default=235,
                    help="亮度高于此值视为纯白（默认 235）")
    ap.add_argument("--feather", type=int, default=18,
                    help="羽化带宽（默认 18），越大过渡越柔")
    ap.add_argument("--darken", type=float, default=0.0,
                    help="墨迹压深比例 0–0.3，默认 0 不改色")
    a = ap.parse_args(argv[1:])
    r = key_white(a.src, a.dst, a.threshold, a.feather, a.darken)
    print(json.dumps(r, ensure_ascii=False))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
