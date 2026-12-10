---
name: 🎨 UI 设计规范
description: Project N.E.K.O.「晴窗与星辉」界面改动的入口：设计总纲在哪、每件事读总纲哪一节、改总纲要批准、踩过的坑、总纲里没写的实现提示和提交前自检命令。改造或新建任何前端页面、弹窗、独立窗口（含反平铺信息架构），或评审界面 PR 前必读。
---

# 🎨 UI 设计规范（晴窗与星辉 + 反平铺）

Project N.E.K.O. 的权威界面规范是仓库文档 [`docs/design/ui-overhaul/00-design-language.md`](../../../docs/design/ui-overhaul/00-design-language.md)（**晴窗与星辉**设计语言，样式库 `static/css/neko-ui.css`、独立页壳 `static/css/neko-page.css`）。

> 旧版 V1.0 的「胶囊 50px + 20 层 text-shadow 描边 + 写死品牌蓝」规范已过时，**不要再套用**。

**总纲不能顺手改。** 要改 `00-design-language.md`，在 PR 描述里写明改了哪几节、为什么改，等项目负责人看过后由他给 PR 打 `design-language-approved` 标签；在那之前 CI 的「Design spec change needs owner approval label」一直是红的（这个检查只对目标分支是 `main` 的 PR 运行）。检查只看 PR 上现在有没有这个标签：标签打上以后再改总纲，它不会重新变红，要在 PR 里说明又改了什么，请项目负责人再看。代理不许自己建或者打这个标签。流程见贡献文档「界面改动」一页（`docs/contributing/ui-changes.md`）。

动手前先看 [界面 PR 里踩过的坑](references/pr-pitfalls.md)：界面 PR 和体验稿里实际出过的问题，从 #4619、#4629 记起（#4629 把 #4619 的坑又踩了一遍），后来补了插件管理页、任务悬浮窗体验稿等处出的问题。评审别人的界面 PR 照 [界面 PR 怎么评审](references/reviewing-ui-prs.md) 做。

规矩只在总纲里有一份，这里不抄条文：第一节告诉你每件事去读总纲哪一节，第二、三节只放总纲里没有的实现提示和自检命令。这里的说法和总纲对不上时，以总纲为准，并把这里改掉。

## 一、每件事读总纲哪一节

改旧页、做新页从哪一步开始，见总纲 4.1 第 1 步和 2.10 开头。

| 要做的事 | 总纲 |
|---|---|
| 页面信息架构（反平铺五条） | 2.10；做新界面的顺序 4.1 |
| 按钮选五种 `.nk-btn` 里的哪一种、禁用的主按钮、按钮的样子 | 4.2 `createButton` 及其末段、3.6 第一条、文末「设计决定」 |
| 现成控件和零件：`.nk-groupcard` + `.nk-kv`、`.nk-status-dot`、窗口控制钮 | 4.2 |
| 星和猫爪两种记号 | 4.2「记号的含义」、3.3、文末「设计决定」 |
| 点亮那一下的动效、`neko-ui.js` 的全局点击委托、只在独立页生效的行为 | 3.1、3.4 第 3 条、4.2「全局点击动效委托」那一条；`waitFlash` 见 3.6 |
| 悬停和按下 | 3.1 的「悬停」「按下」两行 |
| 待办引导 `.nk-nudge` | 3.5、4.2 `.nk-nudge` |
| 出现和收起：`waitFlash` 节拍、双程过渡、焦点、下拉菜单的方向、列表切换、慢接口 | 3.6 |
| 主题和配色变量，日夜各用哪些颜色 | 1.1、2.2、2.5 |
| 玻璃层级 | 2.1 第 5 条、2.4 |
| 字体、字号、字重、字距 | 2.6 |
| 文案 | 2.9 |
| 提交前清单：各项检查、浏览器实测、桌面端实测 | 5.3 |

反平铺的实改范式和 CSS 写法见 [反平铺排版实战手册](references/anti-flat-layout.md)。

## 二、总纲里没写的实现提示

**按钮和控件**

- 迁移的页面除了 `neko-ui.css`，还要加载 `static/neko-ui.js`：主按钮、分段选中那一下的点亮动效靠它的全局点击委托。
- 页面 CSS 不要在按钮上写高权重的 `animation:` 规则，会把 `.is-just-lit` 那一下压掉。
- 星和猫爪的形状用样式库的 `--nk-star-mask`、`--nk-paw-mask`，不手画。
- 分段切换直接挂 `.nk-seg`。
- 总纲 4.2 说的「窗口最上面标题那一条」，在独立页是 `.nk-page-header`，在设置窗口是 `.nk-titlebar`。独立页右上角的窗口控制钮由 `neko-page.css` 统一画，页面里不另写；双栏独立窗口（如插件管理页 `AppLayout`）对齐 `static/css/neko-avatar-menu.css` 的 `.nk-set .nk-titlebar`（`54px` 高、`calc(var(--nk-fs-lg) * 1.2)` 标题、`20×20px` 星标、右上角统一幽灵 `.nk-winbtn` `30×30px` / `gap: 6px`），改了公共壳层必须全量重拍预览截图（详见 `references/pr-pitfalls.md` 末节）。
- 按钮分工在已迁移页面里的例子：浅底给列表每一行都有的「试听」「上传」；次按钮给「更多剧本」「导入剧本」「加载更多」「手动填写 ID」「使用说明」「麦克风设置」和列表卡片里的「刷新」。
- JS 动态生成的行内按钮和二级弹窗最容易漏接 `.nk-btn` 和收起过渡，逐个点开查。

**文案和读屏**

- 按 2.10 第 4 条去掉重复的提示时，读屏用的那一份（比如按钮 `aria-describedby` 指向的文字）保留，只在视觉上藏掉。
- 折叠区里写用户真想知道的：工作原理、怎么做更容易成功、出错了怎么办。不堆给开发者看的部署说明和免责话术（必要的隐私说明留一句）；写完站在普通用户的角度读一遍。

**弹窗、层叠和动画**

- 改 `.modal-overlay` / `.modal-dialog` 的样式时，保留 Theme Studio 的 `--nts-overlay-bg`、`--nts-modal-radius`、`--nts-modal-bg`、`--nts-modal-text` 优先、回退到 `--nk-*` 的写法；不要覆写 `.modal-overlay` 顶层的 `z-index`，否则会被 driver.js 的新手引导层遮住。
- 带自定义下拉菜单的卡片做进场动画用 `animation-fill-mode: backwards`，不用 `both` / `forwards`：残留的 `transform` 会建一层层叠上下文，把菜单压在下面的卡片底下（见反平铺手册第二节第 4 条）。
- 全屏遮罩只淡入，不做 `nk-rise` 位移（顶上会露一条缝）；位移只给里面的卡片。
- 展开收起要有过渡、从哪出发、收起回到哪、点亮后等多久，总纲 3.6 写了；但同一个东西自己连续地变形、换位置（包括时长怎么取），悬停弹层（一排东西共用一个气泡），操作后内容挪到没动的鼠标底下，深色玻璃直接浮在桌面上时怎么出现和收起，这些总纲还没有写。做之前先看 [界面 PR 里踩过的坑](references/pr-pitfalls.md)「动效」「交互时序」两节里，末尾注明「这一条总纲里还没有」的那几条。
- 双程显隐的写法、列向 Flex / Grid 里折叠要补 `min-block-size: 0`、`<dialog>` 关闭时布局属性写在哪、`playLeave` 的可取消句柄、`waitFlash` 的参数，都在 [检查与截图工具说明](../../../docs/design/ui-overhaul/tools/README.md)「动效与过渡实现参考」。

**字**

- 等宽的 ID、路径把字距归零（`letter-spacing: 0`）。
- 自定义滑块和控件补 `@media (forced-colors: active)` 规则（Windows 高对比度模式）。

## 三、提交前自检

要跑哪些、哪些进了 PR CI、哪些只在本地跑，见总纲 5.3 第 7 条；每个工具的用法在 [检查与截图工具说明](../../../docs/design/ui-overhaul/tools/README.md)。最常用的三条命令：

```bash
node docs/design/ui-overhaul/tools/design-lint.cjs
# worktree 里没有 frontend/plugin-manager/node_modules：用 NEKO_TEST_PLAYWRIGHT_MODULE 指向主检出里那份 playwright
node docs/design/ui-overhaul/tools/palette-check.cjs
uv run pytest tests/frontend/test_standalone_pages_stellar.py
```

最后这份合同测试测了什么，见工具说明「独立页本地合同测试与反平铺自检」和反平铺手册第三节；除了那里列的，它还测独立页 `waitFlash` 的节拍、非独立页不受影响，以及慢接口时详情区不留白。

其余检查的跑法见工具说明。真页面上怎么点、怎么对比前后，见 [界面 PR 怎么评审](references/reviewing-ui-prs.md)。

## 参考文档

- 📘 [晴窗与星辉完整设计语言](../../../docs/design/ui-overhaul/00-design-language.md) — 哲学、全套变量、动效与自查清单
- 🧰 [检查与截图工具说明](../../../docs/design/ui-overhaul/tools/README.md) — `design-lint`、`palette-check`、`align-check`、`probe` 等用法
- 📐 [反平铺排版实战手册](references/anti-flat-layout.md) — 反模式对照、零 JS 渐进披露写法与四页改造复盘
- ✒️ [极简手绘细线稿（星图线描）纹样方案与提示词](references/fine-line-motifs.md) — **插件卡片星辉（夜间）默认层**：三档手绘线宽、内置实体语义映射、纯 CSS 双态切换公式与可复用 AI 提示词模板
- ✂️ [双色剪纸（瓷感纸雕）纹样生成方案与提示词](references/duotone-papercut-motifs.md) — **插件卡片晴窗（日间）默认层**：双主题零硬编码色槽、140×120 `<mask>` 纸雕工艺、CRC-32 无破坏扩容与可复用 AI 提示词模板（与夜间细线 30 组 1:1 联动）
- 🧯 [界面 PR 里踩过的坑](references/pr-pitfalls.md) — 界面 PR 和体验稿里实际出过的问题：现象、对应总纲哪一节、正确做法
- 🔍 [界面 PR 怎么评审](references/reviewing-ui-prs.md) — 跑起来看、前后对比图、撤掉修复看测试、查 CI 是否真跑、守卫管不到的地方
- 🗄️ [历史 V1.0 规范（已过时，仅作老代码考古）](references/design-system.md)
