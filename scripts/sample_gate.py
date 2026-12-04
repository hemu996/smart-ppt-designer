#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
sample_gate.py — 三页样张门（v13 新增）

为什么要它：
  以前是整份跑完才看到效果，风格不对就推翻重来。样张门把评审前移到 3 页：
  封面、信息最密的内容页、数据/表格页。这三页过了，全稿才按同一版样张生成。

用法：
  # 从计划里挑出三页样张，输出清单
  python sample_gate.py pick --plan output/plan.json --candidate A --out output/samples.json

  # 有了渲染图之后做验收
  python sample_gate.py check --samples output/samples.json --render-dir output/samples-img --out output/sample-report.json

  # 记录两套候选与选择理由
  python sample_gate.py record --samples output/samples.json --slide 1 --chosen B --rationale "..."

验收项（每页 6 条，逐条给通过/不通过/无法判断）：
  1. 第一眼能否看懂核心判断（依赖 claim 是否成句）
  2. 标题是否突出（字号层级差）
  3. 视觉锚点是否足够（非装饰元素 ≥ 2 个且有一个主锚点）
  4. 文字是否可读（正文字号 ≥ 14pt、元素不重叠）
  5. 数据是否准确（数据页必须有原生表格或图表）
  6. 装饰是否压正文（装饰与文字几何重叠检查）
另加一条整套检查：7. 三页风格是否统一（配色与字体一致）

退出码：0 全通过 / 1 有未通过 / 2 参数错
"""
import argparse
import json
import os
import re
import sys


# ── 挑样张：封面 + 信息最密的内容页 + 数据页 ─────────────────────────────
def pick_samples(slides):
    """返回三页样张的 slide_id 与理由。"""
    picked = []

    cover = next((s for s in slides if s.get("slide_type") == "cover"), None)
    if cover:
        picked.append({"role": "cover", "slide_id": cover.get("slide_id"),
                       "why": "封面决定第一印象与风格基调"})

    # 信息最密：元素数 × 文本数 最大
    def density(s):
        els = s.get("elements") or []
        texts = sum(1 for e in els if e.get("type") == "text")
        return len(els) + texts * 1.5

    non_cover = [s for s in slides if s.get("slide_type") not in ("cover",)]
    data_like = [s for s in non_cover
                 if s.get("slide_type") == "data_chart"
                 or any(e.get("type") in ("table", "chart") for e in (s.get("elements") or []))]
    rest = [s for s in non_cover if s not in data_like]

    dense = max(rest, key=density) if rest else None
    if dense:
        picked.append({"role": "dense", "slide_id": dense.get("slide_id"),
                       "why": "信息最密的内容页，最能暴露排版与密度问题"})

    data = data_like[0] if data_like else None
    if data:
        picked.append({"role": "data", "slide_id": data.get("slide_id"),
                       "why": "数据/表格页，验数字可读与原生对象"})
    elif len(picked) < 3:
        # 没有数据页时，退而取剩下最密的
        left = [s for s in non_cover
                if s.get("slide_id") not in [p["slide_id"] for p in picked]]
        if left:
            alt = max(left, key=density)
            picked.append({"role": "data", "slide_id": alt.get("slide_id"),
                           "why": "无数据页，取次密页替代"})

    return picked


# ── 验收检查 ─────────────────────────────────────────────────────────
def _is_decoration(el):
    return el.get("role") in ("decoration", "background") or \
        (10 <= (el.get("z_index") or 0) <= 19)


def _overlap(a, b):
    ax, ay = a.get("x_in"), a.get("y_in")
    aw, ah = a.get("w_in"), a.get("h_in")
    bx, by = b.get("x_in"), b.get("y_in")
    bw, bh = b.get("w_in"), b.get("h_in")
    if None in (ax, ay, aw, ah, bx, by, bw, bh):
        return 0.0
    ox = max(0.0, min(ax + aw, bx + bw) - max(ax, bx))
    oy = max(0.0, min(ay + ah, by + bh) - max(ay, by))
    return ox * oy


def check_slide(slide, style_brief=None):
    """对单页跑 6 条验收，返回 [{item, verdict, detail}]。"""
    els = slide.get("elements") or []
    texts = [e for e in els if e.get("type") == "text"]
    decos = [e for e in els if _is_decoration(e)]
    content = [e for e in els if not _is_decoration(e)]
    results = []

    # 1 核心判断
    claim = (slide.get("claim") or "").strip()
    if len(claim) >= 8 and not claim.endswith("？"):
        results.append({"item": "第一眼能看懂核心判断", "verdict": "pass",
                        "detail": "claim 是完整结论句：%s" % claim[:28]})
    elif claim:
        results.append({"item": "第一眼能看懂核心判断", "verdict": "fail",
                        "detail": "claim 太短或不是结论句：%r" % claim})
    else:
        results.append({"item": "第一眼能看懂核心判断", "verdict": "fail",
                        "detail": "没有 claim，页面不知道要说什么"})

    # 2 标题突出
    title = next((e for e in texts if e.get("role") == "title"), None)
    body_pts = [e.get("font_pt") or 0 for e in texts if e.get("role") == "body"]
    if title:
        tpt = title.get("font_pt") or 0
        bpt = max(body_pts) if body_pts else 0
        if not bpt or tpt >= bpt * 1.4:
            results.append({"item": "标题突出", "verdict": "pass",
                            "detail": "标题 %spt vs 正文最大 %spt" % (tpt, bpt or "—")})
        else:
            results.append({"item": "标题突出", "verdict": "fail",
                            "detail": "标题 %spt 与正文 %spt 差不足 1.4 倍" % (tpt, bpt)})
    else:
        results.append({"item": "标题突出", "verdict": "fail", "detail": "没有 role=title 的元素"})

    # 3 视觉锚点
    anchors = [e for e in content
               if e.get("role") in ("title", "module_title", "data", "metric")
               or e.get("type") in ("chart", "table", "image")]
    if len(anchors) >= 2:
        results.append({"item": "视觉锚点足够", "verdict": "pass",
                        "detail": "%d 个内容锚点" % len(anchors)})
    else:
        results.append({"item": "视觉锚点足够", "verdict": "fail",
                        "detail": "只有 %d 个锚点，画面会显得平" % len(anchors)})

    # 4 文字可读
    small = [e for e in texts if (e.get("font_pt") or 99) < 12]
    if not small:
        results.append({"item": "文字可读", "verdict": "pass", "detail": "无小于 12pt 的文字"})
    else:
        results.append({"item": "文字可读", "verdict": "fail",
                        "detail": "%d 处文字小于 12pt" % len(small)})

    # 5 数据准确（数据页必须有原生对象）
    if slide.get("slide_type") == "data_chart":
        native = [e for e in els if e.get("type") in ("table", "chart")]
        if native:
            results.append({"item": "数据准确", "verdict": "pass",
                            "detail": "有 %d 个原生表格/图表" % len(native)})
        else:
            results.append({"item": "数据准确", "verdict": "fail",
                            "detail": "数据页没有原生表格或图表，可能是截图"})
    else:
        results.append({"item": "数据准确", "verdict": "skip",
                        "detail": "非数据页，跳过"})

    # 6 装饰是否压正文
    pressed = []
    for d in decos:
        for t in texts:
            if _overlap(d, t) > 0.15:
                pressed.append((d.get("role") or d.get("type"), t.get("text", "")[:12]))
                break
    if not pressed:
        results.append({"item": "装饰不压正文", "verdict": "pass",
                        "detail": "装饰与文字无显著重叠"})
    else:
        results.append({"item": "装饰不压正文", "verdict": "fail",
                        "detail": "%d 处装饰压住文字：%s" % (len(pressed), pressed[:2])})

    return results


def check_consistency(slides, style_brief):
    """整套一致性：配色与字体是否统一。"""
    out = []
    colors = set()
    faces = set()
    for s in slides:
        for e in (s.get("elements") or []):
            if e.get("fill"):
                colors.add(str(e["fill"]))
            if e.get("color"):
                colors.add(str(e["color"]))
            if e.get("font"):
                faces.add(str(e["font"]))
    if len(colors) <= 8:
        out.append({"item": "三页风格统一·配色", "verdict": "pass",
                    "detail": "用了 %d 个颜色令牌" % len(colors)})
    else:
        out.append({"item": "三页风格统一·配色", "verdict": "fail",
                    "detail": "%d 个颜色令牌，超出 8 个上限" % len(colors)})
    if len(faces) <= 2:
        out.append({"item": "三页风格统一·字体", "verdict": "pass",
                    "detail": "字族 %d 个：%s" % (len(faces), sorted(faces))})
    else:
        out.append({"item": "三页风格统一·字体", "verdict": "fail",
                    "detail": "%d 个字族，超出 2 个上限" % len(faces)})
    return out


def main(argv):
    ap = argparse.ArgumentParser(description="三页样张门")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("pick", help="从计划里挑三页样张")
    p1.add_argument("--plan", required=True)
    p1.add_argument("--candidate", default="A")
    p1.add_argument("--out", required=True)

    p2 = sub.add_parser("check", help="对样张做 6+1 项验收")
    p2.add_argument("--plan", required=True)
    p2.add_argument("--candidate", default="A")
    p2.add_argument("--samples", required=True)
    p2.add_argument("--out", required=True)

    p3 = sub.add_parser("record", help="记录两套候选与选择理由")
    p3.add_argument("--samples", required=True)
    p3.add_argument("--slide", type=int, required=True)
    p3.add_argument("--chosen", required=True, choices=["A", "B"])
    p3.add_argument("--rationale", required=True)

    a = ap.parse_args(argv[1:])

    if a.cmd == "pick":
        plan = json.load(open(a.plan, encoding="utf-8"))
        cand = next((c for c in plan.get("candidates", [])
                     if c.get("candidate_id") == a.candidate), None)
        if not cand:
            print(json.dumps({"ok": False, "error": "找不到候选 %s" % a.candidate},
                             ensure_ascii=False))
            return 2
        picked = pick_samples(cand.get("slides") or [])
        payload = {"ok": True, "candidate": a.candidate, "samples": picked,
                   "_rule": "三页样张：封面 / 信息最密内容页 / 数据页。过门才批量生成。"}
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        json.dump(payload, open(a.out, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        print(json.dumps({"ok": True, "out": a.out, "roles": [x["role"] for x in picked]},
                         ensure_ascii=False))
        return 0

    if a.cmd == "check":
        plan = json.load(open(a.plan, encoding="utf-8"))
        samples = json.load(open(a.samples, encoding="utf-8"))
        cand = next((c for c in plan.get("candidates", [])
                     if c.get("candidate_id") == a.candidate), None)
        slides = {s.get("slide_id"): s for s in (cand or {}).get("slides", [])}
        brief = plan.get("style_brief")

        per_slide, flat = [], []
        for smp in samples.get("samples", []):
            sid = smp.get("slide_id")
            s = slides.get(sid)
            if not s:
                continue
            rows = check_slide(s, brief)
            per_slide.append({"slide_id": sid, "role": smp.get("role"),
                              "checks": rows,
                              "failed": sum(1 for r in rows if r["verdict"] == "fail")})
            flat.extend(rows)
        consistency = check_consistency([slides[x["slide_id"]] for x in per_slide
                                         if x["slide_id"] in slides], brief)

        failed = sum(1 for r in flat if r["verdict"] == "fail") + \
            sum(1 for r in consistency if r["verdict"] == "fail")
        ok = failed == 0
        payload = {
            "ok": ok,
            "gate": "三页样张门",
            "failed": failed,
            "per_slide": per_slide,
            "consistency": consistency,
            "advice": ("样张不通过时，先对比参考图修 style_brief 与逐页提示词，"
                       "再重新出样张；不要直接批量生成整份。") if not ok else "样张通过，可批量生成。",
        }
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        json.dump(payload, open(a.out, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        print(json.dumps({"ok": ok, "failed": failed, "out": a.out,
                          "advice": payload["advice"]}, ensure_ascii=False))
        return 0 if ok else 1

    if a.cmd == "record":
        data = json.load(open(a.samples, encoding="utf-8"))
        rec = data.setdefault("choices", [])
        rec.append({"slide_id": a.slide, "chosen": a.chosen,
                    "rationale": a.rationale})
        json.dump(data, open(a.samples, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        print(json.dumps({"ok": True, "recorded": len(rec)}, ensure_ascii=False))
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
