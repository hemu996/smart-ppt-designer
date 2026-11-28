# -*- coding: utf-8 -*-
"""生成「动效配方可选菜单」——做 PPT 时给用户自己挑一条。

数据源是 15 份 spec.json，不手写表格；以后新增效果会自动进菜单。
用法：
    python scripts/list_effects.py            # 人读表格
    python scripts/list_effects.py --json     # 机读，供 UI/侧边栏用
    python scripts/list_effects.py --id 效果9 # 单条详情
"""
import argparse
import glob
import io
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EFFECTS = os.path.join(ROOT, "subskills", "ppt-effects", "effects")

# 高级感 / 动画复杂度分级（编辑判断，不是机器测量）。
# 依据：各 spec.json 的动画结构——单次形变的信息量越大、越"一下到位"，越能撑高级感；
# 逐元素排队出现反而显廉价（用户明确嫌过"一个个顺序出现太久"）。
# 星级只用于"排序 + 让用户在菜单里一眼挑到"，不写入评分、不改默认、不自动套用。

# v1.3.0 实测档位（2026-11-29）：full=一键注入页内动画；basic=只注入通用平滑切换；
# generate=需按 recipe + 参考件现做，脚本不能一键完成。
INJECT = {
    "效果2": "full", "效果4": "full", "效果6": "full", "效果7": "full",
    "效果1": "basic", "效果3": "basic", "效果5": "basic", "效果9": "basic",
    "效果10": "basic", "效果11": "basic", "效果12": "basic", "效果13": "basic",
    "效果14": "basic", "效果18": "basic", "效果20": "basic",
    "效果8": "generate", "效果15": "generate", "效果16": "generate",
    "效果17": "generate", "效果19": "generate", "效果21": "generate",
    "效果22": "generate",
}
INJECT_LABEL = {"full": "✅ 一键", "basic": "⚠️ 基础版", "generate": "🔧 需生成"}

# 适用场景（给用户挑的时候用，不代替用户决定）
SCENE = {
    "效果1": "汇报/通用",   "效果2": "发布会/产品",  "效果3": "学术/极简",
    "效果4": "开场/热闹",   "效果5": "汇报/答辩",    "效果6": "科技/单页",
    "效果7": "大赛/路演",   "效果8": "纯文字/无素材", "效果9": "高端/沉稳",
    "效果10": "国风/政务",  "效果11": "国风/多图",   "效果12": "科技/几何",
    "效果13": "文学/意境",  "效果14": "产品/图集",   "效果15": "国风/诗意",
    "效果16": "封面/无素材", "效果17": "汇报/长稿",   "效果18": "路演/电影感",
    "效果19": "情景/故事",  "效果20": "相册/历程",   "效果21": "开场/文字",
    "效果22": "摄影/展览",
}

TIER = {
    "效果7":  (3, "48 片刀片扫光 + 圆形取景 + 四字散排，单次形变量最大"),
    "效果2":  (3, "四块玻璃叠起→散开→排成一行，整面一次性变换"),
    "效果4":  (3, "12 片扇形收拢后一下展开成扇面"),
    "效果10": (3, "金线稿塔 + 光晕光束 + 斜切带，层次最厚"),
    "效果9":  (3, "深蓝弧线 + 圆形取景 + 超大数字，19 页慢速自动换片"),
    "效果3":  (2, "巨型字母位移 + 照片整页穿插，自动换片"),
    "效果5":  (2, "三页共用底图、正文随翻页上滚"),
    "效果8":  (2, "33 页纯矢量整份版式，不依赖照片"),
    "效果1":  (1, "标题自左、斜切色块自右滑入，2 页"),
    "效果6":  (1, "单页指针旋转 + 标题淡入"),
    # v1.1.0 新增 011–015（上游 dd00562，2026-11-11）
    "效果12": (3, "六边形旋转：白线外框旋转 + 图片填充内六边形，单次形变量大"),
    "效果14": (3, "立体图片轮播：01–10 标签 + 主图缩略图左右推拉，层次最厚"),
    "效果11": (2, "中式滑转：竖版面板滑动换页，N 图→N+1 页"),
    "效果13": (2, "模糊遮罩：模糊底图 + 大字三段位移，可 1–5 图"),
    "效果15": (1, "枫叶飘动：单页满版底图 + 枫叶路径飘动"),
    # v1.3.0 新增 018–022（上游 2026-11-27，共 22 个效果）
    "效果18": (2, "摄像机动态转场：遮罩旋转 + 平滑切换做镜头甩动，1 张横图"),
    "效果20": (2, "照片接力转场：画布外待命→成为整页背景→下一张进场"),
    "效果19": (3, "情景演绎双版本：电话对话→五张招式卡，抠图/免抠图两版"),
    "效果22": (2, "园林摄影集：33 页相机取景式相册，四章 + 四角相机参数"),
    "效果21": (1, "词云开场：13 段文字飞入旋转成词云，白字黑底"),
}
TIER_LABEL = {3: "★★★ 复杂/高级", 2: "★★ 中等", 1: "★ 简洁"}

# v9.0.4：叠加可用性直接读 assets/motion-recipes.json（唯一数据源），
# 不在菜单脚本里另写一套，避免与 apply_motion.py / validate_plan.py 不一致。
MOTION_DB = os.path.join(ROOT, "assets", "motion-recipes.json")
try:
    MOTION = {r["id"]: r for r in json.load(io.open(MOTION_DB, encoding="utf-8"))["recipes"]}
except Exception as _e:
    sys.stderr.write("[warn] 读 motion-recipes.json 失败：%s\n" % _e)
    MOTION = {}


def load():
    out = []
    for f in sorted(glob.glob(os.path.join(EFFECTS, "*", "spec.json"))):
        d = json.load(io.open(f, encoding="utf-8"))
        m = d.get("materials") or {}
        variants = m.get("variants") or {}
        req = m.get("requirement") or ""
        if not req and variants:
            req = "；".join(
                "%s：%s" % (k, (v.get("requirement") or v.get("note") or "").strip())
                for k, v in variants.items() if isinstance(v, dict))
        n_pages = ""
        s = d.get("summary") or ""
        import re
        mm = re.search(r"(\d+)\s*页", s)
        if mm:
            n_pages = mm.group(1) + " 页"
        mn, mx = m.get("min"), m.get("max")
        if mn is None and variants:
            nums = [v.get("min") for v in variants.values() if isinstance(v, dict) and v.get("min") is not None]
            if nums:
                mn = min(nums)
            nums = [v.get("max") for v in variants.values() if isinstance(v, dict) and v.get("max") is not None]
            if nums:
                mx = max(nums) if all(x is not None for x in nums) else None
        pics = "0（纯版式）" if mn == 0 else (
            str(mn) if mx is None or mn == mx else "%s–%s" % (mn, mx))
        if variants:
            pics += "（分档）"
        out.append({
            "id": d.get("id"),
            "name": d.get("name"),
            "summary": s,
            "pages": n_pages,
            "pics": pics,
            "requirement": (req or "见 spec.json").replace("\n", " "),
            "preview": d.get("preview"),
            "variants": list(variants.keys()),
            "dir": os.path.relpath(os.path.dirname(f), ROOT).replace("\\", "/"),
            "tier": TIER.get(d.get("id"), (0, ""))[0],
            "tier_label": TIER_LABEL.get(TIER.get(d.get("id"), (0, ""))[0], "—"),
            "tier_reason": TIER.get(d.get("id"), (0, ""))[1],
            "route": (lambda m: ("原版骨架适配（template-clone）" if m.get("route") == "template-clone"
                          else "主链叠加"))(MOTION.get(d.get("id"), {})),
            "route_key": (lambda m: ("template-clone" if m.get("route") == "template-clone"
                              else "overlay"))(MOTION.get(d.get("id"), {})),
            "motion_mode": (lambda m: (
                "unit 动画单元（形变对象）" if m.get("unit_kind", "").startswith("B") else
                "unit 动画单元（页内 timing）" if m.get("unit_kind", "").startswith("C") else
                "等价覆盖（本包已有）" if m.get("overlayable") == "equivalent" else
                "route 换链（L3 整套版式）" if m.get("overlayable") is False else
                "overlay 叠加（有适用条件）" if m.get("overlayable") == "conditional" else
                "overlay 叠加（可）"))(MOTION.get(d.get("id"), {})),
            "overlayable": MOTION.get(d.get("id"), {}).get("overlayable"),
            "motion_layer": MOTION.get(d.get("id"), {}).get("layer", "—"),
            "min_slides": (MOTION.get(d.get("id"), {}).get("continuation") or {}).get("min_slides", "任意"),
            "conditions": "；".join(MOTION.get(d.get("id"), {}).get("conditions", [])),
        })
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--id", default=None, help="只看某一条，如 效果9")
    a = ap.parse_args()
    rows = load()
    if a.id:
        rows = [r for r in rows if r["id"] == a.id]
        if not rows:
            print("找不到", a.id)
            return 1
    # 统一排序：人读表格 / --json / 侧边栏都用同一顺序，避免三处不一致
    rows.sort(key=lambda r: (-r["tier"], str(r["id"])))
    if a.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return 0
    print("可选动效配方（共 %d 条；★ 为高级感/复杂度编辑判断，仅供挑选参考）" % len(rows))
    print("排序只代表「更能撑起高级感」，**不是默认选择**——选哪条由用户定。\n")
    print("| 高级感 | 代号 | 名称 | 适合 | 能否一键 | 一句话 |")
    print("|---|---|---|---|---|---|")
    for r in rows:
        inj = INJECT.get(r["id"], "generate")
        print("| %s | %s | %s | %s | %s | %s |" % (
            r["tier_label"], r["id"], r["name"],
            SCENE.get(r["id"], "—"), INJECT_LABEL[inj],
            r["summary"].replace("|", "/")))
    print("\n★ 页数说明：表中「页数」是原参考稿的内容长度，不是动画门槛。")
    print("   v9.0.4 起动画内核已与页数/版式解耦：overlay 叠加模式不换链、不加页、不改版式。")
    print("\n目标：增加 PPT 的高级感（优先复杂、单次形变、一下到位；不要逐元素排队蹦出来）。")
    print("但**必须让用户自己选**：不要把 ★★★ 当默认值，不要替用户挑，不要跳过这一步。")
    print("23 个选项：以上 22 条 + 「不用，走常规构建」（默认）。")
    print("选「不用」→ design_brief.animation_library_enabled = false（默认）。")
    print("选某条 → true，并写 motion_mode + motion_recipe = 代号；主链正常出稿后按档位注入。")
    print("")
    print("## 怎么摆给用户（2026-11-29 用户指定，必守）")
    print("1. 先问用途：汇报 / 答辩 / 路演 / 学术 / 国风 / 产品展示")
    print("2. 按场景只筛 3-5 条，不要把 22 条全铺开")
    print("3. 每条给：名称 / 适合场合 / 能否一键 / 一句话理由")
    print("4. 明确标出你的 ★推荐，并说清为什么推它，然后停下等用户选")
    print("5. 用户说「你定」才可代选，且要说明理由")
    print("6. 推「🔧 需生成」档时必须先说清：这条要现做，不是点一下就成")
    print("")
    print("## 三档怎么执行")
    print("✅ 一键（效果 2/4/6/7）：scripts/apply_effect_unit.py --in --out --effect <代号>")
    print("   → 产出含页内 timing 动画，实测可被 PowerPoint 打开。")
    print("⚠️ 基础版（其余 11 条）：scripts/apply_motion.py --in --out --recipe <代号>")
    print("   → 写入的是通用平滑切换(morph)，该效果自己的独特形态没有还原。")
    print("   必须向用户说明这一点，不能宣称“已套用 XX 效果”。")
    print("🔧 需生成：读 effects/<目录>/recipe.md + reference/*.pptx 现做，脚本不覆盖。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
