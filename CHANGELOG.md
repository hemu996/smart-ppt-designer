# 更新日志（技能包本体）

本文件记录 `smart-ppt-designer` 技能包的改动。插件（smart-ppt-studio）的日志在同目录的
`../smart-ppt-studio/CHANGELOG.md`。

## v13.3 — 2026-12-04

**大纲移到对话里（用户指定）**

材料给定后直接在对话里出逐页大纲表格（页码 / 页型 / 判断 / 支撑材料），
写完停下等确认；用户指页码就只改那一页，不整份重排。SKILL.md 第 2 步已改写，
并新增独立小节写清 5 条规则。插件里的大纲 tab 降级到「更多」。

**新增 `scripts/key_calligraphy.py`：白底书法图抠透明底**

生图模型给的书法图是白底黑字，直接贴到深色封面会出现白方块。
这个脚本逐像素按亮度算 soft alpha（不是硬切），墨迹保留、纸白透明、
中间羽化避免锯齿。实测 1536×1024 的书法图 `ink_ratio 0.0903`。

**`build_pptx.js` 三处修复**

| 问题 | 根因 | 修法 |
|---|---|---|
| 深色封面出现两块浅色方块 | 图片比例不匹配时两侧填补用 `secondary`+20 透明度 | 改按页面明暗选色，暗场用主色且透明度降到 8 |
| 整页背景图两侧留白 | `addImageFitEl` 一律走 contain | 整页背景（`image_role=background` 且宽度≈画布）改走 cover 裁切 |
| 透明底 PNG 两侧被填色 | 书法图也被当成普通图填补 | 识别 `template/image_path` 含 calligraphy 的元素，跳过填补 |

**实测效果（刺绣文化 → 换题材稿）**

封面：白方块消失，书法字透出；副标/caption 改亮色后可读。
第 2 页：三道工序完整（补了 03 落针正文），正文不再压底部装饰线。
第 3 页：数据来源加半透明底板，深色纹理上看得清。
生图：`images_fallback: 0 条`，5 张图全部真实生成并嵌入。


## v13.2 — 2026-12-04

**新增「参考风格提炼 → 按页型定规则 → 逐页写视觉提示词 → 三页样张验收」四步流程**

起因：从参考件出发做稿时，靠肉眼"抓几个颜色"，换个题材风格就散。
根子在于只抽了表层（色号），没抽结构（哪个元素在承担什么视觉作用）。

- **新增 `scripts/extract_style_brief.py`**
  从参考 PPT / 参考图提炼结构化 `style_brief`，输出十个可核对字段：
  配色、字体气质、背景材质、光影、装饰元素、图片处理、留白比例、标题层级、
  图表样式、禁止元素。每项带 `confidence`（high/mid/low），说清依据强度。
- **区分骨架与题材**
  `skeleton` 列出换题材不动的东西（页边距、标题基线、间距节奏、导航位置、
  图片容器比例、色相上限、留白区间）；`subject_slots` 列出换题材要换的东西
  （主题名词、配图内容、图标语义、数据案例、纹样题材、章节命名）。
- **新增 `functional_map`（最关键）**
  十组"原图元素承担什么作用 → 新题材用什么承担同一个作用"的映射。
  例：原图光带承担引导视线，新题材可换成纤维/经线/机械构件——换载体不换作用。
  只调色号会散架。
- **七类页型规则**（cover / toc / section_divider / concept / content /
  data_chart / closing），每类给 `composition`、`anchors`、`density`、
  **`why`**、`must`。`why` 回答"为什么这样放"，不只是"放在哪"。
- **新增 `scripts/sample_gate.py`**
  三页样张门：`pick` 自动选封面 + 最密内容页 + 数据页；`check` 跑 6+1 项验收
  （核心判断可读 / 标题突出 / 锚点足够 / 文字可读 / 数据准确 / 装饰不压正文 /
  三页风格统一）；`record` 支持每页留两套候选并记选择理由。
- **`page-plan-template.json` 增加逐页视觉字段**
  `page_type`、`visual_prompt`、`reference_role`、`composition`、
  `visual_anchors`、`negative_prompt`、`image_role`、`editable_overlay`。
- **`validate_plan.py` 新增检查**
  `style_brief` 完整度、`page_type` 合法性、`visual_prompt` 存在与非空、
  **文字烘焙风险词**（"写上/标题/显示数字"等直接判 error）、
  `negative_prompt` 含 `no text`、`editable_overlay` 为真、`image_role` 合法。
- **`score_deck.py` 新增 v13 视觉层次四维**
  `画面平`（内容页元素 < 6 或缺主视觉）、`锚点不足`（内容锚点 < 2）、
  `装饰压正文`（重叠 > 0.15in²）、`页型雷同`（同类型页元素签名完全一致）。
  这四个维度命中的页会计入最弱页权重，交给重写环节。
- **SKILL.md 新增 §6.5**，写清四步流程与铁律。

**保留不动**：字体白名单（`fonts.whitelist` 10 项）、`cover_layers` 五项、
封面多层叠加渲染、既有 13 步工作流与 29 条红线。

## 实测记录（2026-12-04）

| 项 | 命令 | 结果 |
|---|---|---|
| 风格提炼 | `extract_style_brief.py --pptx 16页-国奖水准红金风格PPT.pptx` | ok，palette 置信 high，密度"高"，7 类页型生成 |
| 样张挑选 | `sample_gate.py pick --plan examples/example_page_plan.json` | 选出 cover / dense / data 三页 |
| 样张验收 | `sample_gate.py check ...` | **抓出 8 项失败**：锚点不足 2 处、文字 <12pt 6 处、装饰压正文 3 处 |
| 计划校验 | `validate_plan.py examples/example_page_plan.json` | 新检查全部生效，示例稿报"缺 style_brief / visual_prompt / editable_overlay" |

样张门在示例稿上抓出的问题，正是"画面太平、装饰压字"这类以前只靠肉眼才能发现的问题。

## 已知限制

- `extract_style_brief.py` 的 `temper`（字体气质）目前只按"黑体/宋体"粗判，
  更细的气质判断仍需人工确认。
- `functional_map` 是十组通用映射，不是从参考图自动学出来的；换题材时
  需人工确认"新题材的这个元素，是否真的承担了同一个作用"。
- 三页样张门依赖计划里的 `claim` / `element` 坐标，若计划本身没写清，
  样张门只能报警告，不能用它代替人眼看样张。
- 生图降级：没有可用生图工具时只输出提示词清单，不生成图。
