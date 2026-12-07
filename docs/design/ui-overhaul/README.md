# N.E.K.O 的界面设计语言：晴窗与星辉

这个目录是 N.E.K.O 界面的设计语言：为什么长这样、有哪些规矩、怎么动、怎么照着做新界面、怎么自己查。日间的主题叫**晴窗**，夜间的叫**星辉**。

现在做成这套样子的是她身边的那一圈（圆钮、快捷面板、语音面板）和设置窗口，它们是模板；别的界面以后照这里改写。

## 从哪看起

主文件是 [00-design-language.md](00-design-language.md)，分五节：

- **哲学**：两个主题各是什么、光从哪来、界面上的四样东西。→ [第一节](00-design-language.md#一哲学)
- **规范**：七条规矩、变量、三套配色的数值、怎么加一套配色。→ [第二节](00-design-language.md#二规范)
- **动效**：晴窗是「漫」，星辉是「点」；每个时刻两边各做什么。→ [第三节](00-design-language.md#三动效)
- **模板**：做新界面的顺序、现成的控件和零件。→ [第四节](00-design-language.md#四模板)
- **自查**：每个检查查什么、怎么跑、及格线、提交前的清单。→ [第五节](00-design-language.md#五自查)

文末的「决定记录」写了哪件事是什么时候定的、原话是什么。

## 别的东西

- **体验页**：`docs/design/ui-overhaul/playground/index.html`。双击就能打开，不用起后端，不会动真实设置。两个主题、全部控件、面板、动效都在里面，能直接拖着调数值。
- **对照图**：[美术的晴窗稿上，每一块是哪一样](concepts/qingchuang-2026-12-07/zonggang-annotated.png)。
- **检查工具**：`docs/design/ui-overhaul/tools/`，用法见 [tools/README.md](tools/README.md) 和主文件第五节。
- **[01-ui-guideline.md](01-ui-guideline.md)**：更早的一份规范。字体、字号、间距、对齐、文案、图标这些它写得更细，照旧有效；和主文件冲突的地方以主文件为准（它开头列了哪几节过期了）。

## 代码在哪

- 变量和控件的样式：`static/css/neko-ui.css`；控件的工厂：`static/neko-ui.js`。
- 她身边的圆钮、各个小面板、设置窗口：`static/css/neko-avatar-menu.css`、`static/avatar/avatar-ui-menu.js`（「桌面」「关于」在 `avatar-ui-menu-app.js`，「快捷键」在 `avatar-ui-menu-hotkeys.js`）。
- 配色的登记和切换：`static/theme-manager.js`。
- 设置的读写：`static/app/app-settings-store.js`。
