# 📐 反平铺排版实战手册（叙事、主次、引导、折叠、密度）

本手册沉淀自四个独立窗口页面（小剧场 `/theater`、Owner 声纹 `/voice_identity`、声音克隆 `/voice_clone`、云存档管理 `/cloudsave_manager`）从旧版迁移到「晴窗与星辉」过程中的真实复盘。

---

## 一、为什么「换完皮肤还是很丑」？

项目老页面最普遍的结构债是**平铺**：把副标题、运行环境解释、重名警告、前置步骤、详细规则、操作按钮和核心数据列表，按 DOM 顺序一块接一块全摊开。

哪怕把所有颜色、圆角、投影都换成 `--nk-*` 变量，平铺的页面依然会让人觉得「密密麻麻、很累、没重点、像后台调试页」：

| 常见平铺反模式 | 用户第一眼感受 | 正确改法 |
|---|---|---|
| 页面顶部连铺「副标题 + 3 行环境说明 + 3 段重名警告」，占去 400px+ 高度 | 翻半屏文字才见到正事，视觉疲劳 | 顶部概览折叠为默认关闭的原生 `<details>`：1 行状态条 + 1 行提醒条，把主列表抬进首屏上半区 |
| 单流程页面直接铺满 `1080px` 宽容器 | 文字细长散漫，按钮飘在最右边，眼神要横跨整屏 | 单流程舞台收窄到 `640px–720px`（`min(680px, calc(100% - 32px))`），双栏右侧阅读正文 `<= 740px` |
| 状态不变叙事：已启用后仍把「首次资源准备」放最上面并亮起主按钮 | 搞不清此刻该点哪，主开关反被压在下面 | 把主控卡在 DOM 中放在资源卡之前（未启用时 `hidden`），再用 `:has()` 把准备按钮降成浅底次动作，视觉与 Tab 顺序一致 |
| 动作栏用固定 4 列 `grid` + 等重粉色删除按钮 | 隐藏 1～2 个按钮后出现刺眼空槽；删除钮比主按钮还显眼 | 动作栏改 `flex` 自然排布；只亮 1 颗 `--nk-lit` 主按钮，破坏性动作使用原版无描边浅红底 `.nk-btn--danger` 并 `margin-inline-start: auto` 退至行尾 |
| 表单 7 个字段逐行全宽堆叠 + 巨大空旷文件上传框 + 必须最大化才进双栏 | 上半区又长又平，填完还得滚动找按钮和列表 | `>= 960px` 默认双栏工作台；同一步选项两列并排（如来源 + 方式、语种 + 前缀）；上传区收紧到紧凑水平条 |
| 卡片里再套一层带圆角和阴影的小卡片（碎盒套娃） | 画面切得稀碎，线条过多 | 同属一个对象的相邻信息合进同一张 `.nk-card`，内部只用 `1px solid var(--nk-line)` 和 `var(--nk-surface-2)` 区分 |
| 首启「使用说明」弹窗把 3 步操作 + 3 大段技术说明全展开 | 刚点开就撞上大段字墙，展开后满屏开发者部署黑话 | 3 步做成清晰编号条目（`1 / 2 / 3`），底部 `<details>` 聚焦用户真想知道的「录音贴士 + 识别原理」；删去冗长开发者免责话术，但保留一句简明说明告知音频由运行 N.E.K.O. 的主机处理（远程访问时会发往该主机） |
| 对含英文词的标题套用中文宽字距（`.18em`–`.20em`） | `Owner 声纹` 被拉散成 `O w n e r 声纹` | 含拉丁字母的页头/标题收紧字距到 `calc(var(--nk-ls, 1) * .04em)`～`.06em` |
| 私自新造按钮样式、魔改悬停亮青细框/外环蓝晕/点击波纹，或把所有按钮滥用成 `secondary` / `tonal` | 悬停出现廉价双层焦点蓝框、外扩波纹与满屏线框，彻底违背「主色不做细线」「晴窗不发光」 | 禁止私造新按钮样式与山寨动效；严格只用 `neko-ui.css` 原版 5 档（`primary` / 仅列表行用的 `tonal` / 克制使用的 `secondary` / 轻量辅助 `ghost` / 无描边 `danger`），不加外环与波纹 |
| 用静态 `:has(已启用)` 屏蔽修复引导，或给 `.nk-nudge` 堆砌晴窗蓝光环、斜扫光与歪晃星 | 故障时缺引导，或待办按钮变成日夜不分的廉价页游斜光闪烁按钮 | 由真实状态机驱动唯一 `.nk-btn--primary.nk-nudge`（故障修复 > 资源加载 > 试录 > 开始录入）；晴窗走 90° 水平柔光慢漫过 + 轻转 90° 四芒星（零发光零外环），星辉走原位暖金柔光呼吸 + 星芒轻闪 |
| 向下展开的下拉菜单套用 `nk-rise`（自下而上浮起） | 下拉框莫名其妙从下面往上冒出来 | 向下展开的菜单与折叠内容一律用 `nk-dropdown-in`（负 Y 从触发器下沿垂落），仅向上弹出时用 `nk-rise` |
| 列表切换时 `list.textContent = ''` 全量重建节点；面板/弹窗只切 `[hidden]` 无动效 | 切剧本、开折叠、弹说明全是 0ms 瞬切，生硬割裂 | 列表切换原地复用节点并调 `NekoUI.flash` + 详情 `nk-content-swap`；`<dialog>` 用 `@starting-style` + `allow-discrete`（`flex-direction` 写基础类防关闭中途爆版），`<details>` 用 `::details-content`，子面板挂 `nk-dropdown-in` / `nk-panel-reveal` |
| 不挂 `.nk-btn` / `.nk-groupcard` / `.nk-kv`，每页各自手写按钮与四层套娃列表盒 | 按钮全缺晴窗/星辉标准点亮动效；展开箭头与两行文案高度错位，满屏框套框 | 页面必须加载 `neko-ui.js`，按钮统一挂 `.nk-btn` + 变体类、分段挂 `.nk-seg`、分组列表用 `.nk-groupcard` + 细线行 + `.nk-kv` 键值表、运行态圆点用 `.nk-status-dot`，并强制走真机交互实测循环（含关闭中途帧） |
| 给行内引用的按钮名（如「修复资源」）外层套带描边白底圆角框 | 中文全角引号自带留白再套硬边框，像个点不动的丑陋假按钮，把整句话行高节奏打碎 | 行内操作名（`.nk-action-ref`）坚持纯排版强调：主色字 + 500 字重 + 轻柔淡化引号，零边框、零方盒、零多余内边距 |

---

## 二、零 JS 改动实现渐进披露与状态叙事的常用技巧

重做旧页面时，很多业务 JS 牵涉 Electron IPC、i18n 文本写入、测试契约与定时刷新。优先用纯 HTML/CSS 完成信息架构重构，零业务回归风险：

### 1. 原生 `<details>` 折叠长说明（兼容 JS 动态写入 `textContent`）

```html
<details class="overview-card">
  <summary class="overview-summary">
    <span class="overview-dot" aria-hidden="true"></span>
    <span id="current-item" class="pill"></span>
    <span id="status-line" class="status-clamp"></span>
    <span class="caret" aria-hidden="true"></span>
  </summary>
  <div class="overview-detail">
    <p id="scope-note"></p>
    <p id="subtitle-note"></p>
  </div>
</details>
```

- 保持原有元素 `id` 和 `data-i18n` 不变，JS 照常更新文案。
- 收起态用 `-webkit-line-clamp: 1` 让摘要永远只占 1 行；点开后展示完整段落。
- 若展开态里需要重复读完摘要全文，在 `details[open]` 下解除摘要截断（`-webkit-line-clamp: unset`），避免信息丢失。
- **注意检查既有测试**：如果老测试会在折叠块内查元素滚动或可见性（如 `voice_identity_electron.cjs` 测 `#voice-identity-rule-note` 滚动），需同步在测试里先验证默认折叠，再点击展开测内部滚动。

### 2. DOM 顺序配 `[hidden]` + `:has()` 驱动双状态叙事主次（保证 Tab 焦点与视觉一致）

```html
<!-- 外层容器包住全部卡片，状态显隐由既有业务脚本（如 static/js/voice_identity.js）切换 hidden 属性 -->
<!-- DOM 顺序：status → profile(已录入时显示，未录入时 hidden) → resource → enrollment(未录入时显示) -->
<div class="voice-identity-content">
  <section class="status-card">...</section>
  <section class="profile-card" id="voice-identity-profile-controls" hidden>...</section>
  <section class="resource-card">...</section>
  <section class="enrollment-card">...</section>
</div>
```

```css
/* 已保存声纹且资源不再待加载时（data-next-action="none" 且未标为待办主动作），才把前置准备按钮降级为安静次按钮；已有声纹但资源未加载或待修复时仍保留主按钮点亮与 .nk-nudge 引导 */
.voice-identity-content:has(#voice-identity-profile-controls:not([hidden])) #voice-identity-resource-card[data-next-action="none"] #voice-identity-prepare:not(.is-guided-action) {
  background: var(--nk-primary-soft);
  color: var(--nk-primary-ink-base);
  box-shadow: none;
}
```

> **注意**：不要只靠 CSS `order` 把排在 DOM 后面的卡片挪到上面，否则键盘用户按 Tab 时焦点会先跳到下方卡片再折返上方；用 `[hidden]` 配合正确 DOM 顺序，未启用与已启用两种状态下 Tab 顺序和视觉顺序都完全一致。
> **折叠卡片焦点环提示**：如果 `<details>` 卡片带 `overflow: hidden` 做圆角裁剪，给内部 `summary:focus-visible` 设置 `outline-offset: -2px`（并补齐与卡片匹配的圆角），防止外侧焦点环被裁掉。

### 3. 破坏性按钮静默退边（直接用原版 `.nk-btn--danger`，不另造细红框按钮）

```css
.action-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.action-bar .nk-btn--danger {
  margin-inline-start: auto;
}
```

### 4. 容器动画不制造低层 Stacking Context（避免挡住下拉菜单）

- 给带自定义浮层/下拉菜单的卡片加进场动画时，**不要**用 `animation-fill-mode: both` 或 `forwards` 残留 `transform`（或同时给含下拉的上半区明确较高的 `z-index`）：使用 `animation: nk-rise var(--nk-t-base) var(--nk-ease) backwards;`，动画结束后 `transform` 释放，不会把浮层锁在下方兄弟卡片下面。

---

## 三、交付前必须写进自动化的「反平铺」断言

每次迁移独立页，都在 `tests/frontend/test_standalone_pages_stellar.py` 补齐几何合同测试，把肉眼发现的问题变成永久防线：

1. **首屏主角高度**：核心列表或主提交按钮的 `top` / `bottom` 落在标准桌面视口（如 `1280×760`）合理高度内；顶部默认折叠说明块高度受控且 `details.open === false`。
2. **舞台宽度与字距**：单流程页容器宽度 `<= 720px`；含英文标题计算 `letterSpacing` 不超过阈值（`<= 2.2px`）。
3. **状态叙事顺序**：已启用状态下主控卡 `top < 前置准备卡 top`。
4. **双栏与窄屏不塌**：桌面端双栏并排（`right.left > left.left`）；窄屏（如 `420px`）同行控件不误换行；展开的自定义下拉菜单用 `document.elementFromPoint` 验证不被下方卡片遮挡。
5. **破坏性按钮退边**：在有主按钮的动作栏里，删除按钮的 `left` 位于主按钮右侧且不与主按钮平分等宽网格。
6. **交互动效与状态引导严格遵循双主题原版语汇**：
   - 严禁私造新按钮样式或给晴窗非主按钮加亮青描边 / 外圈蓝晕 / 外扩点击波纹；`secondary` / `tonal` / `danger` / `ghost` 保持 `neko-ui.css` 原版五档定义；
   - 向下展开的自定义下拉菜单动画名为 `nk-dropdown-in`（而非向上浮起的 `nk-rise`）；
   - 状态驱动的 `.nk-btn--primary.nk-nudge` 在待加载、资源损坏待修复、全部就绪三态下精准挂到对应唯一主按钮（全部就绪时归零），且晴窗走 `nk-nudge-wash` + `nk-nudge-twinkle`（零外环零发光）、星辉走 `nk-nudge-glow` + `nk-nudge-blink`（原位暖金柔光呼吸 + 星芒轻闪）；
   - 列表项切换复用既有 DOM 按钮、触发 `is-just-lit` 与详情区 `is-switching` 过渡。
