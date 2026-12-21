# 检查和截图工具

这里收录了 `docs/design/ui-overhaul/00-design-language.md` 第五节的自查工具和截图脚本。在仓库根目录运行一次 `npm ci`，浏览器工具会从 `frontend/plugin-manager` 工作区加载 `@playwright/test`。大多数浏览器检查使用系统 Chrome。只运行 `design-lint.cjs` 的静态检查无需安装浏览器依赖。

在仓库根目录执行 `node docs/design/ui-overhaul/tools/<脚本>`。下文的 `node tools/<脚本>` 是从 `docs/design/ui-overhaul/` 执行时的简写。

除了 `design-lint.cjs`（不带 `--page`）、`palette-check.cjs` 和 `icon-sheet.cjs`，都要先起本地后端（`uv run python launcher.py`，端口 48911）。后端跑在别的地址时，用环境变量 `NEKO_UI_BASE` 指过去（`probe.cjs` 和借它开页面的脚本、`motion-audit.cjs` 认这个变量），例如 `NEKO_UI_BASE=http://127.0.0.1:48912 node tools/scroll-flash.cjs both`。

## 设计检查

每个检查查什么、及格线、提交前的清单，在规范第五节。这里写用法。

- **`node tools/design-lint.cjs`**：只查源码，几秒钟，**已接入 PR CI**（`.github/workflows/unit-test-shards.yml` 的 `frontend-contract (Node)` job）。报样式里没走设计变量的颜色、离色板太远的颜色、新界面脚本里写死的颜色、说明文字的写法（一条一句、末尾不加句号）。还查新界面的样式表（`PAGE_CSS` 名单）里有没有自带滚动条的样式：选择器里的 `::-webkit-scrollbar`（含 `-thumb`、`-track` 这些）、`scrollbar-color`、`scrollbar-width` 除 `none` 以外的取值、`scrollbar-gutter`；滚动条由样式库的浮动滚动条统一画（`data-nk-scrollbar="float"`，加载了样式库的页面自动生效），藏掉自带的写 `scrollbar-width: none` 不算。这一条**算错**（`SCROLLBAR_RULE_STRICT` 是 `true`；铺开期间是只报数）。例外登记在脚本顶部的 `SCROLLBAR_EXCEPTIONS`，写明文件、匹配的声明、处数（`count`）和原因，命中的前 `count` 处列在「留意」里，多出来的照样报错（所以在登记过的文件里新写一处也拦得住；同一份文件里删一处旧的、同时加一处新的查不出来，要靠评审看改动），处数变少时「留意」里会提醒把 `count` 改小：一类是聊天窗 `chat.html` 也加载的样式（那一页整页标了 `native`，自带滚动条的样子在那里仍然生效）；另一类是铺开时没去改的存量，在浮动滚动条范围里已经不起作用，改到那一页时顺手删掉并从名单去掉，名单只减不加。滚动条的浏览器检查（不藏滚动条的浏览器里内容放得下、放不下来回切，版面不动）不在这里：主程序的在 `tests/frontend/test_neko_ui_float_scrollbar.py`（随 `cat-basic-interactions-browser` 任务），控制台的在 `frontend/plugin-manager/src/e2e/plugin-detail-layout.e2e.ts`「浮动滚动条」一组（随 `plugin-manager-e2e` 任务）；照总纲 5.3 的口径，这两个浏览器任务合入 `main` 后才跑，PR 上由作者本地跑过、结果写进 PR 说明。设置窗口的三个分区文件（`avatar-ui-menu.js`、`-app.js`、`-hotkeys.js`）和 `neko-avatar-menu-app.css` 都在名单里；「桌面」「快捷键」「关于」的说明按文案文件里那三组下面名字以 `Hint` 结尾的键查（它们的键是拼出来的，源码里搜不全）。加 `--page` 再到真页面上查（本地验证，日间、夜间各一遍，约 4 分钟；`--theme=dark` 只查夜间）：滚动提示有没有自己撑出溢出、有没有只藏了几像素就出下三角、面板有没有被压矮；夜间把圆钮栏、每个面板、每个子窗、设置窗口每个分区、喵宇宙面板里所有元素的颜色读一遍，出现天蓝（另一个主题的主色）就报，并强制成键盘聚焦的样子查焦点框的颜色；日夜都把每个面板里每一处文字的字体、字号、字重读一遍，不是样式库那几款字体、字号不在七档里、字重超过 500 的都报。有问题时退出码是 1。
- **`node tools/palette-check.cjs`**：配色的登记表在 `static/theme-manager.js`（`window.nekoTheme.palettes`）。**本地提交前运行，合入 `main` 后随 `remote-voice-chromium` job 自动检查（不在 PR CI 运行）**；支持通过 `NEKO_TEST_PLAYWRIGHT_MODULE` 指定 Playwright 路径，无系统 Chrome 或在 CI 环境下自动回退到 Playwright 自带 Chromium。对登记的每一套（含未启用的）开一张只有样式库的空白页，用产品的接口换到那一套，在真的玻璃和卡片里读出变量算出来的颜色，检查：规范 2.3 节列的变量都有值、颜色变量确实是颜色；正文和说明文字对各自的底不低于 4.5，图标、勾选格里的记号、控件的边不低于 3，点亮上的字不低于 4.5；不是默认配色的那几套确实盖了变量。晴窗点亮上的白字和勾选格里的白猫爪登记为已知例外（规范 5.2），只打印数值、不算不及格。几秒钟跑完，不用后端。有不及格的退出码是 1；加 `-v` 把每一项的数字都打出来。加一套配色的步骤在规范 2.5 节，这个工具是其中的第五步。
- **`node tools/icon-sheet.cjs`**（`--check` 只量不出图；可以带输出路径 `<输出.png>` 和逗号分开的名字 `mic,cat`）：图标登记表（`static/avatar/avatar-ui-icons.js`）的样张和居中检查。改了、加了图标，提交前跑一遍。不用后端：开一张空白页，把样式库（`neko-ui.css`、`neko-avatar-menu.css`）和登记表脚本原样内联进去，用 `NekoIcons.create(名字)` 和 `create(名字, { entry: true })` 出图，量到的就是产品里的样子。每个图标单独按 10 倍画在透明底上，透明度超过一成的像素的外接框算墨迹，细线层和剪纸层各量各的；剪纸层在「停用」的样子下量（叠影藏掉、主体回到正中，只剩主体加点睛），量之前确认叠影确实藏了。两条规矩：外接框中心离格心 (12,12) 横竖都不超过 0.5 格；墨迹在安全区 2.5 到 21.5 以内。有意不居中的（窗口拖柄 `resize`、`volume-low`、`win-min`）登记在脚本顶上的 `OFF_CENTER_OK`，写明理由，只免居中那一条。`--check` 打印超标的，有超标退出码 1，没跑完是 2。不带 `--check` 时出一张样张（左半晴窗、右半星辉，每格是放大图加格心十字、安全区框、量到的墨迹框和偏差；入口图标再按实际大小放进圆钮，平时、亮起、停用三种），量到的数另存一份同名的 `.json`；不给输出路径时写到系统临时目录，路径会打印出来。170 个图标量一遍几秒钟。
- **`node tools/align-check.cjs`**（默认只查简体中文，`all` 查八种语言，`-v` 把每一行量到的数打出来，`--pages` 清点还没按新规范改写的独立页面、只报数）：同一行里并排的东西高低齐不齐。量的是字的基线和墨迹，不是盒子：一行里两段字的基线最多差 1px；字旁边的图标、开关、滑块，中线离字的中线最多 0.75px（字大的时候放宽到字号的 6%）。看快捷面板、语音面板和三个子窗、设置窗口的九个分区、喵宇宙面板，一共 15 处。名字下面带说明的行不算一行；自己带框的按钮在它那一行里算一个控件。规矩和做法在规范 2.8 节。档位（`createTrack`）另看横着的两件事：每一档的名字对着自己的圆点居中（最多差 1px；两头的名字宽到只能贴着控件的边时不算），同一张卡里几行档位的最后一档圆点在同一列上。加 `--shell` 量桌面端才有的行（见下面「有壳的跑法」），看 13 处；输入框、音量条在那里也算控件。
- **`node tools/copy-check.cjs`**（默认只查简体中文，`all` 查八种语言）：名字下面那一行小字的两条规矩：只占一行；同一组里的说明要么都有要么都没有。逐个看语音面板、它的两个子窗、设置窗口八个分区（「角色」那一页只有入口卡片，不看），有问题退出码 1。句号的规矩（末尾不加、只写一句）不用开页面，在 `design-lint.cjs` 里查。加 `--shell` 查桌面端才有的行，看 14 处。
- **`node tools/scroll-flash.cjs`**（默认日间，`dark`、`both` 可选）：弹层打开的过程里不许闪滚动条。逐帧看快捷面板、语音面板和三个子窗、设置窗口九个分区和两次切分区、喵宇宙面板（打开的那一下；读得慢时转圈以后读完、换成内容的那一下）：哪个会滚动的容器在某一帧里内容超出、停稳以后却不超出，就报出来，退出码 1。量的是真正画到屏幕上的帧；量之前会把模型的重画和背景模糊停掉，让无头浏览器跑到每秒六十帧左右。退出码 2 是帧太少，重跑一次；「转圈以后读完」那一项会等到转圈没了、换内容播完再出结果，8 秒内等不到也是退出码 2（没看到要看的那一下，不能算没闪）。新加了弹层要加进脚本里的 `SURFACES`。加 `--shell` 看桌面端才有的：十一个分区、三次切分区、两次展开折叠组，一共 16 个。
- **`node tools/hover-ink.cjs light`**（或 `dark`；`-v` 把每一处量到的数都打出来）：悬停以后的字不能比平时更不显眼。和 `motion-audit.cjs` 一样打开测试角色的首页，看快捷面板、设置窗口八个分区和导航、喵宇宙面板、语音面板里能点的东西，真的把鼠标移上去；悬停前后颜色变了的字，从截图里取它身后的底色，量字和底的差别：用 CIELAB 色差（亮度和鲜艳程度一起算）比平时和悬停，悬停后小了 2 以上就报；平时够 4.5、悬停后对比度不到 4.5 也报，退出码 1；页面没打开（后端没起）是退出码 2。不只比对比度，是因为星辉里悬停变金的字亮度比平时近白的字低，对比度反而小一点。悬停时身后垫了一层底的（按钮）只查 4.5 的底线。晴窗有两种已知例外，只打印数、不算不及格：点亮上的白字（规范 5.2；只认字是点亮上的字色、身后的底确实在点亮渐变上的）；晴空玻璃以外的底上（冰晶、卡片，以及没套玻璃的地方）平时是正文深蓝（所在底的 `--nk-ink` 就是 `--nk-ink-ice`；晴空玻璃上的正文 `--nk-ink-sky` 不算）、悬停换成主色的字（`--nk-hover-ink` 而且就是 `--nk-primary-ink-base`，颜色也正是 `#215f97`，负责人 12-10 看过实测定的；悬停色或主色字本身以后改成别的颜色就不再放过，要重新看图再定）的行，色差会比平时小一截，只豁免这一条，4.5 的底线照常判。悬停时变色的字统一用 `--nk-hover-ink`（`neko-ui.css` 主题变量那一节，晴窗、星辉都设了）。日夜各一两分钟。
- **`node tools/motion-audit.cjs light`**（或 `dark`；第二个参数 `surfaces` 只查弹层、`press` 只查悬停和按下，不写就是全查）：和 `probe.cjs` 一样打开测试角色的首页，不建聊天连接、不改真实设置。它做两件事：
  - 逐帧记录每个弹层（圆钮栏、锁、快捷面板、设置窗口、语音面板和子窗、喵能力小面板、通话小钮）弹出和收起时的透明度、位置和正在跑的动画，报「有过渡」还是「瞬间」。
  - 把每个范围里能点的东西各挑一个，真的把鼠标移上去、再用调试协议强制「按下」状态（不会真的点下去），比较样式和画面，报「悬停没反应」「按下没反应」。

  全查一遍大约四分钟。新加了弹层或面板，在脚本的 `auditSurfaces` 和主流程里各加一段。
- **`tools/plan-selfcheck.json`**：一套固定画面（圆钮栏平时、悬停、通话中、锁上、快捷面板、语音面板和三个子窗、设置窗口四处（对话、隐私、进阶下半截的字幕卡、桌面）、喵宇宙面板三种状态），日间、夜间各 16 张；另有一组有壳的：桌面分区收着的样子、展开「开屏动画」、展开「改了要重启」、它里面的「自定义服务地址」和底下的按钮、快捷键上下两屏、关于、形象里的三项形态、喵宇宙里登录后的账号、她不在桌面上时的形象，日间、夜间各 10 张。用 `node tools/probe.cjs <输出目录> tools/plan-selfcheck.json` 拍出来，对着规范第五节的清单看。新加了面板或状态要加进这里。

## 有壳的跑法（`--shell`）

桌面端的设置是壳的一个独立窗口，里面比浏览器多出「快捷键」「关于」两个分区、「桌面」分区的大部分内容，和她的设置各分区里存在壳里的那些行。测试页没有壳，这些行不带开关是建不出来、量不到的。

`align-check.cjs`、`copy-check.cjs`、`scroll-flash.cjs` 加上 `--shell`（可以和语言、主题一起写，比如 `node tools/align-check.cjs all --shell`），`probe.cjs` 的计划里某一项写 `"shell": true`，就会在测试页加载完以后注入一个假的桌面壳（`tests/frontend/settings_fake_shell.js`：内存里一份像真的快照，改设置只改这份快照），再按独立设置窗口的建法打开设置（`openSettings` 的管理器传 `null`）。量的是和桌面端同一套行；窗口本身「整页铺满」的装法不在这里量。

- 不带开关的跑法管浏览器里和她页面里的样子，带开关的管桌面端多出来的，两种都要跑。
- 计划里可以写 `"shell": { "snapshot": { … } }` 在假壳默认的快照上改几项（比如 `{ "platform": "linux" }`）；一步里用 `window.__nekoFakeShell.patchSnapshot({ … }).pushChange()` 中途换状态（她不在桌面上、已登录、换了开屏素材）。假壳有哪些接口写在它的文件头里。
- 折叠组默认是收着的，里面的行要先点开才量得到；三个检查各自有一处是「展开以后」的。新加了折叠组、新加了只在某种状态下才有的行，要加进各脚本的 `SHELL_SURFACES`。
- 行很多的面板打印出来的结果会超过 `probe.cjs` 默认的 4000 个字符：那一步写 `"printLimit": 数字` 放宽。

## 截图脚本

| 脚本 | 用途 | 例子 |
|---|---|---|
| `capture.cjs` | 全部页面各拍一张（日间、夜间） | `node capture.cjs <输出目录> both` |
| `states.cjs` | 按计划文件点开某些状态再拍 | `node states.cjs <输出目录> plan-api.json light,dark` |
| `probe.cjs` | 在真实首页上看新界面，不建聊天连接、不改真实设置：WebSocket 全部拦住，非 GET 的接口在本地应答。计划文件的写法和 `states.cjs` 一样，另外支持 `locale`、`localStorage`、`theme`。`/test` 是测试角色；`/` 是真实角色，截图会带角色名 | `node probe.cjs <输出目录> plan-avatar-menu.json` |
| `mockshot.cjs` | 给任意本地 HTML 截图 | `node mockshot.cjs <输出目录> <html 路径> 1600x900 "<截图名>=<地址参数>"` |
| `sheet.cjs` | 把多张截图拼成总览图 | `node sheet.cjs <截图目录> <输出目录> "--light\.png$" light 2 6` |
| `cutout.cjs` | 抠出角色的透明底图片 | `node cutout.cjs <输出目录>` |

几件要注意的事：

- `ls-seed.json` 里是预先写进浏览器本地存储的键，用来关掉各页的新手教程。想拍教程就在计划里写 `"tour": true`。
- **不要用全新的浏览器环境打开首页去拍首次启动引导。** 引导过程会临时改动喵能力设置，中途关掉页面不会还原。
- 首页类路由（`/`、`/web_chat_compact`、`/<角色名>`）会建立真实的聊天连接并触发模型调用，同一时间只开一个。
- 要拍「Live2D 角色 + 紧凑聊天条」，在计划里写 `"url": "/<角色名>", "injectCompact": true`。
- 界面语言跟浏览器语言走，脚本里固定成了 `zh-CN`；也可以在地址后面加 `?lang=zh-CN`。
- 脚本不会点保存、删除这类按钮。写新计划时也不要点。

## 独立页本地合同测试与反平铺自检

独立窗口页面（`/theater`、`/voice_identity`、`/voice_clone`、`/cloudsave_manager` 等共用 `static/css/neko-page.css` 的页面）除了把样式表加进 `design-lint.cjs` 的 `PAGE_CSS` 名单（随 PR CI 自动检查）外，还配有**本地 Playwright 合同测试** `tests/frontend/test_standalone_pages_stellar.py`（**注意：该测试不随 PR CI 自动运行，改完独立页提交前必须在本地执行**）：

```bash
uv run pytest tests/frontend/test_standalone_pages_stellar.py
```

这份测试不需要预先起真后端（测试内通过本地 mock 路由加载真实模板与静态资源），自动验证：

- **三套配色一致**：晴窗（日间不出现金色）、星辉（夜间不出现天蓝）下的字体与色板扫描，以及黑金配色标记与 `--nk-lit-a` 主题变量切换（全色板文字对比度由上方 `palette-check.cjs` 验证）。
- **反平铺结构红线（规范 2.10）**：
  - 首屏先见主角（如云存档顶部状态概览默认折叠 `details.open === false`、无重名冲突时隐藏重名提醒条、高度受控，且 `我的角色` 列表出现在视口上半区）；
  - 单栏舞台收宽且中英混排标题字距不拉散（如声纹页舞台宽度 `<= 720px`、`Owner 声纹` 字距受控、已录入状态下主开关卡在 DOM 与视觉上均排在资源准备卡之前、首启弹窗底部详细说明默认收起）；
  - 工作台双栏与窄屏不塌（如声音克隆 `1180px` 默认双栏且主提交按钮在首屏可见、`420px` 窄屏服务商与导入按钮保持同行、`760px` 单栏下拉不被下方卡片遮挡）；
  - 破坏性按钮退到行尾、长无空格标题正常换行、通用弹窗保留 Theme Studio 变量覆盖与最顶层层级。

以后每迁移一个独立页面，都在 `design-lint.cjs` 登记样式表，并把该页的反平铺结构断言补进 `tests/frontend/test_standalone_pages_stellar.py` 并在本地跑通。

## 动效与过渡实现参考

规范 3.6 只讲设计意图，具体的 CSS / JS 实现模式与避坑集中记在这里：

- **`NekoUI.playLeave(el, onDone, options)`**：仅响应当前退场动画对应的 `animationName` 结束或取消事件（不会被入场动画被顶掉时的 `animationcancel` 提前触发），并返回可取消句柄 `{ cancel(), done }`（完全兼容只传 `onDone` 的旧写法）。调用 `cancel()` 会清理定时器与监听、移除离场类、跳过 `onDone` 回调并使 `done` Promise resolve 为 `false`（正常结束执行回调并 resolve 为 `true`）；对同一元素重复调用会自动取消前一个句柄。若面板在退场播完前被重新展开，调用 `handle.cancel()` 即可避免旧退场回调把已重新展开的面板再次隐藏或残留透明不可点状态。
- **`allow-discrete` 与 `@starting-style` 双程显隐**：
  - 原生 `<dialog>` 做关闭过渡时，`flex-direction: column` 等内部布局属性必须写在基础选择器而不是 `[open]` 内，否则关闭瞬间 `[open]` 移除而 `display: flex` 仍在过渡期，会导致弹窗退回横向 `row`、内部按钮被拉伸爆版。
  - 靠 `[hidden]`、`:empty` 或内联 `style.display = 'none'` 显隐的区块，配齐 `@starting-style` + 尺寸/透明度双程过渡 + 非对称 `overflow`（收起 `0s allow-discrete`，展开 `0s var(--nk-t-base) allow-discrete`），并**仅在隐藏态挂 `display ... allow-discrete`**（不要写在展开态，以免拖慢响应式断点切换）。
  - ⚠️ **列向 Flex / Grid 子项配 `overflow: clip` 必加 `min-block-size: 0`**：当上述可折叠区块位于 `display: flex; flex-direction: column` 或 `display: grid` 容器内时，子项默认拥有 `min-block-size: auto`；与 `overflow: hidden` 不同，`overflow: clip` 不会建立滚动容器、不会把 `min-block-size: auto` 清零，导致整个过渡期高度卡在内容固有高度，直到首/尾帧 `display: none` 切换时瞬间跳变。务必给参与 `block-size: auto ↔ 0` 折叠的 Flex/Grid 子项显式写 `min-block-size: 0`（若带顶部/底部细线也把 `border-*-width` 纳入过渡）；但**不要**给首次加载即应常驻展示的顶层主卡盲目叠加 `min-block-size: 0` + `@starting-style { block-size: 0 }`，以免首帧被压成 `0px`。
  - 展开新区块并移动无障碍焦点时必须传 `focus({ preventScroll: true })`，避免高度过渡中途把页面拽出视口。
- **`interpolate-size: allow-keywords` 作用域**：为 `<details>` 和 `[hidden]` 区块的 `block-size: 0 <-> auto` 过渡提供支持，作用域收窄至 `body.nk-standalone-page, .nk details`（不挂在 `:root`），避免泄漏影响到未迁移的首页与聊天窗。
- **`NekoUI.smoothInlineSize(btn, mutate)`**：按钮文案随状态切换导致宽度变化时，通过 WAAPI 做平滑宽度补间，并内置 `durationMs + 120ms` 超时兜底计时器（即使动画被取消或 `onfinish` / `oncancel` 未触发，也会保证恢复 `overflow`、`boxSizing` 与 `width`，防止永久裁掉按钮右上角的星角）。
- **`NekoUI.beginSwapLeave` / `smoothSwap` / `revealSwap` / `leaveGhost`**：
  - 列表刷新与主从详情切换用 `beginSwapLeave(target)` 先让旧内容淡出并置 `inert`（与网络请求并行，保持容器高度不瞬塌、按钮不在手下挪位），数据就绪后用 `smoothSwap(container, mutate, options)` 同步改 DOM 并补间父子容器高度，再用 `revealSwap(target)` 播双主题 `.nk-swap-enter`（晴窗轻浮漫入、星辉零位移叠 `nk-ignite`；分页追加只对新增行入场，后台静默刷新不重播）。
  - 旧代码需同步摘除节点时先调 `NekoUI.leaveGhost(el)` 在原地留替身淡出，同时剥离业务查询类名并在新实例打开前清理旧替身。
- **`NekoUI.waitFlash(btn, options)` 与弹窗节奏**：默认读取计算值 `--nk-t-base`（晴窗 360ms、星辉 150ms，回退 360ms）作为上限，支持 `{ maxMs }` 或数字参数；`static/common_dialogs.js` 只在弹窗是晴窗 / 星辉样子的页面（独立页 `body.nk-standalone-page`、首页和聊天窗 `body.nk-dialogs`）的多按钮确认弹窗关闭前等待；单按钮提示框（`showAlert`）、危险按钮和 `body` 上没有这两个类的页面不等待、不点亮，`prefers-reduced-motion` 下立即返回。

## 假数据

`probe.cjs` 的计划里可以给 GET 接口配假数据：在某一项里写 `"mock": { "/api/community/visit-hub": { … } }`，页面请求这个地址时直接拿到假数据。用来拍真后端给不出来的状态（喵宇宙登录后有好友）。`plan-selfcheck.json` 里有现成的一份，`design-lint.cjs` 和 `motion-audit.cjs` 也读它。
