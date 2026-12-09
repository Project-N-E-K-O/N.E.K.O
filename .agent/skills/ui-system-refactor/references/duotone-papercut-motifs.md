# 晴窗与星辉 · 双色剪纸（瓷感纸雕）纹样生成方案与可复用提示词

本文沉淀了 N.E.K.O. 插件管理页卡片背景 **双色剪纸 / 瓷感纸雕（Duotone Porcelain Paper-Cut）** 的完整视觉规范、工程实现范式、扩容策略与**开箱即用的 AI 生成提示词模板**，可直接复用到知识库卡片、角色卡、小剧场剧本卡、成就徽章、空状态插画等任意「晴窗与星辉」界面中。

> 规范定位：本指南是总纲 [`docs/design/ui-overhaul/00-design-language.md`](../../../../docs/design/ui-overhaul/00-design-language.md) 的色块剪纸装饰纹样实践手册，严格遵守总纲「零硬编码色值」「零按主题选择器分叉」「禁用 hover 位移」「低噪不抢主信息」铁律。  
> 风格对照：当前插件管理页卡片默认已切换为更轻盈透气的 [极简手绘细线稿（星图线描）纹样方案](fine-line-motifs.md)；若后续其他页面（如徽章、贴纸感空状态、大面积宽卡）需要更饱满的色块纸雕风，可直接按本文方案与提示词生成。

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

/* 卡片悬停时仅微亮，严禁给卡片或纹样加 translateY 位移 */
.card:hover .duotone-motif {
  opacity: var(--motif-hover-opacity);
}

.m-p  { fill: var(--motif-primary); }
.m-pt { fill: none; stroke: var(--motif-primary); }
.m-s  { fill: var(--motif-secondary); }
.m-st { fill: none; stroke: var(--motif-secondary); }
.m-b  { fill: var(--motif-blush); }
.m-soft { opacity: 0.78; }

@media (prefers-reduced-motion: reduce) {
  .duotone-motif { transition: none; }
}
```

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
   - 主体安全区：`x ∈ [24, 122]`、`y ∈ [14, 104]`，倾斜角通常在 `rotate(-15° ~ +15°)` 之间制造轻盈漂浮感。
   - 镂空线条宽度 `>= 2.8`（细线会被抗锯齿吃掉）；实心描边宽度 `>= 3.4`；圆点半径 `>= 2.8`。
   - 轮廓多用平滑三次/二次贝塞尔曲线（`C` / `Q`）和圆角矩形（`rx`），拒绝尖锐锯齿与超细文字/复杂网格。
3. **SVG `<mask>` 工程注意事项**：
   - 多张卡片同屏时，每个组件实例必须生成**全局唯一** `maskId`（如递增计数器 `nk-cm-${++uid}`），防止 `url(#id)` 互相串扰。
   - `<mask maskUnits="userSpaceOnUse" x="0" y="0" width="140" height="120">` 作用在引用它的元素**局部坐标系**（即 `<g :transform="spec.tx">` 旋转之前），因此蒙版坐标与主体坐标可直接 1:1 对齐；同时注意被遮罩路径不要超出 `[0, 140] × [0, 120]` 防止裁边。
   - 多个图层共用同一 `<mask>` 时，只在需要挖空的 `<path>` 上挂 `mask="url(#...)"`（tuple 第 3 项 `masked = 1`）。

---

## 四、确定性分配与无破坏扩容协议

参考实现：[`frontend/plugin-manager/src/components/plugin/pluginCardMotifs.ts`](../../../../frontend/plugin-manager/src/components/plugin/pluginCardMotifs.ts) 与 [`PluginCardMotif.vue`](../../../../frontend/plugin-manager/src/components/plugin/PluginCardMotif.vue)。

1. **稳定伪随机**：对实体 ID（如 `plugin.id`）用参考实现 `hashPluginId` 计算确定性哈希，再按 `hash % MOTIFS.length` 映射——满屏错落丰富，但同一条目在刷新、筛选、启停后永远固定同一图案，形成视觉记忆。**编码注意**：`hashPluginId` 按 JS 的 UTF-16 码元（`charCodeAt`）逐位计算 CRC-32 多项式（`0xedb88320`），对纯 ASCII ID 与标准 IEEE CRC-32 等价，但对非 ASCII 字符（如中文 ID）与按 UTF-8 字节计算的标准 CRC-32 结果不同；因此扩容或脚本算槽位时**必须直接调用参考实现 `hashPluginId`**，不要用外部 UTF-8 `zlib.crc32` 替代。
2. **无破坏扩容技巧**：从 `M` 款扩到 `N` 款时，先用参考实现 `hashPluginId(id) % N` 计算需要保图的关键案例 ID 在新总数下的槽位；只要这些槽位互不冲突，直接把原有图案放进对应的槽位索引即可——**零硬编码特判、新老全部等概率 `1/N`、所有关键案例 100% 保持原图**（如本仓 6 → 30 扩容中，6 个基准案例的 `mod 30` 恰好落在 `0, 7, 11, 15, 26, 28` 互不冲突）。
3. **显式指定扩展口**：组件同时支持可选 `motifId` 属性；若上游配置或业务按类别指定了有效 ID 则直接命中，否则优雅回退到 CRC-32 哈希。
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
1. **统一画布**：`viewBox="0 0 140 120"`，主体落在 `x: 24..122, y: 14..104`，可配合轻盈微倾 `rotate(-14..14)`，外围配 1–3 枚小四芒星 `✦` 或圆点（半径 `>= 2.8`）。
2. **双层瓷感剪纸工艺**：
   - 采用「底层柔偏位叠影（`SS`/`S`）→ 主体圆润剪影（`P`，挂 `<mask>` 真镂空）→ 顶层腮红/星晶点缀（`B`）」三层结构。
   - 所有内部细节必须使用 SVG `<mask>`（`fill="black"` / `stroke="black"`）真正挖空透底，**严禁**用白色填充伪造镂空。
   - 轮廓圆润饱满（多用 `C`/`Q`/`rx`），避免细碎锯齿；镂空线宽 `>= 2.8`，描边线宽 `>= 3.4`。
3. **零硬编码色值 & 双主题自动适配**：
   - 严禁出现任何 hex/rgb 硬编码颜色和 `[data-theme="dark"]` 选择器分叉。
   - 仅使用 5 个语义色类：`m-p`（主色 `--nk-lit-a`）、`m-pt`（主色描边）、`m-s`（辅色 `color-mix(in srgb, var(--nk-pink) 65%, var(--nk-lit-b))`）、`m-st`（辅色描边）、`m-b`（腮红点缀 `--nk-pink`），叠加 `m-soft`（`opacity: 0.78`）制造纸层层次。
   - 每组图案色域配比控制在：主色 55–65%、辅色 25–32%、腮红点缀 5–12%。
4. **工程输出格式**：
   - 按 `MotifSpec` 紧凑元组数据结构输出（`id`、`tx`、`maskFill`/`maskStrokes`/`maskCircles`、`rings`/`paths`/`rects`/`ellipses`/`dots`、`outerPaths`/`outerDots`），参考 `frontend/plugin-manager/src/components/plugin/pluginCardMotifs.ts`。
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
3. **单色失衡**：整张图 95% 都是 `m-p` 主色、只在角落放一颗小粉点 → 失去“双色纸雕”层次感，应补底层 `SS` 偏位叠影或明显辅色结构件。
4. **maskId 碰撞**：多张卡片复用硬编码 `id="motif-mask"` → 第二张卡片引用第一张卡片的蒙版导致图形被诡异挖残。
5. **mask 坐标超框裁切**：被遮罩的 `<path>` 坐标超出了 `<mask width="140" height="120">`（如负坐标或 `> 140`），导致边缘被一刀切平。

---

## 七、N.E.K.O. 插件卡片现有 30 款纹样索引

当前 [`pluginCardMotifs.ts`](../../../../frontend/plugin-manager/src/components/plugin/pluginCardMotifs.ts) 共内置 5 大系列 × 6 款 = 30 组纹样（标注 `★` 为 6 个基准案例插件的 CRC-32 `mod 30` 锚定槽位）：

| 系列 | 槽位与标识 |
|---|---|
| **猫娘与呆猫日常** | `#00 daimao`（★ `neko_live`）、`#01 cat-bell`、`#02 fish-cookie`、`#03 yarn-ball`、`#04 sleepy-cat`、`#05 cat-teacup` |
| **萌饰与少女小物** | `#06 ribbon-bow`、`#07 cat-ears-rings`（★ `mcp_adapter`）、`#08 heart-wings`、`#09 crystal-wand`、`#10 cat-headphones` |
| **晴窗天象与自然** | `#11 cloud-starlight`（★ `weather_brief`）、`#12 crescent-lantern`、`#13 sakura-blossom`、`#14 sunny-umbrella`、`#15 diamond-star`（★ `wechat_helper`）、`#16 paper-plane`、`#17 four-leaf-clover` |
| **甜点与桌面小确幸** | `#18 strawberry-cake`、`#19 milk-boba`、`#20 music-note`、`#21 retro-gamepad`、`#22 envelope-heart`、`#23 pocket-camera` |
| **星辉秘境与奇想** | `#24 hourglass-stars`、`#25 magic-potion`、`#26 cat-paw`（★ `catgirl_games`）、`#27 open-grimoire`、`#28 star-hairpin`（★ `rvc_voice` / `web_search`）、`#29 dream-key` |
