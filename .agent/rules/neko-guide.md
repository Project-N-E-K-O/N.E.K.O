---
trigger: always_on
---

# N.E.K.O 开发规范

## 基本规则

- 使用 i18n 支持国际化，目前支持 en.json、ja.json、ko.json、zh-CN.json、zh-TW.json、ru.json、es.json、pt.json 八种。每次改 i18n 字符串时必须同步更新全部 8 个 locale 文件，只改部分会被打回。
- **前后端多语言归属边界（不要把前端 UI 文案塞进后端）**：
  - **前端界面展示文案一律放前端 locale 包**（主前端 `static/locales/*.json`，插件管理页 `frontend/plugin-manager/src/i18n/locales/*.ts` 及按模块拆分的 `frontend/plugin-manager/src/i18n/<module>/*.ts`）：按钮标签、表单参数名/分组名、卡片标题与提示、HUD / Toast 通知、API 面向用户的错误与校验文案等，后端只返回稳定结构化标识（如 `error_code` / `key` / `choice` / `reason`）+ 插值参数（以及必要时的单语英文 fallback），禁止在后端维护多语言 UI 字典或靠请求头做服务端 UI 翻译。落地范式与反例见 `.agent/skills/i18n-pitfalls/references/frontend-backend-i18n-boundary.md`。
  - **后端 Python 多语言字符串仅用于 LLM prompt / 角色口吻台词 / 后端持久化文本 / 无前端 SPA 承载的独立回调页，且一律落在 `config/prompts/prompts_*.py`**：无论是平铺 `dict[str, str]` 还是嵌套 `dict[str, dict[K, str]]` / `dict[str, tuple/list[...]]`，凡键里出现 `'zh' / 'en' / 'ja' / 'ko' / 'ru'` 等语言码的映射，都不得散落在普通业务代码里（`scripts/check_prompt_hygiene.py` 的 `I18N_NOT_IN_CONFIG` 会同时拦截新增的平铺与嵌套多语言字典，`PROMPT_UI_COPY` 会拦截往 `config/prompts/` 塞前端 UI 文案或在路由里直接把 `config.prompts` 塞进 `HTTPException` / UI 提示载荷）。新增后端模块若有上述后端侧翻译需求，直接在 `config/prompts/prompts_<topic>.py` 加新模块或复用已有模块（如 `prompts_activity.py`、`prompts_proactive.py`、`prompts_memory.py`）。
- 使用 `uv run` 来运行本项目的任何 Python 程序（pytest、脚本等），不要直接用系统 Python。原因：pyproject.toml 限制了 Python 版本（3.11），uv 会自动选择合适版本并管理虚拟环境。
- 任何涉及用户隐私（原始对话）的 log 只能用 `print` 输出，不得使用 `logger`。
- 翻译 system prompt 时，即使出于其他原因也应当保留 `======以上为`，这是一个水印。
- **不要给模型调用设置 `temperature`（全仓库，CI 必拦）**：除了守卫里逐条写明的例外，任何代码都不设采样温度，让各家模型用自己的默认值。包括关键字参数 `temperature=`、请求体／`extra_body`／`generation_config` 里的 `"temperature"` 键、名为 `temperature` 的函数参数、`.temperature = ...` 赋值和配置类里的 `temperature` 字段；`create_chat_llm` / `ChatOpenAI` / `ChatAnthropic` 也已没有这个参数。理由：(1) o1/o3/gpt-5-thinking/Claude extended-thinking 拒收该字段；(2) 各处自定温度会引入难复现的回归。守门：`scripts/check_no_temperature.py` 扫全仓库（CI 见 `.github/workflows/analyze.yml`）。插件模型网关也一样：插件请求里带的 `temperature` 照常接受，但转发前丢掉并记一次 warning；模型槽不再有默认温度。例外只在脚本的 `EXEMPTIONS` 里逐条写理由，目前是：本身接收 temperature 的语音接口（GLM / Qwen 实时语音会话、Gemini Live、Gemini 语音识别），验证上述丢弃行为的插件网关测试，以及天气插件的气温字段。
- **辅助 LLM 调用约定（memory/ + utils/）**：
  - **每个 LLM 调用必须有 budget + timeout（硬性，全仓生效）**：
    - **输出**：每个 `create_chat_llm()` / `ChatOpenAI()` 构造都必须带 **token budget**（`max_completion_tokens=` 或 `max_tokens=`）**和** `timeout=`（或 `request_timeout=`）。没有 budget 输出会失控（成本 / 延迟 / 上下文爆炸），没有 timeout 上游卡死会拖垮整条 async 管线——两者在 `utils/llm_client.py` 都**没有安全默认值**。若 budget/timeout 改在 **调用时** per-call 设（`invoke/ainvoke/astream/..(**overrides)`、或裸 `_client.chat.completions.create()`、或 `asyncio.timeout()/wait_for()` 包裹），**或藏在 `**kwargs` splat 里**（lint 看不到 splat 内容），在构造行加 `# noqa: LLM_OUTPUT_BUDGET` 并注明理由。
    - **输入**：每条拼进 `messages` 的字符串都要先过 token budget（`truncate_to_tokens` / `truncate_head_tail_tokens` / `*_MAX_TOKENS` 常量，见 `docs/design/llm-prompt-budget.md`）。lint 用启发式检查"调用所在函数里有没有 budget 痕迹"，故意保守、会有误报；确实不该 cap 的（用户配置 / OS 窗口标题等"咎由自取"项，见 §6）用 `# noqa: LLM_INPUT_BUDGET` 并注明理由。
    - 守门：`scripts/check_llm_budget.py`（CI 见 `.github/workflows/analyze.yml`）。预算常量统一维护在 `config/__init__.py` §3.7，索引见 `docs/design/llm-prompt-budget.md`。
  - **模型从 tier 拿，不 hardcoded fallback**：每个 LLM 调用都通过 `config_manager.get_model_api_config(<tier>)` 拿 model/base_url/api_key 三件套。不要再写 `api_config.get('model', SETTING_PROPOSER_MODEL)` 这类 fallback——`SETTING_PROPOSER_MODEL` / `SETTING_VERIFIER_MODEL` 已于 2026-04 退环境。tier 未配好时让 API 直接拒绝，比静默回退到 qwen-max 更安全。
  - **memory 子模块按职责选 tier**：记忆的活统一走 `memory`（设置页叫「记忆整理（大模型）」；2026-11 起原 `correction` 档并入它，同月代码名由 `summary` 改为 `memory`），需要深想的调用（recent.review、persona.correction、promotion merge 等）靠调用点开 thinking，不靠换档；用户在等的轻活（recall rerank 的聊天模型兜底、galgame 选项、窗口搜索关键词）走 `recognition`（设置页叫「识别模型（小模型）」，2026-11 前代码名是 `emotion`）。老名字 `summary` / `emotion` 只为兼容保留别名，新代码不要再用。不要为单点新增 hardcoded 模型名。

## 提交规范：高风险模块回归报告 + 大 PR 不拆分理由

两条硬性规范，CI 在 PR 上校验（`scripts/check_pr_report.py`，由独立 workflow `.github/workflows/pr-report-gate.yml` 驱动），报告写在 **PR 描述**里（模板 `.github/pull_request_template.md`）：

1. **回归报告**：凡是改动了 `app/`、`main_logic/`、`main_routers/`、`memory/` 任一目录下的 `*.py`（以 `scripts/check_pr_report.py` 的 `WATCHED_PREFIXES` 为准），PR 描述必须有非空的「回归报告」一节，逐项说明——**改动**、**理由 / 必要性**、**前后表现对比**、**潜在回归点**。这几个是项目最高风险模块（会话编排、记忆管线、服务入口）。
2. **不拆分理由**：单个 PR 改动计入上限的文件 > 20 个，PR 描述必须有非空的「不拆分理由」一节，说明为什么不拆成更小的 PR。新增文件、i18n locale 文件（`static/locales/` 与 plugin-manager locale 组）和测试文件（主目录或 `plugin/` 下，按目录 `tests/`、`__tests__/` 或 `test_*.py` / `*_test.py` / `*.test.*` / `*.spec.*` 命名识别）不计入。

要点：
- CI 只验「区块存在且非空」，**判不了报告质量**——质量由维护者 review 兜底（`app/`、`main_logic/`、`memory/` 经 `.github/CODEOWNERS` 强制指派维护者评审）。所以写报告别糊弄占位符（`不适用` / `无` / `TBD` 在触发条件成立时会被判失败）。
- 未触发的那一节写「不适用」或删除即可。
- 维护者可对纯重命名、批量格式化、生成代码等打 `report-exempt` 标签豁免整条门禁。
- AI agent 在改上面这几个目录或一次性铺开 >20 个计入上限的文件时，**主动**在 PR 描述里产出对应报告，不要等门禁红了再补。

## API URL 末尾不带斜杠（前后端硬性要求）

后端 route 声明、前端调用都必须用**不带末尾斜杠**的形式：

- ✅ `/api/characters`、`/api/live2d/models`、`/api/memory/funnel/{lanlan_name}`
- ❌ `/api/characters/`、`/api/live2d/models/`

理由：
1. **跟主流 REST API 一致**：Stripe / GitHub / Google / AWS / Microsoft REST API Guidelines 全都禁止末尾斜杠。
2. **反代场景下不会炸**：FastAPI/Starlette 默认 `redirect_slashes=True`，把 `/foo/` 307 重定向到 `/foo`，但 `Location` 是用 request `Host` 拼出来的**绝对 URL**。如果反代没透传 `Host`、或 `proxy_headers` 没开（`NEKO_BEHIND_PROXY=1`），重定向就指向上游 `127.0.0.1:<内网端口>`，浏览器从局域网跟过去拿到 `ERR_CONNECTION_REFUSED`。PR #938 引发的角色卡管理回归就是这个 bug，根因不在反代而在我们前端写了带斜杠的 URL 把锅推给了 starlette 的脆弱重定向。**不带斜杠 = 永远不触发 307 = 整类问题消失。**

具体规则：
- **后端**：`APIRouter(prefix="/api/foo")` + `@router.get('')`（不是 `@router.get('/')`）。唯一例外是 `pages_router.py` 里 `@router.get("/")` —— 那是根页面 `index.html`，本来就该是 `/`。
- **前端**：`fetch('/api/foo')`，不是 `fetch('/api/foo/')`。**前缀拼接**（例如 `` `/api/foo/${id}` `` 或 `` '/api/foo/' + encodeURIComponent(name) + '/sub' ``）里的中间斜杠是路径分隔符，不算违反——最终 URL 不带末尾斜杠就行。

CI 守门：
- `scripts/check_api_trailing_slash.py` —— AST 扫 `main_routers/*.py` 和 `*_server.py` 里的 `@router.get/post/...` 装饰器
- `scripts/check_frontend_api_trailing_slash.py` —— 正则扫 `static/` / `frontend/` / `templates/` 里以 `/'` 或 `/"` 或 `` /` `` 结尾的 `/api/...` 字面量（前缀拼接形式自动豁免）

## 代码风格

- **对偶性（symmetry）是硬性要求**：如果 MiniMax 拆了单独文件，Qwen 也必须拆；如果有三个 provider，它们的处理路径必须结构对称。不对偶的代码会被直接打回。
- **core 层必须是 general 接口**：不能在 `main_logic/core/` 里出现 provider-specific 的 import / 常量 / 逻辑。所有差异必须在 tts_client 层或更下层分歧。core 只调 `get_tts_worker` 拿 worker，不关心 worker 内部是什么 provider。
- **绝对不要加数字后缀（如 `_2`）**：如果两处代码需要相同逻辑，抽方法。
- **push 前必须确认目标分支**：特别是在 worktree 里工作时，不要把无关 commit 推到 PR 分支。

## 架构：开发环境 vs Electron 分发

- **开发环境（网页端）**：跑 `/`，单窗口，默认端口 48911，加载 `index.html`。
- **分发环境（Electron）**：Electron 应用加载 `/chat`、`/subtitle` 等路由，各自对应独立窗口。这些页面（如 `chat.html`）是 `index.html` 的功能子集，剥掉了 Live2D、侧栏等，只保留特定功能的全屏展示。

修改前端路由、静态资源路径、窗口通信逻辑时，必须同时考虑两种运行模式。不要假设所有页面在同一个端口或窗口里。

## 架构：聊天 UI 的复用

聊天 UI 只有一份实现：`/frontend/react-neko-chat/` 构建出 `neko-chat-window.iife.js`。`index.html` 和 `chat.html` 都挂载同一个 React 组件到 `#react-chat-window-root`，区别仅在于 index.html 里是可收起的浮层，chat.html 里是全屏铺满。

旧的 `#chat-container`（纯 DOM 聊天）已弃用，CSS 强制隐藏。`app-chat-adapter.js` 拦截所有遗留的 `appendMessage()` 调用并统一路由到 React 侧。修改聊天 UI/逻辑时去 `/frontend/react-neko-chat/` 改，不要碰 `#chat-container` 的旧代码。

## 前端 UI 改造：真机实测体验循环迭代 + 复用现成设计语言组件

改动或新建前端页面、独立窗口、弹窗时，必须严格遵守两条硬性实践（详细规范见 `.agent/skills/ui-system-refactor/SKILL.md` 与 `docs/design/ui-overhaul/00-design-language.md`）：

1. **钉死「实测体验循环迭代」，严禁只做静态代码观察或只拍首屏静图**：
   - 改完任何 UI 后，必须对着真实运行的页面用浏览器逐个走一遍用户路径：**悬停每一类大小按钮、点击彩色主按钮与分段切换、展开/收起下拉框与折叠区、打开并关闭弹窗（抓 100ms–150ms 关闭中途帧验证无布局塌陷）、切换列表选项、覆盖未初始化/故障待修复/已启用/窄屏/日夜双主题**。
   - 只要在真实交互中发现瞬切、错位、重复提示、按钮无动效或视觉别扭，**原地修改 → 再实测一轮**，循环收敛到自己亲手点着顺手再交给用户验收；绝不允许「看代码觉得没问题 / 拍一张静止首屏图就交差」。
2. **必须严格复用 `static/css/neko-ui.css` 与 `static/neko-ui.js` 原版现成组件，禁止各页手写孤立样式，更禁止私自新造按钮样式与山寨动效**：
   - 凡引入晴窗与星辉的页面都必须加载 `static/neko-ui.js`，所有按钮**只允许使用原版 5 档 `.nk-btn` 变体**（`--primary` 唯一点亮主按钮 / `--tonal` 仅限列表每一行都有的主要动作 / `--secondary` 常规带边次要按钮，克制使用 / `--ghost` 顶栏、说明、折叠收起、取消等轻量辅助动作 / `--danger` 无描边浅红底危险操作，配 `--sm` / `--lg`）。**严禁私自新造第 6 种按钮变体，严禁在晴窗按钮上加亮青细描边、外扩蓝环、发光 blur、点击扩散波纹或被总纲废弃的斜扫光**；任何新增动效都必须分别使用「晴窗（漫）」与「星辉（点）」两套原版动效语汇并通过主题变量分派。
   - 分段切换挂 `.nk-seg`，分组与详情行复用 `.nk-groupcard` + 细线行 + `.nk-kv`（禁止列表项与键值字段层层套圆角盒子），状态指示点用 `.nk-status-dot`；右上角窗口控制钮（`.nk-winbtn` / `body.nk-standalone-page .neko-window-controls`）统一无胶囊外框、无底无影，`30×30` 圆形图标按钮直接融入标题栏（悬停铺柔和浅底，关闭悬停淡红底），禁止再给窗口控制条加外框胶囊抢戏。
   - `<dialog>` 做 `transition: display ... allow-discrete` 关闭过渡时，`flex-direction: column` 等内部布局属性必须写在基础选择器而非 `[open]` 里，否则关闭瞬间 `[open]` 移除而 `display: flex` 仍在过渡期，会导致弹窗退回横向 `row`、内部按钮被拉伸爆版。
3. **严防任何 0ms 瞬切，且必须覆盖所有 JS 动态小按钮与二级弹窗**：
   - **宁可多等半拍播完动效，也不瞬切**：主按钮（含弹窗确认钮、小剧场「继续 / 开始」）点击触发 `NekoUI.flash` 时保持 `opacity: 1`，关弹窗 / 切页 / `window.close()` 前先用 `NekoUI.waitFlash(btn)` 等主体漫光/星辉闪耀播完再接离场过渡（`prefers-reduced-motion` 下跳过等待）；列表切详情与**所有异步列表刷新 / 视图切换**（如「导入已有音色」点刷新/加载更多/切手动填写、音色列表刷新、云存档列表刷新）统一复用共享框架 `NekoUI.beginSwapLeave` + `NekoUI.smoothSwap` + `NekoUI.revealSwap`（旧内容先淡出且 `inert` 锁交互并与接口并行，退场与数据就绪后同步更新 DOM + 平滑容器高度补间 + 双主题 `.nk-swap-enter` 渐入，分页追加仅淡入新增行），严禁 `replaceChildren()`/`innerHTML = ''` 导致 0ms 瞬塌瞬现或先画错按钮再跳位。
   - **所有动态显隐必须双程过渡且禁止焦点抢滚**：`[hidden]` / `:empty` / `style.display = 'none'` 显隐的进度面板、提示条、表单行与子面板必须配 `@starting-style` + 尺寸/透明度双程过渡 + 非对称 `overflow` + 隐藏态 `display ... allow-discrete`（禁止写在展开态以免拖慢响应式断点）；点击展开新区块时的无障碍 `focus()` 必须带 `{ preventScroll: true }`，任务运行中不得在 `0ms` 剥夺主按钮 `.nk-btn--primary` 身份。
   - **二级弹窗与动态行按钮零遗漏**：JS 动态创建的弹窗（如「导入已有音色」弹窗、失败提示卡）和行内状态按钮（如试听 loading 旋转圈 + playing 点亮 `NekoUI.flash` + 脉动声波）必须与主页面同标准复用 `.nk-btn` 与退场过渡（同步摘除节点前用 `NekoUI.leaveGhost`，剥离业务查询类名并在新实例打开前清理旧替身），严禁遗留未样式化裸按钮。

## 架构：跨模块 prompt 不能写死特定游戏 / 功能

系统级 / 跨模块的 LLM prompt（archive label、history review、postgame realtime context、memory highlight selector、context organizer 等）只能用通用层概念，**不能**出现"足球""比分""射门""乌龙""抢断""进球""防守"等特定游戏术语。具体游戏术语只能出现在 module-bound 的 helper 内（函数名带 module 名的，如 `_format_soccer_pregame_context_for_prompt`、`_build_soccer_balance_hint`），或者 `config/prompts/prompts_soccer.py` 里 `SOCCER_*_PROMPT` 这种 specific-by-design 的常量里。

边界判定：
- **prompt 指令**：`_build_game_archive_memory_text` / `_build_postgame_realtime_context_text` / `_select_game_archive_memory_highlights` / `_run_game_context_organizer_ai` 这种函数名是 generic（没有 module 名）的，里面所有字符串都必须 module-agnostic。
- **module-bound prompt**：函数名 `_*_soccer_*` 或 `prompts_soccer.py` 里的 `SOCCER_*_PROMPT`，用 `if game_type == "soccer":` gate 进入，里面提足球/比分天然合理。
- **data 不算 prompt**：score 数值、`_GAME_EVENT_MEMORY_LABELS` 这种 event-kind→中文 label 表、`game_type: "soccer"` 字段值——是数据不是指令，不受此规则约束。
- **写入侧也要查**：写进 ordinary memory 的字符串会被后续 `HISTORY_REVIEW_PROMPT` 读到，等同于 prompt，必须 generic；不要靠 review prompt 兜底（`config/prompts/prompts_memory.py` 里的"游戏模块归档"豁免规则是兜底，不是借口）。

理由：
1. 跨模块 prompt 会反复进入 review LLM 视野，review LLM 不知道当前是哪个游戏；硬编码具体游戏名会让其他游戏的 archive 在 review 阶段被错判。
2. 加第二个游戏（chess、racing 等）时不必双写所有 cross-module prompt。
3. system-level 不应该泄漏 module-internal 概念，否则就是抽象层错位。

应避免 → 应使用：
- `"[足球小游戏记忆记录]"` → `"[游戏模块记忆记录]"`
- `"官方比分"` / `"比分规则"` / `"比分说明"` / `"最终/最近比分"` → `"官方结果"` / `"结果规则"` / `"结果说明"` / `"最终/最近结果"`
- `"比赛事件"` / `"比赛事实"`（信号组键）→ `"本局事件"` / `"本局事实"`
- `"刚才足球小游戏已经结束"` → `"刚才这局游戏已经结束"`
- `"不要再说站好、射门、继续进攻等比赛中指令"` → `"不要再说任何只在游戏进行中才合理的指令或动作"`
- `"足球小游戏赛后记录"` / `"soccer minigame postgame record"`（5 locale 都要查）→ `"游戏模块归档"` / `"game module archive"`

检测方法：在 `main_routers/` 等跨模块代码里 `grep -nE "足球|比分|射门|乌龙|抢断|进球"`，结果应该全部落在带 module 名的函数（`_*_soccer_*`）或 module-specific 路径里。

## 架构：core API native voice 走 native_voice_registry

每个 core API 自带的 native TTS voice catalog（Gemini Puck/Leda、未来的 OpenAI/Qwen native voices 等）必须通过 `utils/tts/native_voice_registry.py` 注册和查询（`utils/native_voice_registry.py` 只是兼容别名）。**禁止**在 cross-cutting 文件里新增 `if core_api_type == 'X'` 分支——这是 PR #1262 把 4 处 Gemini 专属分支抽成 registry 的直接动机，再加分支等于把 refactor 撤回。

加新 native voice provider 只动 3 处（第 3 处外加一行导入）：

1. **新建 adapter `utils/tts/providers/<provider>.py`**：定义 catalog（canonical voice → gender）、aliases（casefolded 用户输入 → canonical）、default_voice / default_male_voice，构造 `NativeVoiceProvider(key=..., catalog=..., ...)` 并 `register_provider(...)`。`key` 必须等于 codebase 已有的 `core_api_type` / realtime `api_type` 字符串（'gemini' / 'qwen' / ...），registry 按这个 key 路由。可选保留 `normalize_<provider>_tts_voice` / `is_<provider>_tts_voice` thin wrapper 给该 provider 自己的 wire-format 路径用。
2. **`utils/tts/native_voice_registry.py` 的 `_BUILTIN_PROVIDER_MODULES` tuple 加一行**：写新 adapter 模块的 dotted 名。registry 在自己 import 末尾自举把这些 provider 加载进来，cross-cutting 文件不需要 side-effect import。
3. **新建 `main_logic/tts_client/workers/<provider>.py` 并注册 worker resolver**：定义 `<provider>_tts_worker(...)` 后调用 `register_tts_worker_resolver('<key>', ...)`，resolver 返回 `(worker, api_key)`，现成的写法是 `make_native_tts_resolver(<provider>_tts_worker, 'core_api_key')`（照 `workers/gemini.py`）。⚠️ 注册发生在这个模块被导入的时候，而 `workers/__init__.py` 不会自动加载新文件：必须在 `main_logic/tts_client/__init__.py` 里和其它 worker 一样显式导入它。漏了这一步，音色目录查得到，worker 却没注册，`get_native_tts_worker` 返回 `None`，悄悄走外部 TTS。两阶段注册：metadata 在轻量 adapter 里注册，worker callable（带 httpx/soxr 等重依赖）在 tts_client 里注册，避免循环 import。

不该动的 cross-cutting 代码（这几个模块都已拆成包，括号里是函数目前所在的文件）：

- `utils/config_manager/`（`voice_storage.py`）的 `validate_voice_id` / `validate_voice_id_for_api_key`：用 `get_active_realtime_native_provider(self) + is_native_voice(voice_id, provider)`，自动认识新 provider
- `main_routers/characters_router/`（`voice_preview.py`）的 `get_voices` endpoint：用 `get_active_realtime_native_provider + get_native_voice_catalog_for_ui`
- `main_logic/core/`（`tts_runtime.py`）的 `_has_custom_tts` / `_resolve_session_use_tts` / `_resolve_realtime_voice` 三处：用 `resolve_native_voice_for_routing(core_api_type, voice_id, voice_id_exists)`，generic
- `main_logic/tts_client/`（`__init__.py`）的 `get_tts_worker` dispatcher：用 `get_native_tts_worker(core_api_type, cm, voice_id)` 短路

wire-format 路径例外：provider 自家的 worker 内部（如 `gemini_tts_worker` 调 `normalize_gemini_tts_voice`）和该 provider 的 realtime client 内部（如 `main_logic/omni_realtime_client/_gemini_support.py` 调 `normalize_gemini_tts_voice` 拼 `speech_config`）继续直接调 provider 的 normalize 函数 OK——那些代码本来就 provider-bound，绕 registry 是 purity for purity's sake。

理由：
1. 把"加 native voice provider"的 cost 从"改 5 个文件 + 4 处 if-branch"降到"加 3 处和一行导入（全是新增，不改既有逻辑）"。
2. cross-cutting 文件不再随 provider 数量膨胀，符合"core 层必须是 general 接口"的代码风格规则。
3. registry 自举（`_BUILTIN_PROVIDER_MODULES` + 模块尾部 `ensure_builtin_native_voice_providers_loaded()`）保证任何 import registry 的代码都看到 populated 表，cross-cutting caller 不可能漏 bootstrap 触发空 registry 静默 fall-through 到外部 TTS。

检测方法：`grep -rnE "core_api_type ==|api_type ==" utils/config_manager/ main_routers/characters_router/ main_logic/core/ main_logic/tts_client/`（这四个都是目录，要递归搜），结果不应该出现 native voice provider 的 key（'gemini' / 'qwen' / ...）作为 RHS——除非是注册 worker resolver 那行（tts_client 注册时写字面量是必须的）。⚠️ 这条命令现在不是零命中：`main_logic/tts_client/__init__.py` 的 `get_tts_worker` 末尾还有一串按 `core_api_type` 选默认 worker 的既有分支（`free` / `step` / `glm` / `gemini` / `openai` / `grok`），另有几处 `free`、`mimo` 相关的判断。检查的是你的改动有没有**新增**命中：对比改动前后的输出。

## 架构：单进程 + 事件循环零阻塞

`main_server` / `memory_server` / `agent_server` 三子系统已合并进同一个 FastAPI 进程，共享事件循环。任何会阻塞事件循环超过数十毫秒的调用都会把另外两个子系统也拖慢，因此在 async 路径（`async def` 函数、FastAPI 路由、`asyncio.create_task` 后台任务、WebSocket handler）里禁止以下操作：

- **同步文件 IO**（`open() + read/write`、`json.load/dump`、`atomic_write_json`）→ 用 `utils.file_utils` 里的 `atomic_write_json_async` / `atomic_write_text_async` / `read_json_async`，或包 `await asyncio.to_thread(...)`。
- **同步 SQLite**（`engine.connect() + execute`、`session.commit()`）→ 走 `memory/timeindex.py` 的 `a*` 镜像（`astore_conversation` / `asearch_facts` / `aget_last_conversation_time` 等）；若确需 sync，必须 `asyncio.to_thread`。
- **同步 HTTP**（`httpx.Client`、`requests`、`urllib.request`）→ 用 `httpx.AsyncClient`。唯一刻意保留的例外是 `agent_server._bind_deferred_task`，它走 `run_in_executor`。
- **CPU 密集循环**（BM25 重排、遍历上千条记录、批量 embedding 归一化）→ `await asyncio.to_thread(...)` offload。例：`brain/plugin_filter.stage1_filter` 已 offload。
- **`time.sleep(...)`** → `await asyncio.sleep(...)`。
- **`threading.Lock` 持锁跨 `await`** → 改用 `asyncio.Lock`；仅当整个临界区都是纯内存/CPU 操作、绝不 `await` 时才允许保留 `threading.Lock`。

配置写入遵循对偶模式：`ConfigManager.save_characters` / `JukeboxConfig.save()` 等同步版留给启动期 & sync 迁移；async 路径一律走 `asave_characters` / `asave()` 之类的 `a*` 版本，内部就是 `asyncio.to_thread(self.<sync>, ...)`。新增写磁盘方法时请保持这个对偶。

事件循环慢回调检测需要开启 asyncio debug 模式才会触发（设置 `NEKO_DEBUG_ASYNC=1`；`PYTHONASYNCIODEBUG=1` 或 `python -X dev` 也可）。启用后 `main_server.py` 会把 `loop.slow_callback_duration` 收紧到 50ms，超过的 sync 回调会打 `Executing ... took X seconds` warning。提 PR 前请在调试模式下扫一眼启动日志。

## NekoPower 术语：界面叫「使魔」，代码叫 task agent

NekoPower（喵能力，`nekopower/`）里同一样东西，界面和代码用不同的名字：

| 界面叫法 | 代码里 | 说明 |
|---|---|---|
| 使魔 | task agent（`task_agent`、`TaskAgent*`、`TASK_AGENT_*`） | 替她办一件事的执行会话。存盘值（`route` / `source` / `channel`）是 `"task_agent"`，数据目录是 `task_agents/` |
| — | agent runtime（`AgentRuntime`，`nekopower/runtime/`） | 运行 task agent 的那一层：内置运行时，或将来可选的 dsh |
| — | harness（`AgentHarness`，子类 `SessionHarness`） | 移植自 dsh 的内部循环，在 agent runtime 里面 |

- 「使魔」只出现在界面文案（八种语言）和她说给用户的话里，比如回执「可以交给使魔」、认用户说「告诉使魔」的词表。后端代码、注释、日志、协议和发给模型的提示词里不写 familiar，写 task agent。
- 不用裸 `agent`：仓库里已有 agent 进程、agent 模型槽、旧的 `brain/`、`agent_task_id` 等，容易撞名。
- 详见 `docs/design/nekopower-rewrite.md` 开头的术语对照和第 3 节。

## 经验文档索引（`.agent/skills/`）

下面这些 skill 记的是实际开发中踩过的坑、读代码不容易看出来的不变式，以及维护者已经定下的取舍。动到对应的地方之前先读那一份的 `SKILL.md`，再按里面的索引读 `references/`。上面的规则是硬性要求；skill 是背景和细节，两者冲突时以上面的规则和当前代码为准。

| skill | 什么时候读 |
|---|---|
| `pr-workflow` | 开 PR、往 PR 分支推送、处理评审意见、评审别人的 PR |
| `maintainer-collaboration` | 要让维护者做决定、写设计方案或 PR 描述、汇报结果 |
| `testing-pitfalls` | 跑 pytest、写测试、写源码守卫、做变异验证、说「测试通过」之前 |
| `local-env-pitfalls` | 在 worktree 里干活、借用别的检出的环境、在 Windows 上写 shell 命令、用脚本批量改文件 |
| `packaging-pitfalls` | 改 Nuitka 参数、打包和校验脚本、构建工作流、内置资源、依赖、`docs/` 站点 |
| `package-split-contracts` | 改已经拆成包的后端大文件（`main_logic/core`、`app/memory_server`、`utils/config_manager`、`nekopower/host/task_agents` 等），或要再拆别的大文件 |
| `frontend-architecture` | 改 `static/`、`templates/`、`frontend/react-neko-chat/`，或排查「网页正常、桌面端不对」 |
| `ui-system-refactor` | 新建或重做任何前端页面、独立窗口或弹窗（晴窗与星辉视觉语言、反平铺信息架构、提交前自检） |
| `avatar-rendering` | 改 Live2D / VRM / MMD 渲染、帧率、形象周边的弹窗和点击穿透、内置模型和动作文件 |
| `voice-realtime-tts` | 改语音会话启停、热切换、realtime 客户端、外部 TTS、独立 ASR |
| `llm-providers-and-prompts` | 改厂商参数、接入新的 provider 或网关、写或翻译提示词、改反套话改写 |
| `memory-system` | 改 `memory/`、`app/memory_server/`、记忆类提示词、记忆落盘和同步、`/new_dialog` 开场链路 |
| `proactive-chat` | 改主动搭话、防复读、用户禁令、截图授权、开屏问候、凝神，或动隐私模式和首启实验分支 |
| `plugin-host-pitfalls` | 改插件宿主和插件框架（写插件本身看 `neko-plugin`） |
| `nekopower` | 改 `nekopower/`、`app/agent_server/`、主对话的派发和查询工具、键鼠和浏览器工具 |
| `catgirl-visit` | 改串门相关代码，或处理串门相关的评审意见 |
| `i18n-pitfalls` | 改 `static/locales`、`config/prompts` 的多语言表、按语言分支的后端代码（前端硬编码中文的替换看 `i18n`） |
| `feature-notes` | 改区域判定、遥测、版本问卷、角色配置、小游戏、小剧场、卡片锻造、屏幕分享等功能 |

这些文档是对照写入时的代码核对过的。发现和代码对不上时以代码为准，并顺手把文档改掉。
