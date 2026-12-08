# 灵犀计划 · N.E.K.O 主题工坊

一个完全运行在 N.E.K.O 插件进程里的主题编辑器。它保留原主题工坊的变量编辑、51 套预设、壁纸取色、高级材质、WCAG 审计、AI 提示词、时间表、主题库与备份能力，并把结果导出为 N.E.K.O 主线原生 v2 主题包。

## 安全边界

本插件**不修改 N.E.K.O 宿主、不向主站注入脚本、不伪造 Origin/CSRF、不直接写宿主主题目录**。静态面板通过 HostedSurfaceFrame 的消息桥调用插件 entry；用户主题、排程、壁纸、预设与备份只写入 `data_path()`。因此插件不再声明 `system.fs:write`，静态扫描把数据目录写入列为 possible-only 调用点。

## 应用、导出与原生激活

这几件事必须分开理解：

- **应用 / 重置 / 导入**：先把调色板保存到插件数据目录。宿主提供官方 `ctx.theme_packages` SDK 时，插件随后调用 `install_and_activate`，并把真实的 `activated` 结果与失败原因返回面板；SDK 不可用时返回 `sdk_unavailable`，不会伪装成已激活。
- **导出 / 生成原生包**：只生成并下载 `.neko-theme`，不安装、不激活。`export_theme`、`build_theme_package` 与 `export_theme_archive` 都属于这一路径。
- **旧宿主或 SDK 不可用**：下载主题包后，点“打开原生主题包设置”，在主站原生主题包页面手动导入并激活。一次下载不等于已经安装或启用。

`get_native_status` 会报告当前宿主处于 `sdk-install-activate` 还是 `native-package-import` 模式，以及设置页地址和可执行能力。

## 排程与兼容入口

- **自动换主题排程只改插件草稿**：到点后更新插件保存的调色板（`theme.json`），不会安装原生包，也不会切换宿主当前正在使用的主题。需要宿主换主题时，仍由用户在主站主题包页面导入并激活。
- **`restore_theme_patch` / `detach_theme` 只检查环境**：这两个历史入口名保留兼容，但当前实现只返回原生导入环境与手动操作指引；`restore_theme_patch` 不负责重新安装或激活原生主题，`detach_theme` 也不负责卸载或停用原生主题。实际卸载/激活请在主站主题包页面完成。
- **`repair_app` 同样只做环境检查**：不再修改宿主文件。

## 导出格式与导入兼容

| 格式 | 内容 | 用途与兼容入口 |
| --- | --- | --- |
| `.neko-theme` | 原生 v2 ZIP：`manifest.json`（`format_version = 2`）、`assets/neko/ui/*.json`、`images/*` | 交给主线 `services.theme_packages.parse_package` 解析；主站原生主题包页面导入，也可由 `import_theme` 导入 |
| 主题分享 ZIP | `theme.json` + `images/` | `import_theme_archive` 导入主题仓库，`export_theme_archive` 导出 |
| 主题 JSON | 纯文本调色板 | `import_theme` / `theme_json`；引用背景图的变量会被摘掉，因为图片无法放进纯文本 |
| 主题库备份 ZIP | `themes/*.json` + `images/` + `manifest.json` | `import_library` 恢复；只新增，不覆盖现有主题 |

`import_theme` 接受调色板 JSON 文本或原生 v2 ZIP 的 base64，校验后整体应用，非法条目会被丢弃。导入分享包或主题库备份不会覆盖同名条目。所有 ZIP 导入都会检查路径穿越、脚本/样式表、外链、条目数量与解压大小；背景图使用相对路径引用。

## 功能

- 101 个主题变量、亮暗双模式、搜索、只看改动、撤销/重做、分组还原
- 51 套内置配色、主题库、收藏/标签/随机、悬停预演、分享与整库备份
- PNG/JPEG/WebP/GIF 壁纸上传、Canvas2D 取色、fit/position/repeat/brightness
- 10 个高级材质导航、90 个参数、5 类组件覆盖、4 档质量、7 套预设
- 11 组 WCAG 对比度审计与自动修正建议
- 工作日/周末四时段自动换主题配置（仅更新插件草稿）
- 外部 AI 提示词生成与 JSON 回导
- 原生 v2 主题包导入/导出、哈希与路径安全校验
- 可选 WebGL2 实时折射预览；不支持时自动回退 CSS 预览

## 使用

1. 在 N.E.K.O 插件面板打开“主题工坊”。
2. 编辑变量、材质或选择预设，使用实时预览与可读性审计。
3. 点击“应用 / 导出”；支持官方 SDK 的宿主会尝试安装并激活，结果以面板回传状态为准。
4. SDK 不可用或需要手动管理时，下载后点“打开原生主题包设置”，在原生窗口导入并激活。

## 本地化范围

`[plugin.i18n]` 与 `locales/zh-CN.json`、`locales/en.json` 提供插件入口名称/描述、全部 action 的名称/描述、权限原因，以及面板壳和常用按钮文案。宿主渲染的入口元数据与面板标题可使用这些资源。

当前 `static/index.html` 与 `static/app.js` 尚未全面接入本地化：变量编辑器主体、材质表单、主题库与大部分动态提示仍为中文。本次新增资源是入口元数据与面板壳/常用按钮的翻译基础，不表示静态面板已经全面英文化。

## 交付与发布

本仓库是插件的独立源码与发布仓库，插件包不依赖主线 PR。主线 [PR #4617](https://github.com/Project-N-E-K-O/N.E.K.O/pull/4617) 仅保留为可选的内置插件集成参考，当前为草稿状态。

GitHub Release 提供 `.neko-plugin` 安装包与校验和。首次发布到 N.E.K.O 插件市场前，需要先在市场上传页提交本仓库并通过首次审核；审核通过后才能使用 `neko-plugin publish neko_theme_studio` 发布后续版本。

## 开发验证

在本仓库根目录可运行独立测试与静态检查：

```bash
python3 -m pytest
uvx ruff==0.15.6 check .
```

如需完整的宿主插件契约检查，在 N.E.K.O 仓库根目录运行：

```bash
python3 -m pytest -q plugin/plugins/neko_theme_studio/tests
uv run neko-plugin check neko_theme_studio
uv run neko-plugin lint neko_theme_studio
uv run neko-plugin sync neko_theme_studio --clean
uv run neko-plugin precheck neko_theme_studio
uv run neko-plugin build neko_theme_studio
```

测试包含原生包与主线 `services.theme_packages.parse_package` 的契约验证、light/dark/glass/images/effects 解析、roundtrip、图片内容扩展名、状态目录与无 host import 检查。修改 `plugin.toml` 后需重新生成 `plugin.meta.json`；在其他代理仍在修改源文件时不要提前生成。

## 已知边界

- 原生包只承载主线支持的静态变量与有限玻璃效果；未映射的 `--nts-mt-*` 高级材质参数无法靠原生包实现，需要未来宿主 effect 编译器。
- 自动换主题只更新插件内草稿，不安装原生包，也不切换宿主当前主题。
- 旧插件的 loader 修复、注入式一键应用和跨窗口脚本同步不再提供；历史 `restore_theme_patch` / `detach_theme` 入口只保留环境检查与手动指引。
