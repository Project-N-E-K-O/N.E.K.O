# N.E.K.O 主题工坊设计

## 目标

在不修改 N.E.K.O 宿主、不注入主站、不伪造主站 Origin/CSRF 的前提下，提供与原 `reference-theme` 主题工坊等价的编辑能力，并优先使用主线原生主题包格式。

插件负责“编辑、预览、保存草稿、导出”。宿主提供官方 `ctx.theme_packages` SDK 时，应用、重置与导入 entry 可在保存后调用 `install_and_activate`；导入、原子写入和 active 指针更新仍由宿主主题包服务执行，插件不直接写宿主 store。导出 entry 只返回主题包，不执行安装或激活。

## 架构

- `static/`：主题工坊单页 UI，沿用原预设、背景、材质、时间表与 WebGL 实时预览。
- `__init__.py`：仅使用 `plugin.sdk.plugin` 的异步 entry；用户主题、排程、素材与设置写入 `self.data_path()`，不写只读 `plugin_dir`，也不写宿主目录。
- `native_package.py`：生成主线原生 v2 ZIP（`manifest.json format_version=2`、`assets/neko/ui/*.json`、`images/`），并做路径、大小、引用与哈希校验。
- `plugin.toml`：显式声明 `[plugin.ui]` 静态面板（`static/index.html`、`context="dashboard"`、`action:call`），避免依赖隐式静态面板兼容入口。
- Hosted/static 面板通过 `neko-hosted-surface-request` 消息桥调用 entry；UI 不直接请求主站 `/api/theme-packages`。
- `[plugin.i18n]` 与 `locales/` 提供入口元数据、action 文案、权限原因和面板壳/常用按钮翻译；当前静态编辑器主体与动态提示仍为中文，全面前端多语言不在本次范围内。

## 应用与激活边界

- `apply_theme`、`reset_theme`、`import_theme` 与 `apply_saved_theme` 先保存插件调色板；存在 `ctx.theme_packages` 时尝试 `install_and_activate`，并如实返回 `activated`、`reason` 或 `activation_error`。
- `export_theme`、`build_theme_package`、`export_theme_archive` 与 `export_to_file` 只生成/返回文件，不安装、不激活。
- SDK 不可用时，用户需下载 `.neko-theme` 后在主站原生主题包页面手动导入并激活；下载成功不能等同于激活成功。
- 自动换主题排程只更新插件保存的调色板草稿，不调用原生包安装/激活，也不切换宿主当前主题。
- 历史 `restore_theme_patch` / `detach_theme` 入口只检查原生导入环境并返回手动指引，不负责重新安装/激活或卸载/停用原生主题；名称保留用于兼容。

## 导入与导出契约

- `.neko-theme` 是主线原生 v2 ZIP，包含 `manifest.json`、`assets/neko/ui/*.json` 与可选的 `images/*`。
- 主题分享包使用 `theme.json` + `images/`；主题库备份使用 `themes/*.json` + `images/` + `manifest.json`。
- 裸调色板 JSON 可导入，但无法携带图片；`theme_json` 会移除引用背景图的变量并报告图片数量。
- `import_theme` 接受 JSON 或原生 v2 ZIP base64；分享包与主题库备份通过各自 entry 导入。主题库恢复只新增，不覆盖现有条目。

## 数据与安全

- 用户主题、时间表、素材与设置只写 `self.data_path()`；因此不声明 `system.fs:write`。静态扫描的 possible-only 文件写入点由权限测试逐项固定，新增调用点会触发测试失败。
- 原生包拒绝脚本、样式表、外链、路径穿越、超大 ZIP 与过量解压条目。
- 图片使用相对路径引用；CSS 变量由主线 `services.theme_packages` 生成。
- 日志不记录 API key、令牌或用户主题正文。

## 验证

- 后端单测：状态持久化、原生包 schema、哈希、路径安全、导入兼容、异常回滚。
- 契约测试：生成包交给主线 `services.theme_packages.parse_package` 解析，验证 light/dark/glass/images/effects。
- 权限与清单测试：`plugin_sdk.theme.packages:write` 的唯一必需权限、插件数据目录写入的 possible-only 白名单、显式 UI 面板与 i18n 资源。
- UI：Hosted bridge、原生包下载、WebGL 预览、无直接主站 fetch。
- 插件门禁：`neko-plugin check/lint/sync/precheck/check --release`。修改清单后重新生成 `plugin.meta.json`，但需等并行源文件修改完成后再执行。
