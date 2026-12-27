# Contributing to Project N.E.K.O.

[中文版](#中文) | [English](#english)

---

<a id="english"></a>

Thank you for your interest in contributing to Project N.E.K.O.!

## Talk to Us First

**Before writing any code, please reach out to us.** We want to make sure your effort is aligned with our roadmap and doesn't duplicate ongoing work.

- **Discord**: [Join Us](https://discord.gg/5kgHfepNJr) — best for international contributors
- **QQ Group**: [1022939659](https://qm.qq.com/q/HxeaMdSkQW) — best for Chinese-speaking contributors

For bugs or feature requests, [opening an Issue](https://github.com/Project-N-E-K-O/N.E.K.O/issues/new/choose) first is recommended (not required) so we can give early feedback and avoid duplicated effort.

## Workflow

1. **Open an Issue** (or comment on an existing one) to discuss what you want to do
2. Get a thumbs-up from a maintainer
3. Fork the repository and create a feature branch: `git checkout -b feature/your-feature`
4. Make your changes and test locally
5. Push and open a Pull Request against `main` (reference the Issue if there is one)

## Development Setup

> Full developer documentation: [project-neko.online](https://project-neko.online)

**Requirements**: Python 3.11 (other versions not supported), [uv](https://docs.astral.sh/uv/)

> [!IMPORTANT]
> **⚡ Clone with a partial clone!** This repo has a large history (`.git` ~390 MB) due to old binary assets. Use `--filter=blob:none` so you only download what you actually need — **much smaller and faster**, with zero impact on development:
> ```bash
> git clone --filter=blob:none https://github.com/Project-N-E-K-O/N.E.K.O.git
> ```

```bash
# ⚡ Strongly prefer the partial-clone command above (drop --filter only if you need full history)
git clone --filter=blob:none https://github.com/Project-N-E-K-O/N.E.K.O.git
cd N.E.K.O
uv sync

# Start services
uv run python -m app.memory_server
uv run python -m app.main_server
# Optional: uv run python -m app.agent_server
```

When main_server and agent_server run as separate commands, plugin LLM tools register only if both get the same tool registration credential: write one random value into two files and start each server with `NEKO_TOOL_REGISTRATION_TOKEN_FILE` pointing at its own file (each server deletes its file after reading it; a configured file that is missing, empty or cannot be deleted stops that server). Running `plugin/user_plugin_server.py` on its own in place of agent_server works the same way: point its `NEKO_TOOL_REGISTRATION_TOKEN_FILE` at the second file. Separately from that credential, start both with the same `NEKO_INSTANCE_ID`: NekoPower can be switched on and off on the main page without it, but some requests between the two are refused with `403`, such as a plugin writing to the knowledge base or answering a task's question in the chat window. `uv run python launcher.py` sets all of this up by itself.

Visit `http://localhost:48911` to configure API keys and start using.

## AI Coding Agents

This repository stores machine-readable engineering rules and domain guides under [`.agent/`](.agent/) (there is **no** root `CLAUDE.md` — do not assume an editor or agent loads these automatically):

1. **Mandatory rules**: read [`.agent/rules/neko-guide.md`](.agent/rules/neko-guide.md) first for repository-wide invariants (uv usage, 8-locale sync, frontend/backend i18n boundary, no `temperature`, LLM budgets, non-blocking async, trailing-slash API paths, PR report gate).
2. **Domain skills**: before editing a specific subsystem, check the matching folder under [`.agent/skills/`](.agent/skills/) and read its `SKILL.md` plus `references/` (for example: `i18n-pitfalls` for locales and frontend/backend copy boundaries, `llm-providers-and-prompts` for `config/prompts/`, `testing-pitfalls` before running/writing tests, `pr-workflow` before opening or updating PRs).
3. **Full AI workflow guide**: see [`docs/contributing/ai-assisted-dev.md`](docs/contributing/ai-assisted-dev.md) (中文: [`docs/zh-CN/contributing/ai-assisted-dev.md`](docs/zh-CN/contributing/ai-assisted-dev.md), 日本語: [`docs/ja/contributing/ai-assisted-dev.md`](docs/ja/contributing/ai-assisted-dev.md)).

## Code Style

- Follow existing patterns in the file you're editing
- All user-facing UI strings must use i18n and update all **8 locales** in lockstep (`zh-CN`, `zh-TW`, `en`, `ja`, `ko`, `ru`, `es`, `pt`)
- **Frontend vs. backend i18n boundary**: put all frontend UI copy (button labels, form field/option labels, card titles/hints, Toast/HUD notices, user-facing API error/validation messages) in frontend locale bundles (`static/locales/*.json` or `frontend/plugin-manager/src/i18n/`). Do **not** place frontend UI copy in backend Python modules or `config/prompts/prompts_*.py` — backend endpoints should return stable structured keys (`error_code` / `key` / `choice` / `reason`) + interpolation params (and an optional single-language English fallback). `config/prompts/prompts_*.py` is reserved for LLM prompts, character lines, persisted backend text, and standalone non-SPA callback pages. (`scripts/check_prompt_hygiene.py` provides a heuristic CI guardrail covering multi-language dicts outside `config/`, UI naming/HTML in `config/prompts/`, and `HTTPException`/UI payload references to `config.prompts`; plain single-language strings still rely on code review.)
- Add comments only where the logic isn't self-evident

## Required Reports in the PR Description

Two project rules are enforced by CI (`scripts/check_pr_report.py`). Both reports go in the **PR description** (use the template that auto-fills when you open a PR):

1. **Regression report** — if your PR changes any `*.py` under `app/`, `main_logic/`, `main_routers/`, or `memory/` (our highest-risk modules), the description must contain a non-empty **"回归报告 / Regression Report"** section covering: what changed, the rationale / necessity, before-and-after behaviour, and the potential regressions.
2. **Why-not-split rationale** — if your PR changes more than 20 counted files, the description must contain a non-empty **"不拆分理由 / Why Not Split"** section explaining why it isn't broken into smaller PRs. New files, i18n locale files, and test files (anywhere, under the main tree or `plugin/`) don't count toward the limit.

For UI-related changes, the PR description must also include before-and-after screenshots or a screen recording that demonstrates the change. A PR that changes the UI design-language spec (`docs/design/ui-overhaul/00-design-language.md`) keeps a red CI check until the project owner reviews the change and applies the `design-language-approved` label; contributors never apply it themselves. See [UI Changes](docs/contributing/ui-changes.md).

Notes:
- CI only checks that the section exists and is non-empty — a maintainer reviews the report's substance (these paths are routed via [CODEOWNERS](.github/CODEOWNERS)). Don't fill it with placeholders (`不适用` / `N/A` / `TBD` fail the check when the rule is triggered).
- If a rule doesn't apply, write "不适用 / N/A" or delete that section.
- Maintainers can apply the `report-exempt` label to skip the gate for pure renames, bulk reformatting, or generated code.

## Other Contributions

We also welcome non-code contributions:
- **Live2D / VRM / MMD models**
- **Voice recordings** for voice cloning
- **Translations** for UI and documentation
- **Character persona packs** for the Workshop
- **Plugins** built with the Plugin SDK

## License

By contributing, you agree that your contributions will be licensed under the [Apache License 2.0](LICENSE).

---

<a id="中文"></a>

# 参与贡献

感谢你有兴趣为猫娘计划做出贡献！

## 先跟我们聊聊

**写代码之前，请先联系我们。** 我们希望确保你的工作与项目方向一致，避免重复劳动。

- **QQ群**：[1022939659](https://qm.qq.com/q/HxeaMdSkQW)
- **Discord**：[加入我们](https://discord.gg/5kgHfepNJr)

Bug 或功能建议建议先[提交 Issue](https://github.com/Project-N-E-K-O/N.E.K.O/issues/new/choose)（非必须），方便我们尽早给反馈、避免重复劳动。

## 工作流程

1. **提交 Issue**（或在已有 Issue 下评论）讨论你想做的事
2. 等待维护者确认
3. Fork 仓库并创建功能分支：`git checkout -b feature/your-feature`
4. 修改代码并本地测试
5. Push 并向 `main` 提交 Pull Request（有对应 Issue 就引用）

## 开发环境

> 完整开发者文档：[project-neko.online](https://project-neko.online)

**要求**：Python 3.11（不支持其他版本）、[uv](https://docs.astral.sh/uv/)

> [!IMPORTANT]
> **⚡ 请用「部分克隆」!** 本仓库历史体积较大(`.git` 约 390 MB,源于历史中的旧版二进制资源)。加 `--filter=blob:none` 只下载真正用到的文件,**体积更小、速度更快**,且不影响开发:
> ```bash
> git clone --filter=blob:none https://github.com/Project-N-E-K-O/N.E.K.O.git
> ```

```bash
# ⚡ 强烈推荐用上方「部分克隆」命令（确需完整历史再去掉 --filter）
git clone --filter=blob:none https://github.com/Project-N-E-K-O/N.E.K.O.git
cd N.E.K.O
uv sync

# 启动服务
uv run python -m app.memory_server
uv run python -m app.main_server
# 可选：uv run python -m app.agent_server
```

main_server 和 agent_server 分开启动时，两个进程要拿到同一个工具注册凭据，插件的 LLM 工具才能注册成功：把同一个随机值写进两个文件，启动时分别用 `NEKO_TOOL_REGISTRATION_TOKEN_FILE` 指向各自的文件（进程读取后会删除该文件；配置的文件不存在、为空或删不掉时，该进程启动失败）。用 `plugin/user_plugin_server.py` 单独代替 agent_server 运行插件服务时也一样：让它的 `NEKO_TOOL_REGISTRATION_TOKEN_FILE` 指向第二个文件。除了这个凭据，两个进程还要设同一个 `NEKO_INSTANCE_ID`：不设也能在主页面上开关喵能力，但两边之间的一些请求会被拒绝（`403`），比如插件写知识库、在聊天窗口里回答任务的提问。用 `uv run python launcher.py` 启动会自动处理这些。

访问 `http://localhost:48911` 配置 API Key 后即可使用。

## AI 编程助手指南

本仓库将可供机器读取的工程规范与领域踩坑文档统一放在 [`.agent/`](.agent/) 目录下（仓库根目录**没有** `CLAUDE.md`，也不要假设编辑器或 Agent 会自动加载）：

1. **必读总则**：先读 [`.agent/rules/neko-guide.md`](.agent/rules/neko-guide.md)，了解全仓硬性规范（`uv run`、八语言同步、前后端多语言归属边界、禁设 `temperature`、LLM 预算与超时、异步零阻塞、API 路径无末尾斜杠、PR 必填报告）。
2. **按领域查 Skill**：改动具体模块前，先在 [`.agent/skills/`](.agent/skills/) 找到对应目录，完整阅读其 `SKILL.md` 及 `references/`（例如：动 i18n 或多语言表读 `i18n-pitfalls`，动 `config/prompts/` 读 `llm-providers-and-prompts`，跑或写测试读 `testing-pitfalls`，开 PR 或处理评审读 `pr-workflow`）。
3. **完整 AI 辅助开发说明**：见 [`docs/zh-CN/contributing/ai-assisted-dev.md`](docs/zh-CN/contributing/ai-assisted-dev.md)（English: [`docs/contributing/ai-assisted-dev.md`](docs/contributing/ai-assisted-dev.md)，日本語: [`docs/ja/contributing/ai-assisted-dev.md`](docs/ja/contributing/ai-assisted-dev.md)）。

## 代码风格

- 遵循所修改文件的现有风格
- 所有面向用户的界面文案需接入 i18n，并同步更新全部 **8 种语言**（`zh-CN`、`zh-TW`、`en`、`ja`、`ko`、`ru`、`es`、`pt`）
- **前后端多语言归属边界**：前端界面展示文案（按钮标签、表单字段/选项名、卡片标题与提示、Toast / HUD 通知、API 面向用户的错误与校验文案）一律放在前端 locale 包（`static/locales/*.json` 或 `frontend/plugin-manager/src/i18n/`），**不要**塞进后端 Python 模块或 `config/prompts/prompts_*.py`；后端只返回稳定结构化标识（`error_code` / `key` / `choice` / `reason`）+ 插值参数（及必要时的单语英文 fallback）。`config/prompts/prompts_*.py` 仅用于 LLM prompt、角色口吻台词、后端持久化文本和无前端 SPA 承载的独立回调页（`scripts/check_prompt_hygiene.py` 提供启发式 CI 防线，覆盖非 `config/` 下的多语言字典、`config/prompts/` 中的 UI 命名/HTML 片段及路由将 `config.prompts` 直接塞进 `HTTPException`/UI 载荷的写法；纯单语字符串仍需人工评审把关）。
- 仅在逻辑不自明时添加注释

## PR 描述里的必填报告

两条规范由 CI 强制（`scripts/check_pr_report.py`），报告都写在 **PR 描述**里（开 PR 时模板会自动带出）：

1. **回归报告** —— 凡是改动了 `app/`、`main_logic/`、`main_routers/`、`memory/` 下任一 `*.py`（项目最高风险模块），PR 描述必须有非空的 **「回归报告 / Regression Report」** 一节，逐项说明：改动了什么、理由 / 必要性、前后表现对比、潜在回归点。
2. **不拆分理由** —— 单个 PR 改动计入上限的文件超过 20 个，PR 描述必须有非空的 **「不拆分理由 / Why Not Split」** 一节，说明为什么不拆成更小的 PR。新增文件、i18n locale 文件和测试文件（无论在主目录还是 `plugin/` 下）不计入这个上限。

如果改动涉及 UI，PR 描述还必须附上改动前后的截图，或能够展示改动效果的录屏。改了界面设计总纲（`docs/design/ui-overhaul/00-design-language.md`）的 PR，CI 会有一项检查一直红，直到项目负责人看过改动、打上 `design-language-approved` 标签；提交者不要自己打这个标签。详见[界面改动](docs/zh-CN/contributing/ui-changes.md)。

说明：
- CI 只验区块存在且非空，报告质量由维护者评审兜底（这些路径经 [CODEOWNERS](.github/CODEOWNERS) 强制指派维护者）。别拿占位符糊弄（触发条件成立时 `不适用` / `N/A` / `TBD` 会被判失败）。
- 不适用的那一节写「不适用 / N/A」或直接删除。
- 维护者可对纯重命名、批量格式化、生成代码等打 `report-exempt` 标签，跳过整条门禁。

## 其他贡献

我们同样欢迎非代码贡献：
- **Live2D / VRM / MMD 模型**
- **语音录音**（用于语音克隆）
- **翻译**（UI 和文档）
- **角色人设包**（用于创意工坊）
- **插件开发**（使用 Plugin SDK）

## 许可证

参与贡献即表示你同意你的贡献将在 [Apache 2.0 许可证](LICENSE) 下发布。
