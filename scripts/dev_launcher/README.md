# 开发版启动器后端（developer mode）

启动源码版 N.E.K.O 之前，自动快进检出、按需装依赖、按需构建前端（或起 dev server），
再以源码方式启动并做健康检查。它是桌面启动壳的后端：不含窗口、不依赖 GUI 库。

**和 [`scripts/maintain_local.py`](../maintain_local.py) 的分工**：

| 场景 | 用什么 |
|---|---|
| 只跟进官方主线、本地不产生提交 | 本工具（只做 fast-forward，不改历史） |
| 有本地改动、需要备份 / 审查 / 合并主线 | `maintain_local.py`（`local/*` 分支） |

两者不叠加：本工具只在配置的分支上更新，遇到 `local/*` 或其它分支会直接跳过并提示。

```
定位仓库 → 分支/脏检查 → 记录 HEAD → 拉取（FastGithub / 镜像 / 直连）
        → 依赖（uv sync，按需） → 前端（build 或 dev server）
        → 源码启动 → 健康检查（实例标识）
```

## 快速开始

首次使用先在启动器所在检出执行 `uv sync`，准备 Python 环境。之后由启动器按需同步目标检出的依赖。

```bash
# 1. 生成配置，把 repo.path 改成你的检出目录
uv run --no-sync python -m scripts.dev_launcher --init-config

# 2. 空跑一遍，不更新检出或同步依赖
uv run --no-sync python -m scripts.dev_launcher --dry-run

# 3. 正式运行
uv run --no-sync python -m scripts.dev_launcher --config dev_launcher.toml
```

`--no-sync` 只跳过**外层** `uv run` 的隐式同步；正式运行仍会按启动器自己的计划同步依赖。

`--no-update` 跳过 git 更新；`--no-launch` 只准备当前环境，不启动后端。

如果更新差异读取失败，先重试。若旧基准确实无法取回（例如在原路径重新浅克隆），
运行 `uv run --no-sync python -m scripts.dev_launcher --config dev_launcher.toml --recover-update`：
本次跳过拉取，先保存依赖同步和前端构建待办，再清除旧基准并重新准备当前检出。
如果恢复在清除旧基准前中断，而旧基准仍无法解析，请再次运行 `--recover-update`；
`--no-update` 只跳过拉取，不能修复缺失的基准。旧基准已清除或仍可解析时，普通启动即可重试待办。
需要只重新准备环境时可加 `--no-launch`；加 `--dry-run` 只预览，不修改状态。

退出码：`0` 就绪或未启动；`1` 前端构建校验或后端启动失败；`2` 配置 / 仓库问题；`130` 被 Ctrl+C 中断。

## 配置

```toml
[repo]
path = "D:/path/to/N.E.K.O"
branch = "main"

[update]
enabled = true
timeout_seconds = 30
# 可选镜像，按顺序在直连之前尝试。
# ⚠️ 配置镜像 = 完全信任它提供的代码：镜像内容不会与官方仓库做任何签名或哈希校验。
mirrors = []
# 只能是 origin：官方仓库校验只覆盖 origin，其它值会在启动前报错。
remote = "origin"

[frontend]
mode = "build"             # build | dev
dev_servers = ["plugin-manager"]
dev_port = 5173
dev_start_timeout_seconds = 60
on_build_failure = "fail"  # fail | warn（产物缺失/过期/与模板不一致时的策略）

[fastgithub]
# 默认关闭。不安装 FastGithub、不装根证书，只探测本机是否已有实例在监听。
enabled = false
proxy = "http://127.0.0.1:38457"

[launch]
enabled = true
command = ["uv", "run", "python", "launcher.py"]

[startup]
timeout_seconds = 45       # 进程还活着就延长到 slow_seconds
slow_seconds = 180

[state]
# 记录「依赖 / 前端构建 / npm 安装」未完成状态的文件；默认写在配置文件旁边，
# 仓库根目录下的 dev_launcher.state.json 已被 .gitignore 忽略，不会弄脏工作区。
# 用 --repo 让别的检出复用这份配置时，每个检出各写一份 dev_launcher.state.<哈希>.json，
# 互不清除对方的待办（同样已被 .gitignore 忽略）。
# path = "D:/somewhere/dev_launcher.state.json"
```

## 行为约定

- **只更新配置的分支**：当前分支不是 `repo.branch`（或处于 detached HEAD）就跳过；
  在 `local/*` 上会提示改用 `maintain_local.py`。
- **origin 必须是官方仓库**：复用 `maintain_local.official_required()` 的校验（HTTPS / SSH / `insteadOf`
  改写都支持，拒绝明文 http 和 git://）；不是官方仓库就不自动拉取。
- **只做 fast-forward**：先 `git fetch <remote> refs/heads/<branch>:refs/remotes/<remote>/<branch>`，
  再 `git merge --ff-only`；分叉时只提示，不合并。
- **不写全局 git 配置**：需要代理时只用单条命令的 `git -c http.proxy=...`。
- **不丢改动**：工作区有改动，或无法确认工作区干净，就跳过更新（不 stash、不 reset）。
- **拉取失败不阻止启动**：全部拉取路线失败时，用本地版本继续。若无法读取启动状态或更新差异，
  则停止本次启动，保留已有状态供重试，避免漏掉依赖同步或构建。状态文件读取失败时，请按日志中的路径
  检查权限或从备份恢复，不要直接删除待办记录。
- **依赖按需**：`pyproject.toml` / `uv.lock` / `requirements.txt` 有变化才 `uv sync`；
  失败会记下来，下次启动重试；本次沿用现有环境，`uv run ...` 启动命令会自动加上 `--no-sync`，
  避免启动时再隐式同步一次又失败（例如离线）。
- **先记待办，成功再清**：算完本次 diff 就把「欠 uv sync / 欠一次前端构建 / 欠一次 npm 安装」
  写进状态文件，任何一步被跳过（复用后端、`--no-launch`）或中途按了 Ctrl+C，下次启动都会补上。
- **前端按需与产物一致性校验**：覆盖 `app-shell`（`static/dist/app-shell` 全部产物与 `domain-sources.json` / 模板 `data-init-domain`）、`react-neko-chat`（`neko-chat-window.iife.js` + `.css`）和 `plugin-manager`（`dist/index.html` 与引用的资源）。源码或外部构建输入有变化、关键 dist 缺失/空文件、源码晚于 dist（过期）或模板与 `domain-sources.json` / 已构建产物失配时都会触发构建，构建脚本返回 0 后同样会校验产物是否真的完整且同步。默认 `frontend.on_build_failure = "fail"`：若构建失败后后端所需产物仍缺失、过期或与模板/manifest 失配，启动器立即中止并输出具体诊断，不会静默拉起或复用失配的后端（`frontend_pending` 保留供下次重试）。无 Node 或纯后端调试场景可在配置中设为 `on_build_failure = "warn"` 或传入 `--allow-degraded-frontend`，以高可见度告警降级继续，并在拉起 `launcher.py` 时显式压制重复告警与环境 / `.env` 中的 `NEKO_STRICT_FRONTEND_BUNDLES=1`。`dev` 模式还会通过 `NEKO_FRONTEND_DEV_BUNDLES` 同步正在由 Vite 热服的 bundle 列表，避免下游 `launcher.py` 预检误报或阻断。直接运行 `launcher.py` 时在源码模式下也会做启动前校验（默认输出高可见度告警，设置 `NEKO_STRICT_FRONTEND_BUNDLES=1` 可 fail-fast，冻结打包版自动豁免）。
- **dev 模式**：产物缺失、上次构建失败、或**改动落在 dev server 项目之外**（例如主聊天界面
  `frontend/react-neko-chat`，后端直接提供它的打包产物）时，先构建一次再启动 `npm run dev`；
  落在 dev server 项目里的改动交给 vite，暂不触发完整构建。启动器按项目记录待更新的打包产物；
  移出 `dev_servers` 或切到 build 模式后，即使没有新的 Git 差异，也会补构建。
  dev server 在后端**就绪之后**才启动，并把后端协商出的插件服务端口通过 `VITE_BACKEND_URL`
  传给 vite（默认端口 48916 被占用、后端换了端口时代理也跟着走；用户自己设置了
  `VITE_BACKEND_URL` 则不覆盖）。等端口真正监听才算启动成功；配置的端口已被别的进程占用时**跳过**该项目并提示，
  不会把别人的监听当成自己的就绪状态。
- **前端依赖**由仓库根目录的 `package-lock.json` 统一管理。三个应用和两个共享包共用一次
  `npm ci`。三个应用共用根目录的 Vite、TypeScript 和 Vitest。启动器按 Node 的查找顺序检查各包实际使用的依赖、
  版本和构建工具，旧的子目录依赖遮住根安装时会触发重装。变更根锁文件、根目录或任一工作区的 `package.json`
  时，先重装再构建静态产物，即使改动来自正在热更新的包。安装前先保存重试标记，失败或中断后
  下次启动重试。静态构建和多个 Vite 服务复用本次安装结果。直接运行 `build_frontend.sh`
  或 `build_frontend.bat` 时默认执行一次根安装，启动器仅在依赖就绪时传入 `--deps-ready`。
- **dev 模式下的插件管理页**：插件服务默认只信任主服务和插件服务端口上的本地来源，vite 页面
  （`http://localhost:<dev_port>`，默认 5173）拿不到 CSRF token，启动 / 停止 / 安装插件都会被拦下。
  使用 `frontend.mode = "dev"` 前，请在启动器所在环境或检出目录的 `.env` 里设置
  `NEKO_PLUGIN_MUTATION_ALLOWED_ORIGINS=http://localhost:5173`（以插件管理 dev server 实际监听的 URL 为准；
  多个来源用逗号分隔）。启动器**不会**自动注入这个变量，只在白名单缺少当前 dev server 来源时提示。
  详见 [`frontend/plugin-manager/README.md`](../../frontend/plugin-manager/README.md)。
- **复用已有后端时**：不启动前端 dev server（避免白起 vite 又被立刻关掉），日志会说明跳过。
  拉起的源码后端发现默认端口上已有完整的 N.E.K.O、发出 `attach_existing` 并以 0 退出时，
  也按复用处理（`reuse_existing = false` 时报失败），不会误报为「后端进程提前退出」。显式设置
  `NEKO_RUNTIME_STATE_DIR` 时，必须由该目录的运行记录确认同一实例，否则报告冲突，不跨目录接管。
- **就绪判定不只看端口**：主服务、记忆服务和工具服务的三个不同端口必须分别报告对应的 `/health` 角色，
  都返回 `app = "N.E.K.O"`、`status = ok`，且 `instance_id` 与本进程从 `port_event` / `port_plan` 拿到的实例标识一致。
- **失败要清干净**：本次拉起的后端和 dev server 在失败、超时、取消（含启动过程中的
  Ctrl+C 和别的异常）时都会被停掉，不会留下占端口的残留进程；成功启动后交给 CLI 管理
  （复用的已有实例不会被停）。停止 dev server 时按进程组结束：`npm run` 只是包装进程，
  真正监听的是它派生出来的子进程。
- **关终端或 kill 也会清理**：Linux / macOS 上关闭终端窗口或给启动器发 `SIGTERM`，会和 Ctrl+C
  一样先停掉本次启动的后端和 dev server（dev server 单独开会话，收不到终端的 `SIGHUP`，所以
  由启动器代劳）。`kill -9` 拦不住，两种情况不同：dev server 会**残留**，下次启动会提示端口
  已被占用、需要手动结束；后端不在独立会话里，`kill -9` 后它仍然活着，下次启动会直接**复用**它。

## 测试

```bash
uv run pytest tests/unit/test_dev_launcher.py tests/unit/test_dev_launcher_safety.py \
  tests/unit/test_dev_launcher_ownership.py tests/unit/test_dev_launcher_redaction.py
```

覆盖配置解析、真实临时仓库上的 fetch/merge、分叉、分支守卫、健康检查的实例一致性、
事件解析、就绪等待、失败清理、失败重试状态、失败归类与诊断报告。
