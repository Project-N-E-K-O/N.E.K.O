# N.E.K.O 的界面设计语言：晴窗与星辉

这个目录是 N.E.K.O 界面的设计规范：为什么长这样、有哪些规矩、怎么动、怎么照着做新界面、怎么自查。日间的主题叫**晴窗**，夜间的叫**星辉**。

按这套规范做成的是她身边的一圈（圆钮、快捷面板、语音面板、喵宇宙面板）和设置窗口，它们是模板；其余界面迁移时按这里改写。

## 从哪看起

规范只有一份：[00-design-language.md](00-design-language.md)，分五节：

- **哲学**：两个主题各是什么、光从哪来、界面上的四样东西、在工具和游戏之间偏游戏。→ [第一节](00-design-language.md#一哲学)
- **规范**：七条规矩、变量和配色的数值、配色框架、字、间距和圆角、同一行里的对齐、文案。→ [第二节](00-design-language.md#二规范)
- **动效**：晴窗是「漫」，星辉是「点」；每个时刻两边各做什么，出现和收起的规矩。→ [第三节](00-design-language.md#三动效)
- **模板**：做新界面的顺序、现成的控件和零件、范本。→ [第四节](00-design-language.md#四模板)
- **自查**：每个检查查什么、怎么跑、及格线、已知的例外、提交前的清单。→ [第五节](00-design-language.md#五自查)

文末的「设计决定」列了定了什么、为什么。

## 改这份规范

改 `00-design-language.md` 要项目负责人批准。在 PR 描述里写明改了哪几节、为什么改；目标分支是 `main` 的 PR 一碰这个文件，CI 的检查「Design spec change needs owner approval label」就变红，等项目负责人看过、打上 `design-language-approved` 标签才变绿。提交者，包括 AI 代理，不许自己建或者打这个标签。流程见贡献文档的[界面改动](https://project-neko.online/zh-CN/contributing/ui-changes)（仓库里是 `docs/zh-CN/contributing/ui-changes.md`）。

别的文档只链到这份规范，不抄它的条文。

## 别的东西

- **体验页**：`docs/design/ui-overhaul/playground/index.html`。双击就能打开，不用起后端，不会动真实设置。两个主题、全部控件、面板、动效都在里面，能直接拖着调数值。
- **对照图**：[晴窗美术稿上，每一块是哪一样](concepts/qingchuang-2026-12-07/zonggang-annotated.png)。
- **检查和截图工具**：`docs/design/ui-overhaul/tools/`，用法见目录里的 `README.md` 和规范第五节。
- **界面 PR 踩过的坑、怎么评审**：`.agent/skills/ui-system-refactor/references/` 下的 `pr-pitfalls.md`、`reviewing-ui-prs.md`。
- **卡片背景纹样规范与可复用提示词**：`.agent/skills/ui-system-refactor/references/` 下的 `duotone-papercut-motifs.md`（双色剪纸纸雕，插件管理页**晴窗日间**默认层）与 `fine-line-motifs.md`（极简手绘细线稿，插件管理页**星辉夜间**默认层），两者通过 `--nk-refract-opacity` 纯 CSS 零分叉 1:1 联动，参考实现 `frontend/plugin-manager/src/components/plugin/PluginCardMotif.vue`、`pluginCardPaperCutMotifs.ts` 与 `pluginCardMotifs.ts`。

## 代码在哪

- 变量和控件的样式：`static/css/neko-ui.css`；控件的工厂：`static/neko-ui.js`。
- 她身边的圆钮、各个小面板、设置窗口：`static/css/neko-avatar-menu.css`、`static/avatar/avatar-ui-menu.js`（「桌面」「关于」在 `avatar-ui-menu-app.js`，「快捷键」在 `avatar-ui-menu-hotkeys.js`）。
- 配色的登记和切换：`static/theme-manager.js`。
- 设置的读写：`static/app/app-settings-store.js`。
