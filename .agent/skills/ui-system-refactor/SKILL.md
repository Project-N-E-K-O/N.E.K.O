---
name: 🎨 UI 设计规范
description: Project N.E.K.O.「晴窗与星辉」视觉语言、反平铺页面信息架构规范与提交前自检清单。改造或新建任何前端页面、弹窗、独立窗口前必读。
---

# 🎨 UI 设计规范（晴窗与星辉 + 反平铺）

Project N.E.K.O. 的权威界面规范是仓库文档 [`docs/design/ui-overhaul/00-design-language.md`](../../../docs/design/ui-overhaul/00-design-language.md)（**晴窗与星辉**设计语言，样式库 `static/css/neko-ui.css`、独立页壳 `static/css/neko-page.css`）。

> 旧版 V1.0 的「胶囊 50px + 20 层 text-shadow 描边 + 写死品牌蓝」规范已过时，**不要再套用**。

## 一、改页面前先做「反平铺」信息架构（硬性前置）

只把颜色和圆角换成 `--nk-*` 变量，**不等于做好了 UI**。本仓库旧页面最普遍的通病是**平铺**——把副标题、前置条件、警告、详细说明、全部表单项和主列表按顺序堆满屏幕，没有叙事、没有主次、没有引导、没有折叠。

改写旧页或新建页面时，**先按以下五条理顺结构和叙事，再上玻璃与配色**：

1. **首屏先见主角**：打开页面半屏以内必须露出核心内容（列表、主开关、核心表单或主动作）。副标题、环境说明、重名提醒、原理与时长细节只要超过 2 句，一律收进默认关闭的折叠块（设置窗口用 `NekoUI.createDisclosure`，独立页优先用零 JS 改动的原生 `<details>`），首屏只留 1 行状态摘要。
2. **按状态立叙事，主按钮唯一，破坏性操作退边**：
   - 有多阶段状态的页面（如未录入 vs 已录入），按当前阶段动态调整阅读主次：优先用 DOM 顺序配 `[hidden]`（保证视觉与键盘 Tab 焦点顺序一致，不用 CSS `order` 制造焦点跳跃），再用纯 CSS `:has()` 降级已完成步骤的按钮视觉权重。
   - 同一动作栏最多一颗点亮主按钮（`background: var(--nk-lit); color: var(--nk-on-lit)`）；删除 / 忘记 / 清空等破坏性操作用透明底 + 细红边退到行尾（`margin-inline-start: auto`）。
   - 动作栏用弹性行按可见按钮自然排布，**禁止**写死 4 列等宽网格留下大片空槽。
3. **单栏收宽、工作台双栏、同组控件并排**：
   - 单流程页内容舞台收在 `640px–760px`（双栏详情正文亦 `<= 740px`），禁止把短句横拉在 1080px+ 宽屏上。
   - 「输入 + 列表」工作台页面在 `>= 960px` 默认双栏，不要求用户最大化才切双栏。
   - 同一步的轻量选项（如来源 + 方式、语种 + 名称）做成两列并排，避免 6～7 层纵向死堆。
4. **渐进披露，消灭重复文案**：首启引导弹窗只突出「现在要做的 3 步」，底部规则细节折叠进 `<details>`；同一句状态或提示不要在多个区域反复贴。
5. **合并碎盒，克制中英混排字距**：
   - 同一对象的相邻内容（如剧目前情 + 双角色对照）合进一张 `.nk-card` 内用细线/浅底区分，禁止卡片里套阴影圆角碎盒。
   - 含拉丁字母 / 英文词的标题（如 `Owner 声纹`）字距限制在 `calc(var(--nk-ls, 1) * .04em)`～`.06em`，绝不对中英混排标题套用 `.18em`–`.20em` 宽字距把单词拉散。

详细反例对照、实改范式与 CSS 技巧见 [反平铺排版实战手册](references/anti-flat-layout.md)。

## 二、交互动效、小按钮统一与状态引导（反「静态截图盲区」）

只看静止截图验收，必然漏掉动态交互问题。改页面时必须把「动起来长什么样」当成一等需求：

1. **小按钮一律对齐 `.nk-btn` 家族，严禁「日间悬停无反应」**：
   - 「刷新 / 预览 / 删除 / 选择文件 / 查看 / 收藏 / 使用说明」等小按钮必须共用 `neko-ui.css` 的 `.nk-btn--secondary` / `--tonal` / `--danger` / `--danger-quiet` 规格与过渡，禁止每个页面各自手写一套扁平孤立样式。
   - **晴窗近白/浅底按钮陷阱**：浅底上单靠 `filter: brightness(1.06)` 会因 RGB 截断看不出任何悬停变化，必须同步切换边框色（`var(--nk-primary)` / 危险色）、柔和底染与 `--nk-hover-wash` 外晕，按下给 `scale(var(--nk-press-sm))`。
2. **凡页面有待办或故障修复操作，必须有亲切且明确的状态引导**：
   - 引导动效（`.nk-nudge` + 点亮星角）由**真实业务状态机**驱动，而非死板静态类名或粗暴 `:has(已启用)` 一刀切。
   - 只要存在需要用户执行的动作（如「检查并加载资源」「修复资源」「启用麦克风并试录」「开始录入」），当前待办按钮就必须清晰地亮起并带流光呼吸（同屏始终最多 1 处，完成后自动交接给下一步或彻底熄灭）；**即使已有旧配置，只要资源缺失/损坏，修复按钮依然必须被点亮并引导**。
3. **动态显隐零瞬切，方向从触发器出发**：
   - 原生 `<details>` 依托 `neko-ui.css` 内置 `::details-content` 平滑展开；原生 `<dialog>` 必须配 `@starting-style` + `transition-behavior: allow-discrete`（含 `::backdrop`）做到打开与关闭双程过渡；业务 JS 切换 `[hidden]` 的子面板、进度条、提示语在 `:not([hidden])` 上挂 `nk-dropdown-in` 或 `nk-panel-reveal`。
   - **下拉菜单方向红线**：向下展开的下拉菜单与折叠体只能用 `nk-dropdown-in`（负 Y 垂落到 0），**严禁套用自下而上浮起的 `nk-rise`**。
   - **列表选项切换红线**：切换选中项时严禁 `list.textContent = ''` 清空重建全部选项 DOM（会直接杀死所有 CSS 过渡与 `NekoUI.flash` 点亮动效），必须原地复用节点更新 `aria-selected` 并触发 `NekoUI.flash` + 详情区 `nk-content-swap`（同一项后台刷新数据时不重播）。
4. **折叠区文案只写用户真想知道的事**：
   - 展开说明不是给开发者堆部署免责声明或技术边角料的垃圾桶；优先写清「工作原理」和「怎么做更容易成功 / 遇错怎么处理」，写完站在普通用户角度重读一遍。

## 三、晴窗与星辉核心视觉红线

- **双主题 + 多配色变量化**：只用 `static/css/neko-ui.css` 的 `--nk-*` 变量，不写硬编码颜色，不新写 `[data-theme="dark"] .xxx` 覆盖块；兼容日间（晴窗：蓝/白/粉，**禁金色**）、夜间（星辉：紫/金/粉，**禁天蓝**）及黑金配色。
- **玻璃层级**：一块面板最多一种晴空（`.nk-glass--sky`）；独立页面用 `.nk-glass--ice` 做画布，晴空只留在页头或侧栏，卡片用 `.nk-card`。
- **通用弹窗兼容 Theme Studio**：改 `.modal-overlay` / `.modal-dialog` 样式时，必须保留 `--nts-overlay-bg` / `--nts-modal-radius` / `--nts-modal-bg` / `--nts-modal-text` 优先回退到 `--nk-*`，且**不要覆写** `.modal-overlay` 的顶层 `z-index`（避免被 driver.js 新手引导层遮住）。
- **动画与层叠陷阱**：含自定义下拉菜单的卡片用 `animation-fill-mode: backwards`（不要用 `both` / `forwards` 残留 `transform` 制造低层 stacking context 挡住菜单）；全屏遮罩只淡入不做 `nk-rise` 位移（避免顶部露缝），只让内部卡片做 `nk-rise`。
- **字体与高对比度**：不使用 `font-weight >= 600`；字距统一乘 `var(--nk-ls, 1)`；自定义滑块/控件必须补 `@media (forced-colors: active)` 规则。

## 四、提交前必跑自检与交互态视觉验收

1. **静态色板与文案守门**：
   `node docs/design/ui-overhaul/tools/design-lint.cjs`（新改的独立页 CSS 要加入该脚本的 `PAGE_CSS` 名单）
2. **配色与对比度守门**：
   `node docs/design/ui-overhaul/tools/palette-check.cjs`（首次在新检出或 worktree 中需先进入 `frontend/plugin-manager` 执行 `npm ci`，并确保本机已安装系统 Chrome）
3. **独立页结构、动效与状态引导合同测试**：
   `uv run pytest tests/frontend/test_standalone_pages_stellar.py`（必须同时守住首屏主角、折叠状态、宽度/字距、**浅底小按钮日间悬停真实变化**、**下拉菜单展开方向**、**各故障/待办态唯一 `.nk-nudge` 引导**、**列表切换 DOM 复用与动效**）
4. **真视口交互态自查（交给用户前必做，禁止只看静图！）**：
   分别在日间与夜间（以及首启弹窗、未加载、资源损坏待修复、已启用、窄屏）截真实页面图，并**真实点击/悬停每一类交互**（小按钮悬停按下、下拉框展开方向、`<details>`/`<dialog>`/`[hidden]` 面板开合、列表切换）——**自己点着别扭、僵硬、瞬切或不知该点哪的，先自己改顺手再找用户验收**。

## 参考文档

- 📘 [晴窗与星辉完整设计语言](../../../docs/design/ui-overhaul/00-design-language.md) — 哲学、全套变量、动效与自查清单
- 🧰 [检查与截图工具说明](../../../docs/design/ui-overhaul/tools/README.md) — `design-lint`、`palette-check`、`align-check`、`probe` 等用法
- 📐 [反平铺排版实战手册](references/anti-flat-layout.md) — 反模式对照、零 JS 渐进披露写法与四页改造复盘
- 🗄️ [历史 V1.0 规范（已过时，仅作老代码考古）](references/design-system.md)
