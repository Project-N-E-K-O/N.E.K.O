# N.E.K.O 主题工坊设计

## 目标

在不修改 N.E.K.O 宿主、不注入主站、不伪造主站 Origin/CSRF 的前提下，提供与原 `reference-theme` 主题工坊等价的编辑能力，并优先使用主线原生主题包格式。

插件负责“编辑、预览、导出”，原生主题包窗口负责“导入、激活、卸载”。这条边界保证插件不会绕过宿主权限或破坏主题安装链。

## 架构

- `static/`：主题工坊单页 UI，沿用原预设、背景、材质、时间表与 WebGL 实时预览。
- `__init__.py`：仅使用 `plugin.sdk.plugin` 的异步 entry；状态写入 `self.data_path()`，不写只读 `plugin_dir`。
- `theme_package.py`：生成主线原生 v2 ZIP（`manifest.json format_version=2`、`assets/neko/ui/*.json`、`images/`），并做路径、大小、引用与哈希校验。
- Hosted/static 面板通过 `neko-hosted-surface-request` 消息桥调用 entry；UI 不直接请求主站 `/api/theme-packages`。
- 导出的 `.neko-theme` 由用户在主站“主题包”窗口导入。`get_native_status` 明示 `requires_native_import=true`，不伪造一键安装或激活成功。

## 功能对齐

编辑、预设、背景、材质、时间表、导入导出、AI 辅助与 WCAG 检查保留；原生包下载和打开原生主题包设置是新增入口。

旧插件的注入式“一键应用”被替换为“一键生成原生包 + 打开原生导入页”。这是插件安全边界下的等价结果，不再向主站注入脚本或写宿主 store。

## 数据与安全

- 用户主题、时间表、素材与设置只写 `self.data_path()`。
- 原生包拒绝脚本、样式表、外链、路径穿越、超大 ZIP 与过量解压条目。
- 图片使用相对路径引用；CSS 变量由主线 `services.theme_packages` 生成。
- 日志不记录 API key、令牌或用户主题正文。

## 验证

- 后端单测：状态持久化、原生包 schema、哈希、路径安全、导入兼容、异常回滚。
- 契约测试：生成包交给主线 `services.theme_packages.parse_package` 解析，验证 light/dark/glass/images/effects。
- UI：Hosted bridge、原生包下载、WebGL 预览、无直接主站 fetch。
- 插件门禁：`neko-plugin check/lint/sync/precheck/check --release`。
