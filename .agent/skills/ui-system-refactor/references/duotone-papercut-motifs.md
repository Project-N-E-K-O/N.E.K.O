# 晴窗与星辉 · 双色剪纸（瓷感纸雕）纹样生成方案与可复用提示词

本文沉淀了 N.E.K.O. 插件管理页卡片背景 **双色剪纸 / 瓷感纸雕（Duotone Porcelain Paper-Cut）** 的完整视觉规范、工程实现范式、扩容策略与**开箱即用的 AI 生成提示词模板**，可直接复用到知识库卡片、角色卡、小剧场剧本卡、成就徽章、空状态插画等任意「晴窗与星辉」界面中。

> 规范定位：本指南是总纲 [`docs/design/ui-overhaul/00-design-language.md`](../../../../docs/design/ui-overhaul/00-design-language.md) 的色块剪纸装饰纹样实践手册，严格遵守总纲「零硬编码色值」「零按主题选择器分叉」「禁用 hover 位移」「低噪不抢主信息」铁律。  
> 现役双态联动：当前插件管理页卡片默认采用 **「晴窗日间双色纸雕色块 ↔ 星辉夜间星图细线稿」** 双态方案（30 组纹样 1:1 对齐，利用 `--nk-refract-opacity` 纯 CSS 淡入淡出切换）：日间渲染本手册的 [`pluginCardPaperCutMotifs.ts`](../../../../frontend/plugin-manager/src/components/plugin/pluginCardPaperCutMotifs.ts)，夜间渲染姊妹手册 [极简手绘细线稿（星图线描）纹样方案](fine-line-motifs.md) 的 [`pluginCardMotifs.ts`](../../../../frontend/plugin-manager/src/components/plugin/pluginCardMotifs.ts)。若其他页面只需单一纸雕风格，也可直接沿用本文独立配方。

---

## 一、核心视觉语言与适用边界

### 1.1 双主题呈现效果（同一份 SVG + CSS 自动通配）
- **晴窗（日间）**：晴空蓝（`--nk-lit-a`）与樱花粉（`--nk-pink` / `--nk-lit-b`）叠压出的通透瓷感剪纸水印，轻盈贴在玻璃卡片角落，像阳光照在浅青粉和纸上。
- **星辉（夜间）**：同一组 `--nk-*` 语义变量自动切换为温润蜜金（`--nk-lit-a`）与星辉粉金（`--nk-pink` + `--nk-lit-b`）的暗纹箔印微光，**绝不掺入冷紫或发灰底色**。

### 1.2 什么时候用 / 什么时候不用
- **适合**：同质化网格卡片（插件卡、知识库卡、剧本卡、使魔/委托卡）、独立空状态插画、温和装饰角标。
- **不适合**：高密度纯数据表格行、单行紧凑列表、警告/错误提示条、已有全幅封面图的卡片。
- **呼吸区红线**：一律锚定在卡片**右上呼吸区**（或无按钮、无长文案的纯留白角），设置 `pointer-events: none; user-select: none; aria-hidden="true"`，必须避开两行摘要文字、右下主动作按钮与多选复选框。

---

## 二、零硬编码双主题 CSS 配方（可直接复用）

```css
.duotone-motif {
  /* 仅依赖 --nk-* 语义色，严禁硬编码 hex 与 [data-theme="dark"] 分叉 */
  --motif-primary: var(--nk-lit-a);
  --motif-secondary: color-mix(in srgb, var(--nk-pink) 65%, var(--nk-lit-b));
  --motif-blush: var(--nk-pink);

  /* 利用 --nk-refract-opacity（晴窗 .78，星辉/黑金 0）微调日夜存在感：
   * 静置：晴窗约 0.22（0.2195）、星辉 0.20；悬停：晴窗约 0.33（0.3312）、星辉 0.30 */
  --motif-rest-opacity: calc(0.20 + var(--nk-refract-opacity, 0) * 0.025);
  --motif-hover-opacity: calc(0.30 + var(--nk-refract-opacity, 0) * 0.04);

  position: absolute;
  top: -3px;
  right: -4px;
  width: clamp(74px, 34%, 94px);
  aspect-ratio: 140 / 120;
  pointer-events: none;
  user-select: none;
  opacity: var(--motif-rest-opacity);
  transform-origin: 86% 16%;
  transition:
    opacity var(--nk-t-base) var(--nk-ease),
    transform var(--nk-t-base) var(--nk-ease);
}

.duotone-motif__svg {
  display: block;
  width: 100%;
  height: 100%;
  overflow: visible;
}

/* 卡片悬停时仅微亮，严禁给卡片或纹样加 translateY 位移 */
.card:hover .duotone-motif {
  opacity: var(--motif-hover-opacity);
}

.pc-p  { fill: var(--motif-primary); }
.pc-pt { fill: none; stroke: var(--motif-primary); stroke-linecap: round; stroke-linejoin: round; }
.pc-s  { fill: var(--motif-secondary); }
.pc-st { fill: none; stroke: var(--motif-secondary); stroke-linecap: round; stroke-linejoin: round; }
.pc-b  { fill: var(--motif-blush); }
.pc-bt { fill: none; stroke: var(--motif-blush); stroke-linecap: round; stroke-linejoin: round; }
.pc-soft { opacity: 0.78; }

@media (prefers-reduced-motion: reduce) {
  .duotone-motif { transition: none; }
}
```

> **日夜双态混搭（晴窗色块 ↔ 星辉细线）零分叉写法**：若像插件管理页一样希望**白天显示纸雕色块、晚上切换为星图细线**，只需把 `--nk-refract-opacity`（晴窗 `.78`、星辉/黑金 `0`）归一为 `--motif-day-mix: clamp(0, calc(var(--nk-refract-opacity, 0) / 0.78), 1)`，令日间纸雕层 `opacity: var(--motif-day-mix)`、夜间细线层 `opacity: calc(1 - var(--motif-day-mix))`，容器静置透明度用 `calc(0.31 - var(--motif-day-mix) * 0.075)`（晴窗 `0.235` / 星辉 `0.31`），即可实现零 `[data-theme="dark"]` 选择器的日夜丝滑淡入淡出。完整实现见 [`PluginCardMotif.vue`](../../../../frontend/plugin-manager/src/components/plugin/PluginCardMotif.vue)。

### 语义色槽面积配比法则
每组图案必须同时包含主色与辅色/腮红色，避免退化成单色剪影：
- **主色 `P` / `PT`（约 55%–65%）**：主体轮廓剪影。
- **辅色 `S` / `SS` / `ST`（约 25%–32%）**：偏位叠层影（纸雕双层感）、丝带/翅膀/杯盖/托盘/环饰、外围主四芒星。
- **腮红点睛 `B`（约 5%–12%）**：腮红、结芯、宝石、封蜡爱心、草莓、按钮点缀、闪光星点。

---

## 三、双色纸雕几何工艺规范（140×120 坐标系）

1. **三层叠压结构**：
   - **底层（`SS` / `S`）**：向右下微偏 `+4..+5px` 的第二层剪纸底影，或主体后方的辅件（双马尾、翅膀、托盘、书封、探出的信纸）。
   - **中层（`P`，带 `<mask>` 真镂空）**：圆润饱满的主体轮廓，所有内部细节（五官、菱格纹、铃铛缝、折痕、十字键、波浪液面、星窗）一律通过 SVG `<mask>` **真正挖空**透出下层玻璃底色。
   - **严禁伪镂空**：绝不能用 `fill="white"` 盖在主体上冒充镂空——在晴窗白底上勉强糊弄，切换到星辉深底立刻变成刺眼白斑！
   - **顶层（`B` + 外围点缀）**：少量圆润腮红/宝石/心形点睛，以及画布外缘 `1–3` 枚轻量四芒星 `✦` 或圆点。
2. **圆润瓷感与缩略可读性底线**（针对实际渲染宽度 `74–94px`）：
   - 主体安全区：`x ∈ [24, 122]`、`y ∈ [14, 104]`，常规物件倾斜角落在 `rotate(-15° ~ +15°)` 之间制造轻盈漂浮感；对角线构图长物（如魔杖 `crystal-wand`、斜向发带、钥匙等）可按视觉平衡放宽至 `±28° ~ ±32°`。
   - 镂空线条宽度 `>= 2.8`（细线会被抗锯齿吃掉）；实心描边宽度 `>= 3.4`；圆点半径 `>= 2.8`。
   - 轮廓多用平滑三次/二次贝塞尔曲线（`C` / `Q`）和圆角矩形（`rx`），拒绝尖锐锯齿与超细文字/复杂网格。
3. **SVG `<mask>` 工程注意事项**：
   - 多张卡片同屏时，每个组件实例必须生成**全局唯一** `maskId`（如递增计数器 `nk-cm-${++uid}`），防止 `url(#id)` 互相串扰。
   - `<mask maskUnits="userSpaceOnUse" x="0" y="0" width="140" height="120">` 作用在引用它的元素**局部坐标系**（即 `<g :transform="spec.tx">` 旋转之前），因此蒙版坐标与主体坐标可直接 1:1 对齐；同时注意被遮罩路径不要超出 `[0, 140] × [0, 120]` 防止裁边。
   - 多个图层共用同一 `<mask>` 时，只在需要挖空的 `<path>` 上挂 `mask="url(#...)"`（tuple 第 3 项 `masked = 1`），且模板中用 `:mask="p[2] && hasMask ? \`url(#${maskId})\` : undefined"` 做防御。
4. **纸雕数据结构与 `<mask>` 渲染参考**：
   - 现役实现位于 [`pluginCardPaperCutMotifs.ts`](../../../../frontend/plugin-manager/src/components/plugin/pluginCardPaperCutMotifs.ts) 与 [`PluginCardMotif.vue`](../../../../frontend/plugin-manager/src/components/plugin/PluginCardMotif.vue) 的日间层（`PLUGIN_CARD_PAPERCUT_MOTIFS: Readonly<Record<MotifId, PaperCutMotifSpec>>`，在编译期保证与夜间细线稿 `MotifId` 1:1 对齐）。
   - 核心类型、模块级 `motifMaskSeq`、组件实例 `maskId` / `hasMask` 与全字段 Vue SFC 渲染模板如下（`motifMaskSeq` 放普通 `<script lang="ts">` 模块作用域，`maskId` 在 `<script setup>` 内为每个实例单独生成，避免多卡同屏串扰）：

```ts
export type PaperCutPathTuple = readonly [d: string, cls: string, masked?: 1, strokeWidth?: number]
export type PaperCutRingTuple = readonly [cx: number, cy: number, r: number, cls: string, strokeWidth: number]
export type PaperCutDotTuple = readonly [cx: number, cy: number, r: number, cls: string]
export type PaperCutRectTuple = readonly [x: number, y: number, w: number, h: number, rx: number, cls: string, tx?: string, masked?: 1]
export type PaperCutEllipseTuple = readonly [cx: number, cy: number, rx: number, ry: number, tx: string, cls: string]
export type PaperCutMaskStrokeTuple = readonly [d: string, strokeWidth: number]
export type PaperCutMaskCircleTuple = readonly [cx: number, cy: number, r: number, fill?: 'black' | 'white']

export interface PaperCutMotifSpec {
  id: string
  tx: string
  maskFill?: readonly string[]
  maskStrokes?: readonly PaperCutMaskStrokeTuple[]
  maskCircles?: readonly PaperCutMaskCircleTuple[]
  rings?: readonly PaperCutRingTuple[]
  paths: readonly PaperCutPathTuple[]
  rects?: readonly PaperCutRectTuple[]
  ellipses?: readonly PaperCutEllipseTuple[]
  dots?: readonly PaperCutDotTuple[]
  outerPaths?: readonly (readonly [d: string, cls: string])[]
  outerDots?: readonly PaperCutDotTuple[]
}
```

```vue
<script lang="ts">
// 模块作用域只放递增序号（每个组件实例共用同一计数器）
let motifMaskSeq = 0
</script>

<script setup lang="ts">
import { computed } from 'vue'

// 在 <script setup> 内为每个组件实例生成全局唯一 maskId
const maskId = `nk-cm-${++motifMaskSeq}`
const hasMask = computed(() =>
  Boolean(spec.value.maskFill?.length || spec.value.maskStrokes?.length || spec.value.maskCircles?.length),
)
</script>

<template>
  <span class="duotone-motif" aria-hidden="true">
    <svg class="duotone-motif__svg" viewBox="0 0 140 120" focusable="false" aria-hidden="true">
      <defs v-if="hasMask">
        <mask :id="maskId" maskUnits="userSpaceOnUse" x="0" y="0" width="140" height="120">
          <rect x="0" y="0" width="140" height="120" fill="white" />
          <path v-for="(d, i) in spec.maskFill" :key="`mf${i}`" :d="d" fill="black" />
          <path v-for="(s, i) in spec.maskStrokes" :key="`ms${i}`" :d="s[0]" fill="none" stroke="black" :stroke-width="s[1]" stroke-linecap="round" stroke-linejoin="round" />
          <circle v-for="(c, i) in spec.maskCircles" :key="`mc${i}`" :cx="c[0]" :cy="c[1]" :r="c[2]" :fill="c[3] ?? 'black'" />
        </mask>
      </defs>
      <g :transform="spec.tx">
        <circle v-for="(ring, i) in spec.rings" :key="`dr${i}`" :class="ring[3]" :cx="ring[0]" :cy="ring[1]" :r="ring[2]" :stroke-width="ring[4]" />
        <path v-for="(p, i) in spec.paths" :key="`dp${i}`" :class="p[1]" :d="p[0]" :mask="p[2] && hasMask ? `url(#${maskId})` : undefined" :stroke-width="p[3]" />
        <rect v-for="(r, i) in spec.rects" :key="`drc${i}`" :class="r[5]" :x="r[0]" :y="r[1]" :width="r[2]" :height="r[3]" :rx="r[4]" :transform="r[6]" :mask="r[7] && hasMask ? `url(#${maskId})` : undefined" />
        <ellipse v-for="(e, i) in spec.ellipses" :key="`de${i}`" :class="e[5]" :cx="e[0]" :cy="e[1]" :rx="e[2]" :ry="e[3]" :transform="e[4]" />
        <circle v-for="(dot, i) in spec.dots" :key="`dd${i}`" :class="dot[3]" :cx="dot[0]" :cy="dot[1]" :r="dot[2]" />
      </g>
      <path v-for="(p, i) in spec.outerPaths" :key="`dop${i}`" :class="p[1]" :d="p[0]" />
      <circle v-for="(dot, i) in spec.outerDots" :key="`dod${i}`" :class="dot[3]" :cx="dot[0]" :cy="dot[1]" :r="dot[2]" />
    </svg>
  </span>
</template>
```

---

## 四、确定性分配与无破坏扩容协议

槽位解析参考实现：[`frontend/plugin-manager/src/components/plugin/pluginCardMotifs.ts`](../../../../frontend/plugin-manager/src/components/plugin/pluginCardMotifs.ts) 的 `resolvePluginCardMotif` / `BUILTIN_PLUGIN_MOTIFS` / `hashPluginId`。

1. **三层解析优先级（获取实际图案请始终调用 `resolvePluginCardMotif`）**：
   - **① 显式 `motifId` 属性**：组件支持可选 `motifId`；传入有效标识时直接命中，否则向下一级优雅回退。
   - **② 官方内置实体语义映射（`BUILTIN_PLUGIN_MOTIFS`，优先于哈希）**：对官方内置插件固定语义绑定，确保不随扩容漂移——例如 `web_search` 的哈希槽位虽为 `#28`，但因内置映射优先，实际解析为 `#24 star-loupe`；同理 `lifekit` → `#19 sunny-umbrella`、`memo_reminder` → `#06 cat-alarm`、`mcp_adapter` → `#07 orbit-bridge`。因此排查或预计算真实展示图案时，**必须调用 `resolvePluginCardMotif(pluginId, motifId)`**，不要只凭 `hashPluginId(id) % N` 推断。
   - **③ 第三方/动态实体稳定伪随机**：未命中前两层时，用 `hashPluginId(id) % MOTIFS.length` 映射——满屏错落丰富，但同一条目在刷新、筛选、启停后永远固定同一图案，形成视觉记忆。**编码注意**：`hashPluginId` 按 JS 的 UTF-16 码元（`charCodeAt`）逐位计算 CRC-32 多项式（`0xedb88320`），对纯 ASCII ID 与标准 IEEE CRC-32 等价，但对非 ASCII 字符（如中文 ID）与按 UTF-8 字节计算的标准 CRC-32 结果不同；脚本预计算第三方槽位时**必须直接调用参考实现 `hashPluginId`**，不要用外部 UTF-8 `zlib.crc32` 替代。
2. **加新款不动哈希池**：第三方插件分到哪款只看 `PLUGIN_CARD_MOTIFS` 的款数和顺序。往里加一款、减一款、换个顺序，几乎每个插件的贴纸都会换掉（从 30 加到 34 时，2.4 万个名字里换掉 2.26 万个），所以这 30 款定住不动，`PluginCardMotif.test.ts` 守着。新款放进 `STAR_MAP_MOTIFS`，只按名字取用（`resolvePluginCardMotif(id, motifId)`、`NekoStickers.create('work-badge')`），不参加取模。
3. **给记忆星图加款**：
   - 两份登记表都画，再把名字按同样的顺序加进 `config/memory_settings.py` 的 `STAR_MAP_MOTIF_IDS`；然后在仓库根目录依次跑 `sticker-build.cjs`、`sticker-center.cjs`、再跑一次 `sticker-build.cjs`（都在 `docs/design/ui-overhaul/tools/`）。
   - 给星团挑画的模型只看得到英文名，名字要直接说出话题。带 `cat` 的名字容易被拿去配「猫猫趣事」，家人那款因此叫 `family-together`。
   - 星图把贴纸先画成一张 140×120 的图片，格子外面的会被裁掉。
   - 星团名字写在画的上沿或下沿（离画的中心 0.42 个画高）。画面正上方的爱心、热气、挂绳收在这以内，不然名字会压在上面。
   - 平时只有一成多的浓淡（晴窗 `.13`、星辉 `.2`），粉色最先看不见：认得出是什么，要靠主色的轮廓。
4. **体积预算控制**：纹样数据表应放在按路由懒加载的子模块中（如插件页的 `pluginCardMotifs.ts`，30 款纯矢量元组压缩后仅约 `~8 KB` gzip），不进入应用冷启动入口 chunk。

---

## 五、可复用 AI 生成提示词模板（直接复制使用）

后续在任何新页面或新组件需要批量生成同款「晴窗与星辉」双色剪纸纹样时，可直接复制下面这段提示词并替换 `【】` 中的参数：

```markdown
请为 Project N.E.K.O.（「晴窗与星辉」设计语言）生成【数量，例如 6 或 12】组「柔和双色剪纸 / 瓷感纸雕」风格纯 SVG 背景纹样，用于【使用场景，例如：知识库卡片右上角 / 剧本卡片水印 / 空状态装饰】。

### 主题物件清单
请逐一设计以下物件，确保彼此轮廓差异明显、在 80px 缩略宽度下仍一眼可辨：
1. 【物件 1，例如：呆猫歪头剪影】
2. 【物件 2，例如：翻开星辉手账本】
...

### 美术风格与几何约束（必须严格遵守）
1. **统一画布**：`viewBox="0 0 140 120"`，主体落在 `x: 24..122, y: 14..104`，常规物件配合轻盈微倾 `rotate(-14..14)`（魔杖、钥匙等斜向长物可放宽至 `±28° ~ ±32°`），外围配 1–3 枚小四芒星 `✦` 或圆点（半径 `>= 2.8`）。
2. **双层瓷感剪纸工艺**：
   - 采用「底层柔偏位叠影（`SS`/`S`）→ 主体圆润剪影（`P`，挂 `<mask>` 真镂空）→ 顶层腮红/星晶点缀（`B`）」三层结构。
   - 所有内部细节必须使用 SVG `<mask>`（`fill="black"` / `stroke="black"`）真正挖空透底，**严禁**用白色填充伪造镂空。
   - 轮廓圆润饱满（多用 `C`/`Q`/`rx`），避免细碎锯齿；镂空线宽 `>= 2.8`，描边线宽 `>= 3.4`。
3. **零硬编码色值 & 双主题自动适配**：
   - 严禁出现任何 hex/rgb 硬编码颜色和 `[data-theme="dark"]` 选择器分叉。
   - 仅使用 6 个语义色类：`pc-p`（主色 `--nk-lit-a`）、`pc-pt`（主色描边）、`pc-s`（辅色 `color-mix(in srgb, var(--nk-pink) 65%, var(--nk-lit-b))`）、`pc-st`（辅色描边）、`pc-b`（腮红点缀 `--nk-pink`）、`pc-bt`（腮红描边），叠加 `pc-soft`（`opacity: 0.78`）制造纸层层次。
   - 每组图案色域配比控制在：主色 55–65%、辅色 25–32%、腮红点缀 5–12%。
4. **工程输出格式**：
   - 按 `PaperCutMotifSpec` 紧凑元组数据结构输出（`id`、`tx`、`maskFill`/`maskStrokes`/`maskCircles`、`rings`/`paths`/`rects`/`ellipses`/`dots`、`outerPaths`/`outerDots`），参考现役日间层实现 `frontend/plugin-manager/src/components/plugin/pluginCardPaperCutMotifs.ts` 与 `PluginCardMotif.vue`（类型与 `<mask>` 渲染模板亦见本手册第 3.4 节）。
   - 若有官方内置实体，请单独写入语义映射表（优先级高于 `hashPluginId % N`），并通过统一解析函数（如 `resolvePluginCardMotif`）获取图案。
   - 对称花瓣/星芒/齿轮等形状请用数学三角函数计算精确路径，不要手估失真。

### 交付前强制目检（禁止盲交）
1. 在真实 Chromium 中同时渲染 **晴窗（日间）** 与 **星辉（夜间）** 两个主题的完整卡片网格截图与 2× 放大特写截图；
2. 逐组检查：轮廓是否一眼认得出、夜间是否温润金粉不发灰、镂空是否干净透底不糊团、是否避开标题/简介/按钮且无边界裁切；
3. 对任何比例别扭、细节过细或双色失衡的图案当场重绘并复拍，直到全部过关。
```

---

## 六、实机验收自检清单（最容易翻车的 5 个坑）

1. **伪镂空白斑**：忘了用 `<mask>` 而直接画了浅色/白色实心图形 → 晴窗看不出来，星辉直接露馅。
2. **镂空过细糊成一团**：在 `140×120` 坐标系里画了 `stroke-width: 1.5` 的细纹 → 缩到 `84px` 实卡宽度时不足 1 物理像素，直接消失。
3. **单色失衡**：整张图 95% 都是 `pc-p` 主色、只在角落放一颗小粉点 → 失去“双色纸雕”层次感，应补底层 `SS` 偏位叠影或明显辅色结构件。
4. **maskId 碰撞**：多张卡片复用硬编码 `id="motif-mask"` → 第二张卡片引用第一张卡片的蒙版导致图形被诡异挖残。
5. **mask 坐标超框裁切**：被遮罩的 `<path>` 坐标超出了 `<mask width="140" height="120">`（如负坐标或 `> 140`），导致边缘被一刀切平。

---

## 七、N.E.K.O. 插件卡片现有 30 款纹样槽位索引

当前 [`pluginCardMotifs.ts`](../../../../frontend/plugin-manager/src/components/plugin/pluginCardMotifs.ts)（星辉夜间细线层）与 [`pluginCardPaperCutMotifs.ts`](../../../../frontend/plugin-manager/src/components/plugin/pluginCardPaperCutMotifs.ts)（晴窗日间纸雕层）通过 `Record<MotifId, PaperCutMotifSpec>` 严格 1:1 对齐以下 5 大系列 × 6 款 = 30 组主题槽位（标注 `★` 为官方内置插件显式语义映射，`◆` 为完整保留的 6 款经典图案）：

| 系列 | 槽位与标识（每系 6 款） |
|---|---|
| **呆猫与猫娘日常** | `#00 daimao`（◆）、`#01 cat-bell`、`#02 fish-cookie`、`#03 yarn-ball`、`#04 sleepy-cat`、`#05 cat-teacup` |
| **少女饰物与核心语义** | `#06 cat-alarm`（★ `memo_reminder` 备忘提醒）、`#07 orbit-bridge`（★ `mcp_adapter` MCP 适配器）、`#08 ears-hoops`（◆）、`#09 heart-wings`、`#10 crystal-wand`、`#11 cloud-moon` |
| **晴窗天象与自然** | `#12 crescent-lantern`、`#13 sakura-blossom`、`#14 ribbon`（◆）、`#15 envelope-heart`、`#16 paper-plane`、`#17 four-leaf-clover` |
| **生活工具与日常小确幸** | `#18 strawberry-cake`、`#19 sunny-umbrella`（★ `lifekit` 生活助手）、`#20 music-note`、`#21 retro-gamepad`、`#22 cat-headphones`、`#23 pocket-camera` |
| **星辉探索与奇想** | `#24 star-loupe`（★ `web_search` 网络搜索）、`#25 magic-potion`、`#26 paw`（◆）、`#27 open-grimoire`、`#28 hairpin`（◆）、`#29 tail-star`（◆） |

只给记忆星图按名字取用、不占哈希槽位的（`STAR_MAP_MOTIFS`）：`work-badge`（工作）、`family-together`（家人）、`workout-sneaker`（运动）、`cooking-pot`（做饭）。
