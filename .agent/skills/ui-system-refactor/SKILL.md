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
   - 同一动作栏最多一颗点亮主按钮（`background: var(--nk-lit); color: var(--nk-on-lit)`）；删除 / 忘记 / 清空等破坏性操作使用原版无描边浅红底 `.nk-btn--danger` 并退到行尾（`margin-inline-start: auto`）。
   - 动作栏用弹性行按可见按钮自然排布，**禁止**写死 4 列等宽网格留下大片空槽。
3. **单栏收宽、工作台双栏、同组控件并排**：
   - 单流程页内容舞台收在 `640px–720px`（双栏详情正文亦 `<= 740px`），禁止把短句横拉在 1080px+ 宽屏上。
   - 「输入 + 列表」工作台页面在 `>= 960px` 默认双栏，不要求用户最大化才切双栏。
   - 同一步的轻量选项（如来源 + 方式、语种 + 名称）做成两列并排，避免 6～7 层纵向死堆。
4. **渐进披露，消灭重复文案**：首启引导弹窗只突出「现在要做的 3 步」，底部规则细节折叠进 `<details>`；同一句状态或提示不要在多个区域反复贴。
5. **合并碎盒，克制中英混排字距**：
   - 同一对象的相邻内容（如剧目前情 + 双角色对照）合进一张 `.nk-card` 内用细线/浅底区分，禁止卡片里套阴影圆角碎盒。
   - 含拉丁字母 / 英文词的标题（如 `Owner 声纹`）字距限制在 `calc(var(--nk-ls, 1) * .04em)`～`.06em`，绝不对中英混排标题套用 `.18em`–`.20em` 宽字距把单词拉散。

详细反例对照、实改范式与 CSS 技巧见 [反平铺排版实战手册](references/anti-flat-layout.md)。

## 二、交互动效、现成控件复用与状态引导（反「静态观察思考」）

只看代码推理或只拍静止截图验收，必然漏掉动态交互、关闭中途帧塌陷和按钮缺动效等问题。改页面时必须把「直接复用 `neko-ui` 现成控件 + 亲自实测点一遍」当成硬性工作流：

1. **严禁手写孤立按钮，更严禁私自新造按钮样式或魔改原版按钮外观与动效——严格复用 `neko-ui.css` 原版 5 档按钮**：
   - 每个迁移页面必须加载 `static/neko-ui.js`；页内**所有**按钮只允许使用 `neko-ui.css` 原版 5 档变体，按职责严格归位，**禁止私造新变体或滥用带框次按钮 / 列表浅底按钮**：
     - `.nk-btn--primary`：一屏最多一颗点亮主操作（渐变底 + 四芒星角）；
     - `.nk-btn--tonal`：**仅限列表/条目里每一行都有的主要动作**（如试听、上传、收藏；主色浅底无描边，不得滥用到顶栏「使用说明」等单颗辅助按钮上）；
     - `.nk-btn--secondary`：常规次要按钮（原版白底浅灰边），克制使用，不得把顶栏工具、收起、取消全塞进线框按钮；
     - `.nk-btn--ghost`：无底无边轻按钮（悬停铺原版 `--nk-primary-soft` 浅底），用于「使用说明」「刷新」「更多剧本」「导入剧本」「收起」「取消」等辅助操作；
     - `.nk-btn--danger`：原版无描边浅红底，用于删除、忘记、结束演绎、覆盖本地等破坏性操作。
   - **动效总纲红线**：`neko-ui.js` 只为原版「点亮态」控件（`.nk-btn--primary` / `.nk-starcorner` / `.nk-seg > button`）自动触发 `NekoUI.flash`（晴窗 `nk-wash`+转星 / 星辉 `nk-flare`+迸星芒+星点）；非主按钮保持原版纯缩放按压与原生悬停，**禁止在晴窗按钮上叠加亮青细描边、外圈蓝晕、发光 blur、点击外扩波纹或被总纲废弃的白色斜扫光**；页面 CSS 不得在按钮上写高权重 `animation:` 规则压掉 `.is-just-lit`。
   - 分段切换直接挂 `.nk-seg`，分组列表直接挂 `.nk-groupcard` + 细线行 + `.nk-kv`（禁止外卡 → 行卡 → 子区卡 → 字段卡四层套娃），运行态圆点直接挂 `.nk-status-dot`。
2. **凡页面有待办或故障修复操作，必须按原版「晴窗是漫、星辉是点」动效语汇引导**：
   - 引导动效（`.nk-nudge` 仅配合 `.nk-btn--primary`）由**真实业务状态机**驱动，而非死板静态类名或粗暴 `:has(已启用)` 一刀切；全屏始终最多 1 处，完成后自动交接给下一步或彻底熄灭（**即使已有旧配置，只要资源缺失/损坏，修复按钮依然必须被点亮并引导**）。
   - **严禁自造日夜混用的山寨引导动画**：晴窗下 `.nk-nudge` 守死「不发光、零外环、不用斜扫光」，走同源 `nk-wash` 90° 水平柔光慢漫过 + 四芒星 `nk-twinkle` 轻转四分之一圈（`scale(1)`）；星辉下零漫光、零外扩环，走同源亮着圆钮的 `--nk-lit-glow` 原位暖金柔光呼吸 + 四芒星 `nk-star-blink` 轻闪星芒。
   - **禁止同句提示重复贴两遍**：当下方资源卡已展示完全相同的状态提示时，上方关联按钮的 `aria-describedby` 提示需视觉去重（保留读屏文本，不把同一句话上下贴两遍）。
3. **严防任何 0ms 瞬切（宁可等动效放完再过渡），方向从触发器出发，关闭中途帧严禁塌陷**：
   - **等主按钮点亮动效播完再收起/关窗（`NekoUI.waitFlash`）**：点亮主按钮（含确认弹窗里的确认按钮、小剧场「继续 / 开始」）点击触发 `NekoUI.flash` 后保持 `opacity: 1`（不得在 `0ms` 变灰压暗），关弹窗、切页或 `window.close()` 前先用 `NekoUI.waitFlash(btn)` 等主体动效播完再接离场过渡（`prefers-reduced-motion` 下立即返回）。
   - **双程显隐 + 非对称 `overflow` + 焦点防抢滚**：原生 `<details>` 依托 `neko-ui.css` 内置 `::details-content` 平滑展开；原生 `<dialog>` 配 `@starting-style` + `transition-behavior: allow-discrete`（含 `::backdrop`）做到打开与关闭双程过渡——**硬性避坑：`flex-direction: column` 等布局属性必须写在基础选择器上而非 `[open]` 内**，否则关闭移除 `[open]` 的 360ms 过渡期内元素会瞬回 `flex-direction: row`，把弹窗和按钮拉成竖条爆版！凡由 `[hidden]`、`:empty` 或内联 `style.display = 'none'` 显隐的进度条、提示条、表单行、子面板，一律补齐 `@starting-style` + 尺寸/透明度双向过渡 + 非对称 `overflow`（收起 `0s allow-discrete`，展开 `0s var(--nk-t-base) allow-discrete`）+ **仅在隐藏态挂 `display ... allow-discrete`**（防止拖慢响应式断点）；点击展开新区块时的 `focus()` 必须传 `{ preventScroll: true }` 防止把原布局瞬拽出视口，异步加载期间不得在 `0ms` 剥夺主按钮的 `.nk-btn--primary` 身份。
   - **下拉菜单方向红线**：向下展开的下拉菜单与折叠体只能用 `nk-dropdown-in`（负 Y 垂落到 0），**严禁套用自下而上浮起的 `nk-rise`**。
   - **主从列表切换与异步列表刷新红线（统一走框架 `beginSwapLeave` + `smoothSwap` + `revealSwap`）**：切换选中项时严禁 `list.textContent = ''` 清空重建全部选项 DOM（会直接杀死所有 CSS 过渡与 `NekoUI.flash` 点亮动效），更禁止在刷新列表或切详情时 `0ms` 瞬塌容器高度再把新节点直接砸进复用中的 `<tbody>`/列表容器；必须原地复用列表节点触发 `NekoUI.flash(选中项)`，并对异步刷新列表与动态容器切换统一使用 `NekoUI.beginSwapLeave`（旧内容先淡出并 `inert` 锁交互，与接口并行，按钮不在用户手下挪位）+ `NekoUI.smoothSwap`（同步写 DOM 保契约 + 父子联动高度平滑补间 + 双主题 `.nk-swap-enter` 渐入，晴窗轻浮漫入、星辉零位移叠 `nk-ignite`；分页追加仅淡入新增行；后台静默刷新不重播）。
   - **动态行按钮与二级弹窗零漏网**：JS 动态生成的行内状态按钮（如音色预览 loading 旋转圈 + playing 点亮 `NekoUI.flash` + 脉动声波）及所有二级弹窗（如「导入已有音色」弹窗、预览失败卡）必须全量接入原版 5 档 `.nk-btn`、防竖折表头与柔和离场（同步摘除节点前调 `NekoUI.leaveGhost` 并剥离业务查询类名、在新弹窗打开前清理旧替身），绝不允许遗留 `btn sm` 裸按钮。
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
   `uv run pytest tests/frontend/test_standalone_pages_stellar.py`（必须同时守住首屏主角、折叠状态、宽度/字距、**原版 5 档按钮无私造外环/波纹与二级弹窗零裸按钮**、**下拉菜单展开方向**、**各故障/待办态唯一 `.nk-nudge` 双主题原版动效**、**主按钮 `waitFlash` 防截断与列表切换先退后进零跳位**、**动态区块双程过渡与 `{ preventScroll: true }` 不抢滚**）
4. **实测体验循环迭代（强制闭环，严禁只靠静态观察思考交差！）**：
   - **流程钉死**：`改动代码 → 在真实运行的后端上打开浏览器 → 逐个真实悬停/点击/展开/收起/关弹窗（含主页面与所有二级弹窗、动态行按钮，并抓 100–150ms 关闭中途帧检查无塌陷、无 0ms 瞬切、无滚动条骤跳）→ 检查日夜双主题及未加载/故障/已启用/窄屏子状态 → 发现任何僵硬、瞬切、错位、裸按钮、套娃、重复文案或无动效问题立即修改 → 再跑一轮真机体验验证`。
   - **禁止跳过实测循环**：静态看 CSS 永远发现不了 `<dialog>` 关闭中途退回 `flex-direction: row` 爆版、按钮未挂 `.nk-btn` 导致点击无点亮光效、展开箭头与两行文案高度错位或上下两处重复同一句提示；必须自己先当真用户点顺手，再交用户验收。

## 参考文档

- 📘 [晴窗与星辉完整设计语言](../../../docs/design/ui-overhaul/00-design-language.md) — 哲学、全套变量、动效与自查清单
- 🧰 [检查与截图工具说明](../../../docs/design/ui-overhaul/tools/README.md) — `design-lint`、`palette-check`、`align-check`、`probe` 等用法
- 📐 [反平铺排版实战手册](references/anti-flat-layout.md) — 反模式对照、零 JS 渐进披露写法与四页改造复盘
- 🗄️ [历史 V1.0 规范（已过时，仅作老代码考古）](references/design-system.md)
