---
name: 🎨 UI 设计规范
description: Project N.E.K.O.「晴窗与星辉」视觉语言、反平铺页面信息架构规范与提交前自检清单。改造或新建任何前端页面、弹窗、独立窗口前必读。
---

# 🎨 UI 设计规范（晴窗与星辉 + 反平铺）

Project N.E.K.O. 的权威界面规范是仓库文档 [`docs/design/ui-overhaul/00-design-language.md`](../../../docs/design/ui-overhaul/00-design-language.md)（**晴窗与星辉**设计语言，样式库 `static/css/neko-ui.css`、独立页壳 `static/css/neko-page.css`）。

> 旧版 V1.0 的「胶囊 50px + 20 层 text-shadow 描边 + 写死品牌蓝」规范已过时，**不要再套用**。

**总纲不能顺手改。** 要改 `00-design-language.md`，在 PR 描述里写明改了哪几节、为什么改，等项目负责人看过后由他给 PR 打 `design-language-approved` 标签；在那之前 CI 的「Design spec change needs owner approval label」一直是红的（这个检查只对目标分支是 `main` 的 PR 运行）。检查只看 PR 上现在有没有这个标签：标签打上以后再改总纲，它不会重新变红，要在 PR 里说明又改了什么，请项目负责人再看。代理不许自己建或者打这个标签。流程见贡献文档「界面改动」一页（`docs/contributing/ui-changes.md`）。

动手前先看 [界面 PR 里踩过的坑](references/pr-pitfalls.md)：#4619、#4629 实际出过的问题，#4629 把 #4619 的坑又踩了一遍。评审别人的界面 PR 照 [界面 PR 怎么评审](references/reviewing-ui-prs.md) 做。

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
   - 独立页头标题直接使用 `--nk-type-page-title` / `--nk-type-page-title-track`（`0.06em` 字距），绝不对含英文词的标题套用 `.18em`–`.20em` 宽字距把单词拉散。

详细反例对照、实改范式与 CSS 技巧见 [反平铺排版实战手册](references/anti-flat-layout.md)。

## 二、交互动效、现成控件复用与状态引导（反「静态观察思考」）

只看代码推理或只拍静止截图验收，必然漏掉动态交互、关闭中途帧塌陷和按钮缺动效等问题。改页面时必须把「直接复用 `neko-ui` 现成控件 + 亲自实测点一遍」当成硬性工作流：

1. **严禁手写孤立按钮，更严禁私自新造按钮样式或魔改原版按钮外观与动效——严格复用 `neko-ui.css` 五种 `.nk-btn`（以总纲 §4.2 为准）**：
   - 每个迁移页面必须加载 `static/neko-ui.js`；页内**所有**按钮只允许使用 `neko-ui.css` 五种变体，按 §4.2 严格归位：
     - `.nk-btn--primary`：这一屏最要紧的 1 颗动作，点亮（渐变底 + 四芒星角）；禁用时不点亮（同禁用次按钮，无角星且圆角恢复），仅 `is-just-lit` / `aria-busy="true"` / `is-loading` 执行态保持点亮；
     - `.nk-btn--tonal`：重复出现的主要动作（如列表每一行都有的试听、上传，主色浅底无描边）；
     - `.nk-btn--secondary`：**正文里的普通动作、功能入口与局部工具默认用它**（如「更多剧本」「导入剧本」「加载更多」「手动填写 ID」「麦克风设置」「使用说明」、列表卡片里的「刷新」等，字色始终走 `--nk-primary-ink-base`）；
     - `.nk-btn--ghost`：**只出现在两种地方**：一是取消、关闭、收起这类退出的动作（旁边通常有一颗更重的按钮）；二是窗口最上面标题那一条（`.nk-page-header` / `.nk-titlebar`）里的工具，和窗口按钮在同一条上（如页头「前往 API 设置」「刷新」）。正文里的入口和工具不用它，只有字看不出能点；看的是位置，不是这颗按钮重不重要；
     - `.nk-btn--danger`：删了找不回来的破坏性动作（原版无描边浅红底 `--nk-danger-soft` + `--nk-danger`，如删除、忘记；非永久删除如「结束演绎」用 `secondary`）。
   - **动效总纲红线**：`neko-ui.js` 只为点亮态控件（`.nk-btn--primary` / `.nk-starcorner` / `.nk-seg > button`）自动触发 `NekoUI.flash`（晴窗 `nk-wash`+转星 / 星辉 `nk-flare`+迸星芒+星点）；通用弹窗 `.modal-btn-primary` 的点亮与等待**仅在独立页（`body.nk-standalone-page`）生效**；非主按钮保持原版缩放按压与变量驱动悬停（晴窗压深底色、星辉亮一档并保对比度 >= 4.5），**禁止在晴窗按钮上叠加亮青细描边、外圈蓝晕、发光 blur、点击外扩波纹或被总纲废弃的白色斜扫光**；页面 CSS 不得在按钮上写高权重 `animation:` 规则压掉 `.is-just-lit`。
   - 分段切换直接挂 `.nk-seg`，分组列表直接挂 `.nk-groupcard` + 细线行 + `.nk-kv`（禁止外卡 → 行卡 → 子区卡 → 字段卡四层套娃），状态指示点用 `.nk-status-dot`（保持静止，不做常驻呼吸）；单选用星（`--nk-star-mask`），多选/开关/步骤完成态用猫爪（`--nk-paw-mask`，勾选格和步骤条支持踩爪印）；右上角窗口控制钮统一无胶囊外框（对齐 `.nk-winbtn`：外层透明无边无影，内部 `30×30` 圆形按钮悬停铺柔和浅底、关闭悬停淡红底，由 `neko-page.css` 统一承接）。
2. **凡页面有待办或故障修复操作，必须按原版「晴窗是漫、星辉是点」动效语汇引导**：
   - 引导动效（`.nk-nudge` 仅配合 `.nk-btn--primary`）由**真实业务状态机**驱动，而非死板静态类名或粗暴 `:has(已启用)` 一刀切；全屏始终最多 1 处，完成后自动交接给下一步或彻底熄灭（**即使已有旧配置，只要资源缺失/损坏，修复按钮依然必须被点亮并引导**）。
   - **严禁自造日夜混用的山寨引导动画**：晴窗下 `.nk-nudge` 守死「不发光、零外环、不用斜扫光」，按 8 秒节拍走同源 `nk-wash` 90° 水平柔光慢漫过 + 四芒星 `nk-twinkle` 轻转四分之一圈（`scale(1)`）；星辉下零漫光、零外扩环，按 4 秒节拍走同源亮着圆钮的 `--nk-lit-glow` 原位暖金柔光呼吸 + 四芒星 `nk-star-blink` 轻闪星芒。
   - **禁止同句提示重复贴两遍**：当下方资源卡已展示完全相同的状态提示时，上方关联按钮的 `aria-describedby` 提示需视觉去重（保留读屏文本，不把同一句话上下贴两遍）。
3. **严防 0ms 瞬切，方向从触发器出发，关闭中途帧严禁塌陷**：
   - **`NekoUI.waitFlash` 统一节拍**：点亮主按钮（含独立页多按钮确认弹窗确认按钮、小剧场「继续 / 开始」）点击触发 `NekoUI.flash` 后保持 `opacity: 1`，关弹窗、切页或 `window.close()` 前经 `NekoUI.waitFlash(btn)` 等到亮起来就关，**上限 `--nk-t-base`（晴窗 360ms、星辉 150ms），单按钮提示框不等；仅独立页（`body.nk-standalone-page`）生效**（`prefers-reduced-motion` 下跳过等待）。
   - **双程显隐 + 非对称 `overflow` + Flex/Grid 防跳变 + 焦点防抢滚**：原生 `<details>` 依托 `neko-ui.css` 内置 `::details-content` 平滑展开；原生 `<dialog>` 配 `@starting-style` + `transition-behavior: allow-discrete`（`flex-direction: column` 写在基础选择器而非 `[open]` 内防关闭中途塌陷）；动态 `[hidden]` / `:empty` / `display: none` 区块配双程过渡与非对称 `overflow`——**若该折叠区块位于列向 Flex 或 CSS Grid 内，必须显式写 `min-block-size: 0`**（`overflow: clip` 不会像 `overflow: hidden` 那样清零默认的 `min-block-size: auto`，否则整个过渡期高度卡死、首/尾帧瞬间跳变；顶层首屏主卡则避免套 `0px` 入场，详细避坑见 `docs/design/ui-overhaul/tools/README.md`）；展开新区块的 `focus()` 必传 `{ preventScroll: true }`。
   - **下拉菜单方向红线**：向下展开的下拉菜单与折叠体只能用 `nk-dropdown-in`（负 Y 垂落到 0），**严禁套用自下而上浮起的 `nk-rise`**。
   - **主从列表切换与异步列表刷新**：原地复用列表节点触发 `NekoUI.flash`，异步列表刷新统一走 `NekoUI.beginSwapLeave` + `NekoUI.smoothSwap` + `NekoUI.revealSwap`；切换条目时若辅助接口较慢，不得把整块详情区长时间置空不可见，应先渲染新条目主体内容并局部展示加载态。
   - **动态行按钮与二级弹窗零漏网**：JS 动态生成的行内状态按钮及所有二级弹窗必须全量接入五种 `.nk-btn` 与柔和离场（`NekoUI.leaveGhost`），严禁遗留未样式化裸按钮。
4. **折叠区文案只写用户真想知道的事**：
   - 展开说明不是给开发者堆部署免责声明或技术边角料的垃圾桶；优先写清「工作原理」和「怎么做更容易成功 / 遇错怎么处理」，写完站在普通用户角度重读一遍。

## 三、晴窗与星辉核心视觉红线

- **双主题 + 多配色变量化**：只用 `static/css/neko-ui.css` 的 `--nk-*` 变量，不写硬编码颜色，不新写 `[data-theme="dark"] .xxx` 覆盖块；兼容日间（晴窗：蓝/白/粉，**禁金色**）、夜间（星辉：紫/金/粉，**禁天蓝**）及黑金配色。
- **玻璃层级**：一块面板最多一种晴空（`.nk-glass--sky`）；独立页面用 `.nk-glass--ice` 做画布，晴空只留在页头或侧栏，卡片用 `.nk-card`。
- **通用弹窗兼容 Theme Studio**：改 `.modal-overlay` / `.modal-dialog` 样式时，必须保留 `--nts-overlay-bg` / `--nts-modal-radius` / `--nts-modal-bg` / `--nts-modal-text` 优先回退到 `--nk-*`，且**不要覆写** `.modal-overlay` 的顶层 `z-index`（避免被 driver.js 新手引导层遮住）。
- **动画与层叠陷阱**：含自定义下拉菜单的卡片用 `animation-fill-mode: backwards`（不要用 `both` / `forwards` 残留 `transform` 制造低层 stacking context 挡住菜单）；全屏遮罩只淡入不做 `nk-rise` 位移（避免顶部露缝），只让内部卡片做 `nk-rise`。
- **字体与高对比度**：字体、字号、字重、字距按总纲 2.6，这里不另抄。总纲里没有的两条：等宽的 ID 设 `letter-spacing: 0`；自定义滑块/控件要补 `@media (forced-colors: active)` 规则。

## 四、提交前必跑自检与交互态视觉验收

1. **静态色板与文案检查（已接入 PR CI）**：
   `node docs/design/ui-overhaul/tools/design-lint.cjs`（在 `.github/workflows/unit-test-shards.yml` 的 `frontend-contract (Node)` job 自动执行；新改的独立页 CSS 要加入该脚本的 `PAGE_CSS` 名单）
2. **配色与对比度检查（本地必跑，合入 `main` 后在 `remote-voice-chromium` 运行，不在 PR CI 运行）**：
   `node docs/design/ui-overhaul/tools/palette-check.cjs`（需 Playwright；worktree 下可通过 `NEKO_TEST_PLAYWRIGHT_MODULE` 指向已有 `frontend/plugin-manager/node_modules/playwright`）
3. **独立页结构、动效与状态引导合同测试（仅本地验证，不在 PR CI 自动运行）**：
   `uv run pytest tests/frontend/test_standalone_pages_stellar.py`（改独立页提交前在本地跑通，覆盖首屏主角、折叠状态、宽度/字距、五种按钮分工与无私造外环/波纹、下拉菜单几何展开方向、待办态唯一 `.nk-nudge`、独立页 `waitFlash` 节拍与非独立页不受影响、慢接口详情不留白与列表平滑切换）
4. **浏览器交互实测循环（不靠静态看代码或只拍静图交差）**：
   - **流程钉死**：`改动代码 → 在浏览器中打开页面 → 逐个真实悬停/点击/展开/收起/关弹窗（含主页面与所有二级弹窗、动态行按钮，并抓关闭中途帧检查无塌陷、无 0ms 瞬切、无滚动条骤跳）→ 检查日夜双主题及未加载/故障/已启用/窄屏子状态 → 发现任何僵硬、瞬切、错位、裸按钮、套娃、重复文案或无动效问题立即修改 → 再跑一轮验证`。
   - 若本次只在 Chromium 浏览器中验证、未在真实 Electron 桌面端里实测，PR 说明里必须如实写明。

## 参考文档

- 📘 [晴窗与星辉完整设计语言](../../../docs/design/ui-overhaul/00-design-language.md) — 哲学、全套变量、动效与自查清单
- 🧰 [检查与截图工具说明](../../../docs/design/ui-overhaul/tools/README.md) — `design-lint`、`palette-check`、`align-check`、`probe` 等用法
- 📐 [反平铺排版实战手册](references/anti-flat-layout.md) — 反模式对照、零 JS 渐进披露写法与四页改造复盘
- 🧯 [界面 PR 里踩过的坑](references/pr-pitfalls.md) — #4619、#4629 实际出过的问题：现象、对应总纲哪一节、正确做法
- 🔍 [界面 PR 怎么评审](references/reviewing-ui-prs.md) — 跑起来看、前后对比图、撤掉修复看测试、查 CI 是否真跑、守卫管不到的地方
- 🗄️ [历史 V1.0 规范（已过时，仅作老代码考古）](references/design-system.md)
