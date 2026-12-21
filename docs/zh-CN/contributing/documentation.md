# 文档维护规范

Project N.E.K.O. 的文档属于产品契约的一部分。文档应靠近所描述的代码，明确自身性质，并避免把容易过期的事实复制到多个页面。

## 文档分层

| 层级 | 用途 | 位置 |
| --- | --- | --- |
| 用户与开发指南 | 受支持的安装方式和常用流程 | `guide/`、`config/`、`deployment/`、`frontend/`、`plugins/` |
| 架构与 API 参考 | 由当前代码支撑的契约 | `architecture/`、`modules/`、`api/` |
| 贡献规范 | 仓库级开发与验证规则 | `contributing/` |
| 项目记录 | 设计决策、性能快照和 SDK 变更说明 | `design/`、`benchmarks/`、`changelog/` |
| 插件的 Agent 指南 | 插件文档的精简版，会放进每个新建的插件项目 | `.agent/skills/neko-plugin/`、`plugin/neko_plugin_cli/templates/agent_guides/` |
| 组件自有文档 | 随单个组件维护的详细说明 | 例如 `plugin/neko_plugin_cli/docs/` |

[项目记录](/zh-CN/records/)用于保存证据和背景，不能替代当前代码、测试或已接受的 issue。

## 唯一事实来源

每类事实只保留一个权威页面：

- 行为和公开契约写入对应指南、架构页或 API 页；
- 仓库流程写入 `contributing/`；
- 实现理由和有日期的测量结果写入项目记录；
- 组件专用流程放在组件目录旁；
- 活跃的未来任务放在已接受的 issue 或维护中的项目看板。

命令清单、provider 表、版本结论和路线图承诺应链接到权威页面，不要重复复制。翻译页应同步权威含义，不应成为另一套独立规范。

## 插件文档 {#plugin-documentation}

插件文档有两套，写给两种读者：

- [`docs/plugins`](/zh-CN/plugins/) 是**给插件作者的权威文档**。SDK、`plugin.toml`、CLI 和运行时的每一项公开契约，都在那里有一个归属页面。
- Agent 套件是给编程助手看的**精简版**：`.agent/skills/neko-plugin/` 里的技能，以及模板 `AGENTS.md.tmpl` 和 `CLAUDE.md.tmpl`。`neko-plugin init` 和插件工坊会把它复制进每个新插件，那里没有 N.E.K.O 的仓库代码。

规则：

1. 改动插件契约时，在同一个 PR 里更新两处：归属页面，以及套件里对应的精简文件。SDK 的 docstring、`neko-plugin check` 的提示文字和脚手架模板也算契约的一部分。
2. 任何内容都不能只写在套件里。先写进归属页面，再补精简版。
3. 套件的每个参考文件都要写明它精简自哪些页面。里面不能直接写仓库路径，只能用 GitHub 链接、`<plugin_dir>`，或者放在标了 `[checkout only]` 的小节里。十条硬性约束的编号和标题保持不变，因为 `neko-plugin check` 按编号引用它们。
4. 改完套件后，运行 `plugin/tests/unit/test_neko_plugin_agent_guides.py`、`test_neko_plugin_agent_error_texts.py` 和 `test_neko_plugin_cli_agent_kit.py`。套件内容有实质变化时，调高 `plugin/neko_plugin_cli/__init__.py` 里的 `__version__`。只有这样，`check` 才会提醒作者手里的那份已经过时。
5. 宿主的内部实现不写进 `docs/plugins`，应放在 `docs/design/`，或者维护者技能 `.agent/skills/plugin-host-pitfalls/` 里。

## 状态用语

计划或记录必须在开头附近说明其权威性：

- **当前契约**：由当前代码和测试约束的行为。
- **已实现设计记录**：解释已发布行为的理由，细节可能被后续代码取代。
- **提案**：文件存在不代表已批准或已实现。
- **历史快照**：带日期的证据，不能当作当前状态。
- **已弃用**：只为迁移或历史排查保留。

没有负责人和权威跟踪链接时，不要写“第二阶段即将完成”“下个版本支持”等模糊承诺。

## 多语言

文档站提供英语、简体中文和日语导航，但项目记录不要求全部翻译。对应语言页面不存在时，语言切换器会回到该语言首页。

修改已有镜像指南时：

1. 同一次改动中更新所有已有镜像；
2. 保持代码标识符、路径、占位符和警告含义一致；
3. 不要为了掩盖缺失覆盖而创建没有维护能力的空翻译；
4. 仅有单一语言的记录应在最近的索引中注明。

运行时 UI 的八语言同步规则是另一项独立要求，用户可见 locale key 仍必须全部同步。

仓库根 `README.MD` 是英文版 README；`docs/README_zh-CN.md`、`docs/README_ja.md`、`docs/README_ru.md` 和 `docs/README_ko.md` 是它的翻译版，`docs/README_en.md` 只负责把旧链接引回根 README。修改根 README 时须在同一改动里同步全部翻译。这些文件刻意不参与 VitePress 构建，不应作为文档站导航页面使用。

## 链接与路径

- VitePress 页面使用 `/plugins/quick-start` 这类站点根路径。
- 目标是文档站外的仓库文件时，使用完整的 GitHub `blob` URL；不得使用向上相对路径（`../`）。
- 保持已有路由稳定；确需移动时应提供重定向或兼容页，并更新所有引用。
- 不得把生成文件、本地 worktree、临时报告、隐私日志或未合并 PR 分支作为长期文档链接。

## 提交前检查

1. 用当前代码和测试核对所描述的行为；
2. 删除密钥、原始用户内容、机器专用路径和临时证据；
3. 检查所有已存在的语言镜像；
4. 在 `docs/` 下运行 `npm ci` 和 `npm run build`；
5. 文档若改变公开契约或示例，还应运行相关代码检查；
6. 保持 PR 范围单一，不使用堆叠式 PR 混入其他文档任务。
