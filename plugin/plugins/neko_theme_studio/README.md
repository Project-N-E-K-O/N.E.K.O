# 灵犀计划 · N.E.K.O 主题工坊

一个完全运行在 N.E.K.O 插件进程里的主题编辑器。它保留原主题工坊的变量编辑、51 套预设、壁纸取色、高级材质、WCAG 审计、AI 提示词、时间表、主题库与备份能力，并把结果导出为 N.E.K.O 主线原生 v2 主题包。

## 安全边界

本插件**不修改 N.E.K.O 宿主、不向主站注入脚本、不伪造 Origin/CSRF、不直接写宿主主题目录**。静态面板通过 HostedSurfaceFrame 的消息桥调用插件 entry；所有用户状态写入 `data_path()`。

“应用 / 重置 / 导出”会生成 `.neko-theme` 原生包。宿主提供官方 `ctx.theme_packages` SDK 时，插件会自动安装并激活；旧宿主则回退为下载后由用户在原生主题包窗口导入。插件不会把一次下载伪装成已经安装或激活。

## 功能

- 101 个主题变量、亮暗双模式、搜索、只看改动、撤销/重做、分组还原
- 51 套内置配色、主题库、收藏/标签/随机、悬停预演、分享与整库备份
- PNG/JPEG/WebP/GIF 壁纸上传、Canvas2D 取色、fit/position/repeat/brightness
- 10 个高级材质导航、90 个参数、5 类组件覆盖、4 档质量、7 套预设
- 11 组 WCAG 对比度审计与自动修正建议
- 工作日/周末四时段自动换主题配置
- 外部 AI 提示词生成与 JSON 回导
- 原生 v2 主题包导入/导出、哈希与路径安全校验
- 可选 WebGL2 实时折射预览；不支持时自动回退 CSS 预览

## 使用

1. 在 N.E.K.O 插件面板打开“主题工坊”。
2. 编辑变量、材质或选择预设，使用实时预览与可读性审计。
3. 点击“应用 / 导出”；支持官方 SDK 的宿主会立即安装并启用。
4. 旧宿主可点击“打开原生主题包设置”，在原生窗口导入并激活。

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

测试包含原生包与主线 `services.theme_packages.parse_package` 的契约验证、light/dark/glass/images/effects 解析、roundtrip、图片内容扩展名、状态目录与无 host import 检查。

## 已知边界

- 原生包只承载主线支持的静态变量与有限玻璃效果；未映射的 `--nts-mt-*` 高级材质参数无法靠原生包实现，需要未来宿主 effect 编译器。
- 自动换主题在插件内保存配置；官方 SDK 可用时实际切换通过原生主题包安装与激活完成，旧宿主仍需手动导入。
- 旧插件的 loader 修复、注入式一键应用和跨窗口脚本同步不再提供，避免修改安装目录或绕过主站权限。
