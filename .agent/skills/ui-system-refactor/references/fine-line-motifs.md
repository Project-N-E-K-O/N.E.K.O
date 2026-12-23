# 晴窗与星辉 · 极简手绘细线稿（星图线描）纹样生成方案与可复用提示词

本文沉淀了 N.E.K.O. 插件管理页卡片背景 **极简手绘细线稿 / 星图线描（Fine-Line Sketchbook Filigree）** 的完整视觉规范、工程实现、内置实体语义映射策略与**开箱即用的 AI 生成提示词模板**，可直接复用到知识库卡片、角色卡、小剧场剧本卡、空状态插画、使魔面板等任意「晴窗与星辉」界面中。

> 现役双态联动：当前插件管理页卡片默认采用 **「晴窗日间双色纸雕色块 ↔ 星辉夜间极简星图细线」** 双态方案（30 组纹样 1:1 同物件对齐，利用 `--nk-refract-opacity` 纯 CSS 零分叉淡入淡出切换）：晴窗日间呈柔和通透的和纸色块（见姊妹手册 [双色剪纸（瓷感纸雕）纹样方案](duotone-papercut-motifs.md) 与 `pluginCardPaperCutMotifs.ts`），星辉夜间同一物件无缝化为本手册的深靛星图金丝（`pluginCardMotifs.ts`）。若其他页面希望日夜全程纯细线，可直接套用第二节独立 CSS 配方。

---

## 一、核心美学语言与适用边界

### 1.1 双主题呈现效果（同一份 SVG + CSS 自动通配）
- **晴窗（日间）**：瓷白玻璃卡片右上角浮现一笔轻盈的冰青/天青手绘细线与点睛樱花粉，像晴窗下精致的手账钢笔线描（`--nk-refract-opacity: .78`，静置透明度约 `0.40`，悬停约 `0.56`）。
- **星辉（夜间）**：同一套 `--nk-*` 语义变量自动转为深靛夜空上的细金星图金丝（champagne gold filigree）与玫瑰粉微光（`--nk-refract-opacity: 0`，静置透明度 `0.31`，悬停 `0.45`）。

### 1.2 为什么优先推荐极简细线稿
1. **空气感极强**：开放式描边（`fill: none`）天然透出玻璃卡底与冰晶折光，不需要 `<mask>` 即可与任何背景层次融合，也不易在大面积网格中显得喧宾夺主。
2. **细节承载力高**：能清晰刻画呆猫三缕刘海、耳内绒毛折痕、闹钟指针、放大镜经纬弧、书页纹路等精巧细节，而不会糊成实心色块。
3. **不抢正文与控件**：始终锚定卡片**右上呼吸区**（`top: 2px; right: 2px; width: clamp(74px, 34%, 92px)`），`pointer-events: none; user-select: none; aria-hidden="true"`，自然避开标题、两行简介与右下「打开界面」按钮。

---

## 二、零硬编码双主题 CSS 配方（可直接复用）

```css
.fine-line-motif {
  /* 仅依赖 --nk-* 语义变量，严禁硬编码 hex 与 [data-theme="dark"] 分叉 */
  --motif-line: color-mix(in srgb, var(--nk-line-strong) 66%, var(--nk-primary) 34%);
  --motif-accent: color-mix(in srgb, var(--nk-primary) 82%, var(--nk-line-strong) 18%);

  /* --nk-refract-opacity 晴窗为 .78，星辉/黑金为 0：
   * 静置：晴窗约 0.40（0.3997）、星辉 0.31；悬停：晴窗约 0.56（0.5592）、星辉 0.45 */
  --motif-rest-opacity: calc(0.31 + var(--nk-refract-opacity, 0) * 0.115);
  --motif-hover-opacity: calc(0.45 + var(--nk-refract-opacity, 0) * 0.14);

  position: absolute;
  top: 2px;
  right: 2px;
  width: clamp(74px, 34%, 92px);
  aspect-ratio: 122 / 104;
  pointer-events: none;
  user-select: none;
  opacity: var(--motif-rest-opacity);
  transform-origin: 86% 16%;
  transition:
    opacity var(--nk-t-base) var(--nk-ease),
    transform var(--nk-t-base) var(--nk-ease);
}

/* 卡片悬停时仅微亮并轻度放大，严禁给卡片本身加 translateY 位移 */
.card:hover .fine-line-motif {
  opacity: var(--motif-hover-opacity);
  transform: scale(1.03);
}

/* 统一圆头圆角手绘笔触 */
.m-l, .m-a, .m-f, .m-bs {
  fill: none;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.m-l  { stroke: var(--motif-line);   stroke-width: 1.7; }               /* 主轮廓 */
.m-f  { stroke: var(--motif-line);   stroke-width: 1.35; opacity: .86; } /* 内构辅线/绒毛/折痕 */
.m-a  { stroke: var(--motif-accent); stroke-width: 1.65; }              /* 主色点睛线（发环/菱格/星轨） */
.m-bs { stroke: var(--nk-pink);      stroke-width: 1.55; opacity: .90; } /* 樱粉暖色线（指针/内垫/心跳弧） */
.m-e  { fill: var(--motif-line);     opacity: .92; }                    /* 极小实心焦点（豆豆眼） */
.m-b  { fill: var(--nk-pink);        opacity: .92; }                    /* 暖粉点睛实心（腮红/小爱心/花蕊） */
.m-s  { fill: var(--motif-accent);   opacity: .88; }                    /* 次级实心四芒星 ✦ */
.m-sb { fill: var(--nk-primary);     opacity: .96; }                    /* 焦点亮四芒星 ✦ */
.m-d  { fill: var(--motif-accent);   opacity: .82; }                    /* 星尘微点 r=1.4..1.8 */

@media (prefers-reduced-motion: reduce) {
  .fine-line-motif { transition: none; }
}
```

> **底缘轻融技巧**：对于高度接近画布底缘的半身角色/垂发图案（如 `daimao`），可单独给细线层补一条 `-webkit-mask-image: linear-gradient(180deg, black 0%, black 79%, transparent 99%)`（及标准 `mask-image`），让垂落线条在接近正文区之前自然淡隐。  
> **日夜双态联动写法**：若与 [双色纸雕方案](duotone-papercut-motifs.md) 组合为「日间纸雕 ↔ 夜间细线」（插件管理页现役方案），用 `--motif-day-mix: clamp(0, calc(var(--nk-refract-opacity, 0) / 0.78), 1)` 控制日间纸雕层 `opacity: var(--motif-day-mix)`、夜间细线层 `opacity: calc(1 - var(--motif-day-mix))`，静置透明度按 `calc(0.31 - var(--motif-day-mix) * 0.075)` 自动衔接晴窗 `0.235` 与星辉 `0.31`（悬停 `0.35` / `0.45`），全程零 `[data-theme="dark"]` 分叉。参考实现见 [`PluginCardMotif.vue`](../../../../frontend/plugin-manager/src/components/plugin/PluginCardMotif.vue)。

---

## 三、手绘细线稿几何工艺规范（122×104 坐标系）

1. **三档笔触层级（避免全图一刀切等粗）**：
   - **主轮廓 `L`（`1.7`）**：勾勒物件大形，线条连贯圆润，多用 `Q` / `C` 贝塞尔弧线，尽量保留手绘开放留白感。
   - **内部辅线 `F`（`1.35`，86% 不透明）**：只画最能交代质感的 2–5 笔（如猫耳绒毛折痕、云内弧、书页手写波纹、表盘刻度、镜头反光弧），克制不堆密线。
   - **主色/暖粉点睛 `A`（`1.65`）+ `BS`（`1.55`）+ `B` / `SB`**：每组图案必须包含 1 处主色强调线或亮四芒星 `✦`（`SB`），并尽量点缀 1 处 `--nk-pink` 暖粉笔触或小实心（腮红、指针、封蜡爱心、草莓、幸运叶），让线稿既有晴空/星辉清透感，又不至于冷冰冰。
2. **安全构图与避让红线**：
   - `viewBox="0 0 122 104"`，核心主体落在 `x ∈ [22, 108]`、`y ∈ [14, 92]`，常规物件配合 `rotate(-14° ~ +14°)` 轻盈倾角；对角线构图长物（如魔杖 `crystal-wand`、斜向发带 `ribbon`、钥匙等）可按构图需要放宽至 `±28° ~ ±32°`。
   - 伴随星点 `✦` 与星尘圆点（`r = 1.4..1.8`）优先放在左下或右上余白，**避免堆在画布最左上方**（贴近长标题末尾）。
   - 对称花瓣、四叶草、五芒星等几何体优先用三角函数脚本算点，保证视觉对称与弧度流畅。
3. **禁用大块实心填充**：
   - 实心填充仅允许用于极小点睛元素（四芒星 `✦`、豆豆眼、腮红椭圆、迷你封蜡爱心、星尘圆点），**严禁**给主体外壳加 `fill`，否则破坏细线稿独有的空气通透感。

---

## 四、内置语义映射 + 确定性分配协议

参考实现：[`frontend/plugin-manager/src/components/plugin/pluginCardMotifs.ts`](../../../../frontend/plugin-manager/src/components/plugin/pluginCardMotifs.ts) 与 [`PluginCardMotif.vue`](../../../../frontend/plugin-manager/src/components/plugin/PluginCardMotif.vue)。

解析优先级三层递进：
1. **显式 `motifId` 属性**：组件支持可选 `motifId`，命中即直接渲染（便于预览、自定义配置或按分类指定）。
2. **官方内置实体语义表（`BUILTIN_PLUGIN_MOTIFS`）**：对固定内置插件/核心模块建立显式语义映射，保证**内置项语义永远贴合功能，且未来扩充纹样池数量时绝不漂移**：
   - `lifekit`（生活助手：天气/出行/生活服务）→ `sunny-umbrella`（晴窗晴雨伞）
   - `memo_reminder`（备忘提醒：定时闹钟/提醒）→ `cat-alarm`（猫耳小闹钟）
   - `web_search`（网络搜索：联网探索）→ `star-loupe`（星芒放大镜）
   - `mcp_adapter`（MCP 适配器：连接并桥接工具）→ `orbit-bridge`（双星连环桥）
3. **第三方/动态实体确定性哈希**：其余实体通过 `hashPluginId(id) % PLUGIN_CARD_MOTIFS.length` 均匀分布到 30 组。这 30 款的款数和顺序不能动，新款放 `STAR_MAP_MOTIFS`，见姊妹手册第四节。
   - **编码注意**：`hashPluginId` 按 JS 的 UTF-16 码元（`charCodeAt`）逐位计算 CRC-32 多项式（`0xedb88320`），对纯 ASCII ID 与标准 IEEE CRC-32 等价，但对非 ASCII 字符（如中文 ID）与 UTF-8 字节版 CRC-32 不同；脚本预计算槽位时**必须直接调用参考实现 `hashPluginId`**。

---

## 五、可复用 AI 生成提示词模板（直接复制使用）

后续在任何新页面或新组件需要批量生成同款「晴窗与星辉」极简手绘细线稿纹样时，可直接复制下面这段提示词并替换 `【】` 内容：

```markdown
请为 Project N.E.K.O.（「晴窗与星辉」设计语言）生成【数量，例如 6 或 12】组「极简手绘细线稿 / 星图线描（Fine-Line Sketchbook Filigree）」风格纯 SVG 背景纹样，用于【使用场景，例如：知识库卡片右上角 / 剧本卡片水印 / 使魔面板角标】。

### 主题物件清单（若对应内置模块请注明语义绑定）
1. 【物件 1，例如：猫耳小闹钟（对应备忘提醒）】
2. 【物件 2，例如：星芒放大镜（对应网络搜索）】
...

### 美术风格与几何约束（必须严格遵守）
1. **统一画布与构图**：`viewBox="0 0 122 104"`，主体落在 `x: 22..108, y: 14..92`，常规物件可加轻盈倾角 `rotate(-14..14)`（魔杖、斜向发带、钥匙等对角长物可放宽至 `±28° ~ ±32°`）；伴随 1–2 枚小四芒星 `✦` 与 1–3 枚星尘微点（`r = 1.4..1.8`），避免把星点堆在最左上角贴近卡片标题。
2. **三档手绘线宽 + 暖粉点睛**：
   - 全图以开放式细线为主（`fill: none; stroke-linecap: round; stroke-linejoin: round`），**禁止**给大块主体加实心填充。
   - 仅使用以下 9 个零硬编码语义类：
     - `m-l`（主轮廓，1.7px，`--motif-line`）
     - `m-f`（内构细节/折痕/绒毛，1.35px，0.86 不透明）
     - `m-a`（主色强调线，1.65px，`--motif-accent`）
     - `m-bs`（樱粉暖色细线，1.55px，`--nk-pink`）
     - `m-e`（豆豆眼等极小实心）、`m-b`（腮红/小爱心等暖粉小实心）
     - `m-s`（次级四芒星）、`m-sb`（亮主色焦点四芒星）、`m-d`（星尘微点）
   - 每组图案必须同时包含轮廓线（`m-l`/`m-f`）与至少一处主色星/线（`m-a`/`m-sb`）或暖粉点睛（`m-bs`/`m-b`），避免画面单调发冷。
3. **零硬编码色值 & 双主题自动适配**：
   - 严禁出现 hex/rgb 色值与 `[data-theme="dark"]` 选择器分叉；利用 `--nk-refract-opacity`（晴窗 `.78`、星辉 `0`）自动实现晴窗约 `0.40` 手账青粉笔触、星辉 `0.31` 沉静星图金丝。
4. **工程输出格式**：
   - 按 `MotifSpec` 紧凑元组格式输出（`id`、`tx`、`paths`、`rects`、`ellipses`、`circles`、`outerPaths`、`outerCircles`），参考 `frontend/plugin-manager/src/components/plugin/pluginCardMotifs.ts`。
   - 若有官方内置实体，请单独写入 `BUILTIN_PLUGIN_MOTIFS` 建立显式语义绑定，不要依赖易随扩容漂移的取模巧合。
   - 对称花瓣/星芒/四叶草请用三角函数脚本精确算点。

### 交付前强制目检（禁止盲交）
1. 在真实 Chromium 中同时渲染 **晴窗（日间）** 与 **星辉（夜间）** 的实卡尺寸图与 2× 放大细节图；
2. 逐组核验：缩略 80px 下轮廓是否清晰可辨、线条是否疏密得当不挤糊、双主题是否存在刺眼发灰、内置实体语义是否一眼对应；
3. 对任何线条过密、重叠混乱或轮廓失真的图案当场精修重拍，直到全部达标。
```

---

## 六、细线稿实机验收高频 5 坑

1. **细线过细发虚**：`stroke-width < 1.2` 在 80px 缩略宽度下会被亚像素抗锯齿吃断，主轮廓稳在 `1.7`、辅线不低于 `1.35`。
2. **线条过密挤成一团**：在 `122×104` 里画太多平行排线或密密麻麻锯齿，缩小时立刻糊成灰斑——少即是多，每块结构只留 2–3 根特征线。
3. **忘加 `stroke-linecap: round; stroke-linejoin: round`**：尖角处会刺出锐利 miter 尖刺，失去手绘圆润感。
4. **纯单色发冷**：只用 `m-l` 没放 `m-bs` / `m-b` / `m-sb`，星辉下容易显得平淡；给表针、花蕊、封蜡、内垫、腮红点一笔 `--nk-pink` 立刻活起来。
5. **大块实心破坏空气感**：细线稿里只有星芒 `✦`、腮红、小爱心、眼珠和微点允许 `fill`，主体轮廓务必保持 `fill: none`。

---

## 七、N.E.K.O. 插件卡片现有 30 款细线稿索引

当前 [`pluginCardMotifs.ts`](../../../../frontend/plugin-manager/src/components/plugin/pluginCardMotifs.ts) 共内置 5 大系列 × 6 款 = 30 组极简手绘细线稿（`★` 为官方内置插件显式语义绑定，`◆` 为原方案 A v4 完整保留的 6 款经典图案）：

| 系列 | 槽位与标识 |
|---|---|
| **呆猫与猫娘日常** | `#00 daimao`（◆）、`#01 cat-bell`、`#02 fish-cookie`、`#03 yarn-ball`、`#04 sleepy-cat`、`#05 cat-teacup` |
| **少女饰物与核心语义** | `#06 cat-alarm`（★ `memo_reminder` 备忘提醒）、`#07 orbit-bridge`（★ `mcp_adapter` MCP 适配器）、`#08 ears-hoops`（◆）、`#09 heart-wings`、`#10 crystal-wand`、`#11 cloud-moon` |
| **晴窗天象与自然** | `#12 crescent-lantern`、`#13 sakura-blossom`、`#14 ribbon`（◆）、`#15 envelope-heart`、`#16 paper-plane`、`#17 four-leaf-clover` |
| **生活工具与日常小确幸** | `#18 strawberry-cake`、`#19 sunny-umbrella`（★ `lifekit` 生活助手）、`#20 music-note`、`#21 retro-gamepad`、`#22 cat-headphones`、`#23 pocket-camera` |
| **星辉探索与奇想** | `#24 star-loupe`（★ `web_search` 网络搜索）、`#25 magic-potion`、`#26 paw`（◆）、`#27 open-grimoire`、`#28 hairpin`（◆）、`#29 tail-star`（◆） |

只给记忆星图按名字取用、不占哈希槽位的（`STAR_MAP_MOTIFS`）：`work-badge`（工作）、`family-together`（家人）、`workout-sneaker`（运动）、`cooking-pot`（做饭）。
