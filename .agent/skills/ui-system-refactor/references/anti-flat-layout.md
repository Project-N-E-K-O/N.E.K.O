# 📐 反平铺排版实战手册（叙事、主次、引导、折叠、密度）

本手册沉淀自四个独立窗口页面（小剧场 `/theater`、Owner 声纹 `/voice_identity`、声音克隆 `/voice_clone`、云存档管理 `/cloudsave_manager`）从旧版迁移到「晴窗与星辉」过程中的真实复盘。

要重做的是一整页或整个应用，不只是把一页迁移过来时，先读 [整页重做的经验](redesign-lessons.md)（以喵能力控制台为例）：先盘点、按受众分层、一页一个主角，再回来看这里的写法。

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
| 一页拆成一摞圆角卡片，一节一张，卡里再套带底色的小块 | 整页像一摞盒子，没有主次，看不出先后 | 一页一张纸：整栏一个面，节与节用留白加一条细线分开，节里不套盒子；同类、要并排比较的对象才用卡片网格（见 `redesign-lessons.md` 第三节） |
| 首页没有主角：状态、主体、动态各占一块，主体缩在角落 | 打开不知道先看哪，最该看的东西最小 | 首页讲一件事：一句话的现状、一整块主体、一行「刚刚」；要处理的事长在主体里，点亮的主按钮随状态交接（见 `redesign-lessons.md` 第三节） |
| 导航里日常要用的和开发者才用的混在一列（十几项） | 普通人被看不懂的词挡住，常用的找不到 | 按受众分层：日常入口收到四个左右，开发者才用的收进导航末尾一个压低的入口；普通人看得到的地方，只留一个通往进阶设置的出口（见 `redesign-lessons.md` 第二节） |
| 首启「使用说明」弹窗把 3 步操作 + 3 大段技术说明全展开 | 刚点开就撞上大段字墙，展开后满屏开发者部署黑话 | 3 步做成清晰编号条目（`1 / 2 / 3`），底部 `<details>` 聚焦用户真想知道的「录音贴士 + 识别原理」；删去冗长开发者免责话术，但保留一句简明说明告知音频由运行 N.E.K.O. 的主机处理（远程访问时会发往该主机） |
| 对含英文词的标题套用中文宽字距（`.18em`–`.20em`） | `Owner 声纹` 被拉散成 `O w n e r 声纹` | 含拉丁字母的页头/标题收紧字距到 `calc(var(--nk-ls, 1) * .04em)`～`.06em` |
| 私自新造按钮样式、魔改悬停亮青细框/外环蓝晕/点击波纹，或把所有按钮滥用成 `secondary` / `tonal` | 悬停出现廉价双层焦点蓝框、外扩波纹与满屏线框，彻底违背「主色不做细线」「晴窗不发光」 | 禁止私造新按钮样式与山寨动效；严格只用 `neko-ui.css` 原版 5 档（`primary` / 仅列表行用的 `tonal` / 克制使用的 `secondary` / 轻量辅助 `ghost` / 无描边 `danger`），不加外环与波纹 |
| 用静态 `:has(已启用)` 屏蔽修复引导，或给 `.nk-nudge` 堆砌晴窗蓝光环、斜扫光与歪晃星 | 故障时缺引导，或待办按钮变成日夜不分的廉价页游斜光闪烁按钮 | 由真实状态机驱动唯一 `.nk-btn--primary.nk-nudge`（故障修复 > 资源加载 > 试录 > 开始录入）；晴窗走 90° 水平柔光慢漫过 + 轻转 90° 四芒星（零发光零外环），星辉走原位暖金柔光呼吸 + 星芒轻闪 |
| 向下展开的下拉菜单套用 `nk-rise`（自下而上浮起） | 下拉框莫名其妙从下面往上冒出来 | 向下展开的菜单与折叠内容一律用 `nk-dropdown-in`（负 Y 从触发器下沿垂落），仅向上弹出时用 `nk-rise` |
| 列表切换时 `list.textContent = ''` 全量重建节点；面板/弹窗只切 `[hidden]` 无动效 | 切剧本、开折叠、弹说明全是 0ms 瞬切，生硬割裂 | 列表切换原地复用节点并调 `NekoUI.flash` + 详情 `nk-content-swap`；`<dialog>` 用 `@starting-style` + `allow-discrete`（`flex-direction` 写基础类防关闭中途爆版），`<details>` 用 `::details-content`，子面板挂 `nk-dropdown-in` / `nk-panel-reveal`。页签或子面板之间的切换（一块换成另一块）不照这一格：这几种进场都从全透明开始，用在切换上会留空白帧，要新旧重叠，旧的原地淡出、只有新的带小位移横着进，见 `pr-pitfalls.md`「切页签时整块内容消失，再重新进场」；外壳的一级导航之间整页换整页也不照这一格，反过来不重叠、不位移、只动不透明度，见同一文件「换一级导航时，新旧两整页叠在一起，新页还往上浮」；单纯展开一个子面板仍照这一格 |
| 一页长到望不到头（1440×900 下超过大约一屏半，或分成四节以上），没有页内导航 | 不知道这页有几块、自己在哪一块，找一项只能来回滚 | 加吸顶的页内导航：跟着滚动高亮当前节，点了平滑滚过去并让出吸顶区的高度；窄屏收成正文顶上一行；纯文字加主色细指示线，比外壳的一级导航轻，不用胶囊。设置类页面默认要有；同一批里所有长页一起查（写法见第二节第 5 条） |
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

### 5. 长页面的页内导航（吸顶 + 跟着滚动高亮，窄屏收成一行）

什么时候要有、要做到哪些，见 `pr-pitfalls.md`「长页面没有页内导航」。吸顶、点了平滑滚过去、让出吸顶区的高度这三样纯 CSS 就够；高亮当前节要一小段脚本，只读位置、只改导航自己的属性，不碰业务脚本。全产品现在还没有这个控件，照总纲 5.3 第 4 条（一种控件全产品只有一个样子），第一处做完就收进样式库，别每页各抄一份；下面是骨架。

```html
<div class="page-split">
  <nav class="page-toc" aria-label="…">            <!-- 文案走 i18n -->
    <a href="#sec-general">…</a>
    <a href="#sec-voice">…</a>
    <a class="page-toc__sub" href="#sec-voice-mic">…</a>   <!-- 二级 -->
  </nav>
  <div class="page-main">
    <section id="sec-general">…</section>
    <section id="sec-voice">… <section id="sec-voice-mic">…</section></section>
  </div>
</div>
```

```css
.page-split {
  --toc-top: 0px;                      /* 页头也吸顶时，设成页头的高度 */
  display: grid;
  grid-template-columns: 9em minmax(0, 1fr);
  gap: 24px;
}
.page-toc {
  position: sticky;                    /* 和真正滚动的容器之间不能隔着设了 overflow: hidden / auto 的祖先，否则吸不住 */
  top: var(--toc-top);
  align-self: start;
  max-block-size: calc(100vh - var(--toc-top));   /* 节多时导航自己滚，最下面几项够得着；在内层容器里滚就换成那个容器的高度 */
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  box-shadow: inset 1px 0 var(--nk-line);         /* 左边一条细线，当前项的指示线压在它上面 */
}
.page-toc a {
  padding: 4px 12px;
  border-inline-start: var(--nk-lit-stroke) solid transparent;   /* 主色的细线（总纲 2.1 第 3 条），最细 3px，和 .nk-tabs 的当前页签同一种画法 */
  color: var(--nk-ink-2);
  text-decoration: none;
}
.page-toc a[hidden] { display: none; }
.page-toc .page-toc__sub { padding-inline-start: 24px; }
.page-toc a[aria-current="true"] { color: var(--nk-ink); border-inline-start-color: var(--nk-primary); }
.page-main section { scroll-margin-top: calc(var(--toc-top) + 12px); }

/* 窄于双栏的断点（总纲 2.10 第 3 条是 960px）：收成正文顶上一行，横向滚动 */
@media (max-width: 959px) {
  .page-split { grid-template-columns: minmax(0, 1fr); }
  .page-toc {
    z-index: 1;
    max-block-size: none;
    flex-direction: row;
    overflow: auto hidden;             /* 只横着滚 */
    white-space: nowrap;
    box-shadow: inset 0 -1px var(--nk-line);
    /* 吸顶时要盖住滚上去的正文，三套配色都得是不透明的底：--nk-surface-solid 可以，
       或者用这一页所在那一层的不透明底；--nk-surface-2 不行，它在星辉、黑金里只有 6% */
    background: var(--nk-surface-solid);
  }
  .page-toc a { border-inline-start: 0; border-block-end: var(--nk-lit-stroke) solid transparent; }
  .page-toc a[aria-current="true"] { border-block-end-color: var(--nk-primary); }
  .page-toc .page-toc__sub { display: none; }                          /* 一行里只放一级 */
  .page-main section { scroll-margin-top: calc(var(--toc-top) + 3em); } /* 再让出这一行 */
}
```

```js
// 只管两件事：高亮当前节、筛空的节在导航里一起收。scroller 是真正在滚的容器（整页滚就是 document.scrollingElement）。
function syncToc(toc, scroller) {
  const items = [...toc.querySelectorAll('a[href^="#"]')]
    // 不用 a.hash：节的 id 带中文时它是百分号编码的，getElementById 拿不到
    .map((a) => ({ a, sec: document.getElementById(a.getAttribute('href').slice(1)) }));
  for (const { a, sec } of items) a.hidden = !sec || !sec.getClientRects().length;  // 节被筛空（页面给它设了 hidden）
  const shown = items.filter(({ a }) => a.getClientRects().length);               // 窄屏藏起来的二级也不算
  const top0 = scroller === document.scrollingElement ? 0 : scroller.getBoundingClientRect().top;
  let current = shown[0];
  for (const it of shown) {
    // 判断线和点了以后停靠的位置用同一个偏移（节的 scroll-margin-top），不然点完高亮会退回上一节
    const margin = parseFloat(getComputedStyle(it.sec).scrollMarginTop) || 0;
    if (it.sec.getBoundingClientRect().top <= top0 + margin + 1) current = it;
  }
  const atBottom = scroller.scrollTop > 0 && scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 2;
  if (atBottom) current = shown.at(-1);   // 滚到底：最后一节可能顶不到线
  for (const { a } of items) {
    if (current && a === current.a) a.setAttribute('aria-current', 'true');
    else a.removeAttribute('aria-current');
  }
}
```

- 滚动时（`scroll` 事件本来就一帧最多一次）和搜索、筛选改完以后各调一次 `syncToc`。
- 点导航项用脚本滚：`preventDefault()` 后 `sec.scrollIntoView({ block: 'start', behavior })`，「减少动效」时 `behavior` 用 `'auto'`。`scrollIntoView` 认 `scroll-margin-top`，标题不会被吸顶区挡住；不改地址栏的 `#`，不和路由抢。
- 点了的那一项马上高亮；平滑滚动这一段里不让滚动去改高亮，等滚动停下（`scrollend`，配一个定时器兜底，见 `pr-pitfalls.md`「靠 `transitionend`…没有定时器兜底」）再交还，不然高亮会从中间几节一路扫过去。
- 窄屏一行放不下时，高亮换了要把当前项挪进视野：用 `toc.scrollTo({ left })` 只横着滚，不用 `a.scrollIntoView()`，它会连页面一起竖着滚。
- 高亮跟着滚动换不算「刚刚被点亮」，不播点亮的那一下（总纲 3.4 第 3 条、3.5）。
- 当前项只用主色细线加深一档的字标出来，不用 `--nk-lit` 的实心底：总纲 2.1 第 1 条「当前的导航项」用实心点亮，说的是外壳那一级导航；页内导航要比它轻，和 `.nk-tabs` 的当前页签一样归 2.1 第 3 条「主色的细线」。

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
7. **长页有页内导航，滚动后高亮跟着换**：在 `1440×900` 下，内容超过视口高度大约 1.5 倍、或分成四节以上的页面（每个页签单独算）都有带 `aria-label` 的页内 `nav`，可见的条目数等于可见的节数；把滚动容器滚到中间某一节、再滚到底，每次恰好一个条目带 `aria-current`，而且是对应的那一节（滚到底时是最后一节）；滚动前后导航的 `top` 不变（吸顶）；点一个中间的条目，等滚动停下，那一节的 `top` 不在吸顶区下沿以上（没被挡住），`aria-current` 在被点的那一项上（不会退回上一节）；窄视口（如 `760px` 宽）下所有可见条目的 `top` 相同（收成一行），页面本身没有横向滚动条，导航行计算出的背景色不透明（日夜都测，正文滚过去时不透出来）；有搜索或筛选的，把一节筛空后对应条目不可见，`aria-current` 不在它上面。
8. **切页签全过程内容区没有空白帧，旧内容不挪，页头和页签条的节点没被换掉**：切之前拿住页头、页签条的节点引用，切完断言还是同一个节点（`===`）、仍 `isConnected`，切的过程中它们的 `getAnimations()` 里没有进场动画；从点下去那一刻起按 20ms 一格取样到过渡结束，每一格内容区里都至少有一份内容可见，「可见」按它自己和祖先的 `opacity` 乘起来算，下限取一个明确的数（比如 0.5），不要只判大于 0；第一格里新内容已经在 DOM 里、不是全透明；旧内容还在 DOM 里的每一格，位移都是 0（`left`、`top` 和点下去之前一样），移出 DOM 以后不再检查；新内容每一格的横向位移（和它停稳后的 `left` 比）绝对值不超过 12 像素、纵向为 0；切到右边的页签时，第一格的位移为正（从右边进），切到左边时为负，之后逐格朝 0 收拢、绝对值不变大、不变号，结束时为 0；页面的滚动位置不变；整个过程在 `--nk-t-base` 加一点余量之内结束；模拟「减少动效」（Playwright 的 `reducedMotion: 'reduce'`）时一次换完、没有动画。写完把实现改回「先淡出再进场」，确认这条变红（见 `pr-pitfalls.md`「断言太弱，把修复撤掉照样通过」）；再改成「旧的往一边退、新的从另一边进，各挪二十多像素」，确认旧内容位移和新内容位移上限这两项变红。这一条只管同一页里的页签和子面板；外壳的一级导航之间整页切换照第 9 条，两条的要求相反。
9. **一级导航之间整页切换，新旧两页没有一帧同时看得见，都不位移，空白只有两三帧**：切之前拿住外壳（侧栏或顶栏）的节点引用，切完断言还是同一个节点（`===`）、仍 `isConnected`，切的过程中它的 `getAnimations()` 里没有进场动画；从点下去那一刻起用 `requestAnimationFrame` 一帧一帧取样，到新页淡入结束，每一帧分别算旧页、新页的可见度（自己和祖先的 `opacity` 乘起来），没有任何一帧两页都高于一个明确的下限（比如 0.05，要高于新页提前挂上时压到的那一点不透明度）；两页每一帧的 `left`、`top` 都不变（新页和它挂上的第一帧比），计算出的 `transform` 是 `none` 或者不带平移；两页都低于下限的连续帧数至少 1、最多 4（两三帧，留一帧余量，按帧数算，不按毫秒）；新页第一次高于下限的那一帧，它的主标题等关键元素已经排好版（高度不为 0）；模拟「减少动效」时一次换完、没有动画。写完分别把实现改成「两页重叠、新页上浮」和「淡出淡入用两头都缓的曲线」，确认这条各自变红。
10. **有滚动条和没有滚动条的页签、页面来回切，版面不横跳**：用显示滚动条的浏览器跑。Playwright 启动无头 Chromium 时默认带 `--hide-scrollbars`，滚动条不画也不占宽度，这条在默认参数下测不出来，所以启动时要去掉它：JS 写 `ignoreDefaultArgs: ['--hide-scrollbars']`，Python 写 `ignore_default_args=["--hide-scrollbars"]`，`tests/frontend/test_neko_ui_float_scrollbar.py` 里有现成的写法。挑一对内容超过一屏和不到一屏的页签（或一级导航页面），来回切几次，全过程用 `requestAnimationFrame` 一帧一帧取外壳、页标题、页签条、贴右的控件的 `getBoundingClientRect()` 的 `left` 和 `right`，横向位置的变化都是 0；视口内容宽度（`document.documentElement.clientWidth`，或真正在滚的容器的 `clientWidth`）不变。写完把浮动滚动条去掉（比如把 `<html>` 的 `data-nk-scrollbar` 改成 `native`），确认这条变红；再用默认的启动参数跑一次，确认它在藏着滚动条时照样通过，说明去掉那个参数是必要的。

第 7 到 10 条不只独立页要写：插件管理页这类单独的前端工程，写进它自己的 e2e（`frontend/plugin-manager/src/e2e/`）。
