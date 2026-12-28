# 多角色并行与本地串门：开发工具记录

> **状态：已实现工具记录（开发/本地用，不是发布功能）。** 2026-12-23 对照 `main` @ `fdb7dc231` 核对；分支随后合并了最新 `main`（`73fc17de4`）。
> 记录 `scripts/multi_instance.py` 与 `scripts/local_visit_server.py` 的目的、用法与边界；不改变生产串门契约（[串门基础设施](/design/visit-infrastructure)、[Servers 契约](/design/visit-servers-contract)）和默认行为。两份工具的使用细节在 `scripts/multi_instance.md` 与 `scripts/local_visit_server.md`。

## 1. 目标

在一个 N.E.K.O 里同时跑多个角色，并且让它们在**同一台机器**上互相串门：

- 每个角色**完全独立并行**：各自的数据根、端口、锁目录、Electron userData、社区会话、模型/API Key、插件、记忆、配额；
- 并行形态是**桌宠**（每个角色一只）；
- 串门要保留语音（默认音色即可）；
- 产物是可直接提交的 git 改动（脚本 + 测试 + 文档），不依赖修改 Steam 安装包；桌面壳的配合项单独说明。

## 2. 方案

后端本来就有按角色建槽、按环境变量隔离的能力（`NEKO_RUNTIME_STATE_DIR`、`NEKO_STORAGE_SELECTED_ROOT` / `NEKO_STORAGE_ANCHOR_ROOT`、`NEKO_*_SERVER_PORT`、`NEKO_USER_DATA_DIR`），所以**核心不改**：

| 层 | 做法 |
|---|---|
| 多角色并行 | **一个角色 = 一个隔离 profile = 一个后端 + 一个窗口/桌宠**。`scripts/multi_instance.py` 管理 profile 与生命周期；`NEKO_USER_DATA_DIR` 隔离壳；`customPorts` 隔离主端口组；端口冲突（插件 / ZMQ）由 launcher 自动回退。 |
| 同机串门 | **两个隔离实例 + 本地 Visit Servers + 本地 LiveKit**。`scripts/local_visit_server.py` 实现客户端实际调用的 `/api/visit/*` 子集并签真票（生产同款 `mint_ticket` + Ed25519 公钥 + LiveKit HS256 JWT）；客户端只设 `NEKO_SOCIAL_BASE_URL` 与 `NEKO_VISIT_DEV_LIVEKIT_URL` 和本地 `social_session.json`。 |
| 语音 | 每个实例用自己的默认 TTS；**本地模式默认不打开 LiveKit 语音旁路**（见 §4.3）。 |

否决的路线：

- **纯插件**：做不了桌宠多开（壳窗口）、多开管理、串门传输层；插件还依附于某个宿主实例。
- **单进程多角色**：做不到"完全独立并行"（LLM/API Key/账号/Token/Agent 总开关是进程级），外围功能仍读全局"当前猫娘"。
- **脱离 LiveKit 的纯本地传输**（B2'）：需要改串门传输层并自建音频；语音会丢。保留给以后。

## 3. `scripts/multi_instance.py`

一个 profile：

```
<root>/<name>/
  data/        # 数据根：config/ memory/ plugins/ ... + state/storage_policy.json
  runtime/     # NEKO_RUNTIME_STATE_DIR（单实例锁 launcher.lock / launcher.json）
  userdata/    # NEKO_USER_DATA_DIR（Electron）：core_config.txt（customPorts）、port_config.json
  logs/        # launch 时写入的 launcher 输出
```

`init`：

profile 名必须是 1–32 位 `[A-Za-z0-9_-]`，首字符必须是字母或数字，且 `all` 是保留字（`launch all`/`stop all` 已占用该名字，`init all` 会被拒绝）。

1. 从 `--from-data`（默认按日常数据根 `state/storage_policy.json` 的 `selected_root`：绝对路径且可用才用；只有策略文件不存在或没有 `selected_root` 字段才退回日常数据根；策略文件不可读/JSON 无效或顶层不是对象、`selected_root` 为空/非字符串/非绝对路径/目录不存在或无法访问时都直接报错，不会退回旧数据根）复制 `config/` 中的 `core_config.json`、`user_preferences.json`、`voice_storage.json` 与 `characters.json`，并复制订阅配置 `state/subscriptions.json`（订阅计划/档位/API key，如存在）；订阅文件属于**锚点** `local_state_dir`，不跟 `selected_root` 走——未传 `--from-data` 时优先读日常数据根 `state/storage_policy.json` 的绝对 `anchor_root`（没有这一字段或不是绝对路径才退回日常数据根），配置从 `selected_root` 读、订阅从该锚点的 `state/subscriptions.json` 读；显式 `--from-data` 时从该来源的 `state/` 读；最终配置来源会打印出来；
2. 把 `characters.json` 的 `猫娘` 裁剪为**唯一目标角色**并设 `当前猫娘`（`--keep-roles` 可关闭）——单角色 profile 只加载一个角色，省内存；
3. 拒绝覆盖清单里没登记的同名目录（`--force` 也不绕过），也拒绝来源目录在目标目录内/profile 目录在来源目录内的路径；角色、来源、端口都在停止旧实例之前校验；重建从空白记忆开始，所以该 profile（含搬迁后的数据根）已有聊天记忆、或无法确认有没有时拒绝 `--force`，显式加 `--discard-memory` 才继续，取得清单锁后再核对一次；
4. 写入 `data/state/storage_policy.json`（`first_run_completed: true`，`anchor_root = selected_root = data`）。**缺了它会进入 `selection_required` 的 limited-mode**（弹存储位置选择、业务接口 409）；
5. 分配端口组（默认从 `49111` 起，每 profile 一组 `main/memory/tool/plugin`）；显式 `--port-base` 要满足 `base..base+5` 在 `1..65535`、不与已登记 profile 端口重叠（重建自身除外）且四个端口空闲；资源复制先在临时目录完成，清单锁只覆盖最后的目录切换与写入；可选 `--copy-assets` 还会复制本地创意工坊 `workshop/`、`config/workshop_config.json` 以及配置引用且位于来源数据根内部的目录（如 `user_mod_folder`），其中指向来源数据根内部的路径改到新 profile 的最终 `data/`（不是暂存目录），外部路径保持原样；配置无效，或配置的目录是来源数据根本身、`config/`、`state/`、`memory/` 时，在停止旧实例和复制资源之前报错；
6. 写入 `userdata/core_config.txt` 的 `customPorts` 与 `port_config.json`；
7. 可选 `--visit-persona "..."` 写入 `config/visit_persona/<character_uid>.json`（`edited: true, reviewed: true`，UID 须为 32 位小写十六进制）；
8. 把 profile 记进 `<root>/profiles.json`。

`launch`：按 profile 设置环境变量后由后台 owner helper 持有 `launcher.py`（launcher 依赖父进程存活，CLI 不能既是它的父进程又立即退出；owner 还会在存储迁移重启时负责拉起下一代替换 launcher 并更新记录），`--shell <N.E.K.O.exe>` 先解析绝对路径/检查存在，再以同一套 profile 隔离环境启动官方桌面壳（`NEKO_<PORT>`、存储/运行/用户目录、串门地址、云存档/遥测开关、`NEKO_OWNER_RELAUNCH=1`，但**不含** `NEKO_RUNTIME_SHUTDOWN_TOKEN`，也不继承调用方残留的 instance/token；壳会因 `customPorts` **attach 到该后端**而不启动自带的 `projectneko_server.exe`），`--open-browser` 打开 `/?lanlan_name=...&pin_role=1&character_uid=...`；`--social-base` / `--livekit-dev-url` 透传本地串门所需环境变量。Windows 上后台 owner 使用 `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW` 隐藏控制台（不用 `DETACHED_PROCESS`：它只让 owner 自己没有控制台，后代控制台子进程仍会被系统分配新控制台窗口；`CREATE_NO_WINDOW` 的隐藏控制台会被后代继承，实测窗口列表不再新增控制台窗口）。

就绪判断用它自己那次启动的 `NEKO_INSTANCE_ID`（owner 另外随机生成运行时关闭 token 并记入清单，停止时用）：旧 `<runtime>/launcher.json` 不无条件删除（由 launcher 取得单实例锁后清理/覆盖，避免误删活跃实例记录），等记录 `state: ready`、`instance_id` 匹配，再用记录里的实际主端口请求 `/health` 并核对同一个 `instance_id`；就绪后把实际端口（含回退的插件端口）写回 `profiles.json` 的 `ports` 与 `userdata/core_config.txt` 的 `customPorts`/`port_config.json`，浏览器 URL 和 `status` 用同一组端口。探测本机 HTTP 不走代理。owner/后端/壳的 pid 与启动标识（进程创建时间）都记在 `profiles.json`（macOS 用 `ps -o lstart=` 时固定 `LC_ALL=C` + `TZ=UTC`，新 token 带 `utc:` 前缀，旧无前缀 token 的兼容边界见下）；`--shell` 在独立会话/进程组里启动（POSIX 新 session、Windows 新进程组），停止时不会波及调用方终端。owner 在存储重启后拉起下一代替换 launcher 时也重复同样的就绪+实际端口交接，把新端口写回清单和 Electron 配置；新布局（`payload.layout`）里的 selected/anchor/cloudsave 根带入换代环境，并把已提交的 `selected_root` 存进清单的 `storage_selected_root` 供后续 `launch` 使用。首次等待超时就绪时，只要后继进程还活着，owner 会继续重试交接而不是永久停在旧端口配置。每次 `launch` 还会先读 anchor 的 `state/storage_policy.json` 已提交的 `selected_root`（仅当 policy 读不到/相对路径/空值才退回清单缓存；已提交的绝对路径不存在或无法探测时在启动后端前以 `committed storage root is unavailable: ...` 报错退出，而不是悄悄回到旧根），因此 owner 在写清单前中断或清单写失败也不会让下一次 CLI 启动回到旧根。owner 仅凭 `root_state` 重启标记（未收到带 `layout` 的事件）触发换代时，也会在拉起下一代替换 launcher 前重新读取已提交策略、重建环境并持久化新的 `selected_root`；已提交根不存在或无法探测时环境重建报错退出，不会带着不可用根继续。端口写回前会先落 `.ports-<name>.json` 交接日志（`name`/`instance_id`/`build_id`/`launcher_pid`/`launcher_token`/`ports`）：`launcher_pid`/`launcher_token` 来自就绪记录的 launcher（Windows venv 包装进程时含记录 `parent_pid`），提交锁内与清单当前 `pid`/`pid_token` 核对（同时核对实例与期望 owner）；若只是 launcher PID 尚未登记就释放锁并在 5 秒内有期限等待，已登记但身份不符才放弃旧端口提交且不调用停止后继的清理；若 CLI 的 3 秒 owner 登记窗口曾写入 wrapper fallback，就绪后重新读取 helper 登记的 owner 身份再固定，不把这次预期的替换当作换代；三处（`core_config.txt`/`port_config.json`/清单 `ports`）完成后删除。中断恢复只在日志与清单都有完整 launcher 身份且不一致时确认换代：不重放旧端口，改用清单最后提交的 `ports` 修复两份 Electron 配置并丢弃日志；身份资料不全（旧版日志或 launcher 退出后清单清掉 pid/token 仍保留 `instance_id`）不能证明换代，保留日志，只有当前就绪记录仍报告同一组端口时才恢复，否则等下一次就绪或 `stop` 后按 `build_id` 恢复；profile 已删除/实例已换则同样先按清单端口修复配置再丢弃。若端口提交阶段因 launcher 换代、等待 owner 登记超时或写 Electron 端口配置失败（`OSError`）被放弃，`launch` 会返回非 0 且不清理可能仍健康的当前实例（避免误停后继）；`status` 在清单端口尚未提交时优先用匹配 `instance_id` 的就绪 `runtime/launcher.json` 实际端口探测，恢复时先 `status`、`stop` 再重新 `launch`，不能把 CLI 失败当成后端已退出。owner stdout 读线程未退出时不同步关闭管道，避免 `close()` 阻塞在 `readline()` 持有的缓冲锁上。

`stop` / `launch --force` / `remove --force` / `init --force` 共用同一关闭流程：按启动标识确认仍是当初那个进程再发信号（避免 pid 复用误杀）；发关闭请求前先请求 `/health` 确认监听者就是本代 `service: main` 且 `instance_id` 一致，避免把 token 发给端口上的其他监听者；清单锁内核对快照时还比较 `ports`：owner 可能先登记后继 PID 再提交新端口，若端口已变就放弃本次停止（不向旧端口发关闭请求，也不回退误杀），重新读取清单后再试；若后继 launcher 已 ready 但端口尚未提交，stop 会从匹配 `instance_id` 的 `runtime/launcher.json` 取实际端口（记录 PID 仍存活且 `/health` 身份一致）发关闭请求；停止状态对每个角色只查询一次，任一 `unknown` 拒绝并保留记录，只有全部确认 `dead` 才清 pid/token；再带 `X-Neko-Runtime-Shutdown-Token` / `X-Neko-Instance-Id` 调 `POST /api/runtime/shutdown`，等 launcher 完成有序关闭（最多 50 秒，覆盖 launcher 45 秒预算）；请求被接受后的等待期间若进程查询临时失败（unknown）不会提前结束等待，继续等到 50 秒超时，超时后仍 unknown 则保留记录，失败/超时才回退到终止进程树；owner、后端和壳一起停并等待退出。`stopping` 只在清单锁内确认快照的 `instance_id`/`build_id` 与各进程身份仍未变化后才写入，过期快照放弃停止、不改新一代。启动壳的 `_spawn_shell_for_generation` 在同一清单锁内同时检查 `instance_id` 与 `stopping`，停止期间不会登记新壳；`_owner_register`、`_owner_register_fallback` 与 `_commit_launch_ready` 也在清单锁内拒绝 `stopping` 记录，owner 无法在停止开始后再登记后继 launcher 或提交其端口。`_shutdown_profile` 判断结果前会重读同代次清单的所有角色（owner/backend/shell，含身份未知进程），把停止期间新登记且仍存活的任何角色都计入 `still` 并返回失败，不会只补查壳而误报成功。`init --force` 校验通过后先停掉在跑的 profile 再重建目录，`remove` 不带 `--force` 拒绝删除在跑的 profile。`profiles.json` 的每次更新都在跨进程文件锁内重新读取再写入，多个终端同时改不同 profile 不会互相覆盖；Windows 上目标文件被其它进程短暂读取导致的替换 `PermissionError` 会短暂重试。`status` / `stop` / `remove` 管理生命周期，`stop` 遇未知 profile 或停止失败返回非 0。

注意：

- 清单里只有 pid、没有对应 `*_token` 的旧记录视为**身份未知**；macOS 新版 `ps` 标识带 `utc:` 前缀。旧版无前缀 lstart token 是旧版本地时间（没有保存时区），上一过渡版本也写过无前缀 UTC token，两者无法可靠区分，因此无前缀 ps token 一律按**身份未知**处理，不再用当前本地时区或 UTC 重新匹配；带 `utc:` 前缀的 token 只与同为 `utc:` 的当前查询比较（同格式不匹配才视为 PID 复用）。存在性/标识查询失败（`ps` 超时或失败、Windows `OpenProcess` 权限不足等）同样按未知处理，不当作已退出；例外是 Windows 上 `OpenProcess` 被拒绝时可改用 `psutil` 的系统进程表创建时间：与记录的 FILETIME 相差超过 2 秒即确认 PID 已被复用（dead），时间接近或取不到仍为 unknown，不会仅凭时间匹配就授权发信号。身份未知的 PID 不会向它发信号，但 `stop` / `remove`（含 `--force`）/ `init --force` / `launch`（含 `--force`）都会拒绝，直到确认旧进程退出并从清单清掉这些字段；`status` 显示 `unverified`。停止写回清单时只清空仍与本次快照一致的字段，失败清理只作用于本次启动的 `instance_id`，避免并发启动的新记录被覆盖；成功就绪写回实际端口 + Electron 配置也在同一清单锁内核对 `instance_id`，变了就放弃且不启动壳。
- `init` 暂存树从第一个 `mkdir` 起就是 `0700`，配置复制先以 `0600` 创建目标文件再写入内容（不先用 `copy2` 写宽权限文件），最终 profile 目录保持 `0700`，API Key 不会经过可被其他本机账号遍历的暂存副本。
- `init` 的目录切换由 `.rebuild-<name>.json` 日志保护：暂存/备份路径带 `build_id`，日志记下旧 `build_id` 与旧条目是否存在；旧目录→备份、暂存→目标、清单提交都在清单锁内；下一条命令启动时自动恢复中断的重建（只有清单仍属于旧构建才回滚；回滚前有存活/身份未知进程则中止；已删除/被另一代重建时只清理遗留，不复活旧目录；旧格式日志缺字段且清单已消失时中止不推断；日志不可读、回滚失败或任何目录清理不完整都中止命令并保留日志/备份；首次 init 保存清单失败且未登记目录删不掉也保留日志）。成功后只在清单锁内、日志仍属于本次 `build_id` 时删除日志，避免并发重建互相删日志；`init` 取锁后先解析该 profile 的待恢复重建/删除日志再写自己的日志。`stop` 可越过被已验证存活进程阻断的重建/删除恢复先停进程，停完后自动重试恢复；身份未知进程仍拒绝。`launch` 写 `instance_id` 前检查删除日志，owner 登记 PID 时核对条目、`instance_id` 且拒绝待恢复的重建/删除日志，不匹配不启动/立即退出。`launch` 在清单锁内重新核对预期 `build_id`/`instance_id`、存活/身份未知记录和活动启动预留，并写入当前 CLI 的 `launch_pid`/`launch_token`；两个并发启动不会互相覆盖进程与关闭凭据，未登记 PID 但预留仍存活/身份未知的启动也会挡住其他启动、停止、删除与重建。超时兜底登记也核对代次且不覆盖存活 owner。`remove` 在同一清单锁事务内先处理待恢复日志，删除前同时核对 `build_id` 与 `instance_id`（`--force` 只接受本次停止清空的 `instance_id`；并发重建或新 ID 拒绝）；删除前写 `.remove-<name>.json` 提交点，目录删除失败保留清单与日志，删除后中断由下一条命令完成注销（删不动就阻止其他命令）；删除目录失败保留清单条目可重试。`launch` 启动壳并登记 `shell_pid` 在同一清单锁内核对 `instance_id` 与 `stopping`，代次变了或正在停止就不启动；登记失败会终止刚启动的壳。`profiles.json` 含关闭 token，临时文件创建时即按 `0600` 写（后续 chmod 仅作旧临时文件兜底），POSIX 上正式文件为 `0600`；Windows 依赖 `%LOCALAPPDATA%` 的每用户 ACL（共享自定义 root 需自行限制）。
- 端口交接（就绪提交或 owner 换代交接）先写 `.ports-<name>.json` 日志（`name`/`instance_id`/`build_id`/`launcher_pid`/`launcher_token`/`ports`）再写 Electron 配置和清单 `ports`。提交时用观察到的就绪记录 launcher pid（Windows venv 包装进程时为记录 `parent_pid`）在清单锁内核对当前 `pid`/`pid_token`，同时核对实例与期望 owner；若只是 launcher PID 尚未登记则释放锁短暂等待（CLI 的 3 秒 owner fallback 在就绪后刷新期望 owner），已登记身份不符说明 owner 已换了一代，放弃旧端口提交且不调用会停止后继的清理，也不把这次失败当成实例已退出。`_write_electron_ports` 读取 `core_config.txt` 时只在文件不存在时用空对象，读/解析失败会抛 `OSError` 并保留原文件，不再覆盖其它 Electron 设置。恢复时，只有日志与清单都有完整 launcher 身份且不一致才确认换代：不重放旧端口，改用清单最后提交的 `ports` 修复两份 Electron 配置后丢弃日志；身份资料不全（旧版日志，或原 launcher 已退出、owner 清掉 pid/token 但仍留 `instance_id`）不能证明换代，保留日志，只有当前就绪记录仍报告同一组端口时才补写，否则等下一次就绪或 `stop` 清掉 `instance_id` 后按 `build_id` 恢复；旧代/profile 已删除则按清单端口修复配置后丢弃；日志不可读/格式错误仍阻止命令。日志删除失败只告警并保留，不再终止常驻 owner。`stop` 遇到有效日志重放失败时不阻塞停止：先停已验证进程，停后再重试，仍失败则保留日志并继续（损坏日志/身份未知进程仍拒绝），因此 `stop all` 不会因某个 profile 的端口文件被占用而停不掉其它 profile；`status` 遇到同样情况也只警告，照常显示实例和实际端口。
- owner 读取 launcher stdout 的 `NEKO_EVENT storage_migration_restart`（`relaunch == "owner"`）作为存储重启委托信号，并兼容 `root_state.json` 的旧 restart 标记；否则迁移成功写回 `normal/completed` 时 owner 不会认领重启。事件里的 `layout` 会覆盖换代环境的 selected/anchor/cloudsave 根，同时保存新的 `storage_selected_root`：否则迁移已完成、下一次 launcher 又回到旧根。即便 owner 在写清单前中断或清单写失败，下一次 CLI `launch` 也会从 anchor 的 `state/storage_policy.json` 读取已提交的 `selected_root`（只有 policy 读不到、空值或相对路径才退回清单缓存；已提交绝对路径不存在或无法探测时在启动后端前报错）。仅剩 `root_state` 重启标记、owner 没收到 `layout` 事件时，owner 在下一代也会重新读取该 policy 并重建环境。
- 启动不再无条件删除 `runtime/launcher.json`：旧记录可能属于活跃实例，由 launcher 取得单实例锁后自行清理/覆盖；就绪判断只接受带本次新 `NEKO_INSTANCE_ID` 的 `ready` 记录。
- `local_visit_server.py` 的 LiveKit JWT 带 `canPublishSources`：默认（`--audio-bridge` 关）host 为 `canPublish:false` / `[]`，guest 仅 `["camera"]`；启用 `--audio-bridge` 后 host 才允许 `["microphone"]`、guest 为 `["microphone","camera"]`，两侧都不能发布屏幕共享或 host 视频；取消邀请/房间到期不会 DeleteRoom 或踢已入房连接。取消前只读调用 LiveKit `RoomService.ListRooms` 看 `num_participants`，并对非空房间调用 `ListParticipants` 核对参与者里是否有该房 guest 的 `vid`（只有 host 不算 guest 入房）：guest 在房（或此前已确认入房）时单房取消返回 409 `guest_joined`、批量清理保留该房；未入房（包括只领过 guest 凭证）仍可撤销；单房查询失败返回 503 `livekit_unavailable` 且不改房间；批量按房间判定失败，只把失败房间保留 unknown（不改动），其他可独立判定的待邀请仍取消并返回 503 带 `cancelled`/`unknown`（`ListRooms` 失败则所有需查询的候选都 unknown）。网络查询在 worker thread 中执行，批量清理把候选中房间一起查询，不阻塞事件循环；探测返回后按当前时钟重查结束状态，跳过/拒绝已被并发请求结束的房间，不覆盖 `ended_at`；探测前候选若原本没有 guest，而在等待探测期间被并发签发 guest 凭证（不在原查询目标里），本轮不取消该房并返回 503 `cleanup_incomplete` 让调用方用新快照重试（重试时按 guest-vid 证据判断），避免把 guest 已在房的房间误结束。批量清理要求请求与房间的 `X-Client-Id` 都非空且相等，不信任调用方传来的活动列表；一次最多结束 100 个，超过时先结束 100 个并返回 503 `cleanup_incomplete`（`cancelled:100`），调用方重试到清理返回 200 才算完成。新建 host 房间会先把签发过的 `visit_id` 以 0600 原子持久化到数据目录的 `visit_seen_rooms.json`（写失败返回 503 `storage_unavailable`，不创建房间/邀请），重启后同 id 再建房返回 409 `role_taken`，旧转录/举报回执不会命中同 id 的新房间；旧回执一般 404 `unknown_visit`。`visit_seen_rooms.json` 只有不存在才算首次启动，已有文件为空/JSON 损坏/结构错误/含无效条目时启动报错退出并保留原文件；同一个 `--data-dir` 同时只允许一个服务进程，启动时对 `.visit_server.lock` 加独占锁，第二个进程明确报错退出，独占锁随服务关闭释放（锁文件保留在数据目录）。无 `name` 的自定义账号显示名为 `Local user <uuid前8位>`，不会回退成 token；启动公告对与 token 相同的名字也做保护。已签出的 JWT 在自身有效期内仍可能入房；本地替身没有持续 join 事件，空档内短暂入房离开可能漏记。同一账号下 `X-Client-Id` 的归属无法独立证明：本地替身只有两个固定账号，知道同账号另一安装 client id 的调用方可以取消它尚未入房的房间，真正的安装隔离需要客户端提供可验证的设备凭据/签名，超出本地替身范围。启动输出不再打印 bearer token。私钥、server_secret、账号表、占位文件和 session 文件以 `0600` 创建并原子替换，数据目录先设 `0700`，权限收紧失败不替换目标文件；`.visit_server.lock` 是直接打开并保持原位、用同一文件描述符持锁的 `0600` 文件，不做原子替换（否则 POSIX 上不同进程可能锁不同 inode）；Windows ACL 仍由目录继承/自定义目录自行限制。
- 插件端口（48916）与 ZMQ 端口（48961-63）不随实例配置变化，由 launcher 自动回退到空闲端口（如 48919 / 48964-66）；后续可以把它们也纳入实例配置，避免后启动实例的端口不可预期。
- 打包版：`launch` 目前面向源码 `.venv`；打包版需指向后端 exe 或由 launcher 直接支持 profile。
- 每实例仍是完整后端（即使只加载一个角色）：多开前先评估内存。
- 每实例的 `Steam` 账号/云存档是环境级共享（副实例可用 `NEKO_CLOUDSAVE_DISABLED=1`）；`NEKO_DO_NOT_TRACK=1` 可关遥测。
- 非默认端口上写死 48911 的集成（如浏览器扩展共看）不保证可用。

## 4. 本地串门

### 4.1 `scripts/local_visit_server.py`

仅绑定 `127.0.0.1`（默认 48990）的独立 FastAPI 服务，实现客户端会调用的子集：`GET /api/users/me`、`GET /api/visit/pubkeys`、`POST /api/visit/credentials`（host/guest）、`GET /api/visit/invites/{code}/preview`、`POST /api/visit/rooms/{id}/cancel`、`POST /api/visit/rooms/pending/cancel`，以及 transcripts / history / details / reports 的本地兜底。

- 身份：默认两个本地用户 `local-dev-1`（uuid `1111…`，Mochi）与 `local-dev-2`（uuid `2222…`，Mint）；`--users` 可替换；
- `visit_uid = HMAC-SHA256(server_secret, 用户 uuid)[:24]`；`vid = role 首字母 + '_' + sha256(visit_uid + '|' + visit_id)[:24]`；
- 身份票用 `main_logic.visit.identity.mint_ticket`；`kid` 默认 `local1`（不能用保留的 `dev`）；host TTL 3000 s / guest 2400 s 等字段满足 `_parse_credentials` 的严格校验；
- LiveKit JWT 为 HS256（`iss=api key`, `sub=vid`, `video`/`grants` 同对象），默认 `devkey`/`secret`（`livekit-server --dev` 的占位密钥）；房名带由该数据目录已保存的 `server_secret` 派生的命名空间（`neko-visit-<secret-hash>-<visit_id>`），同一 LiveKit 上不同 data-dir（即使两台机器路径相同）的服务不会重名，不能互相签发对方房间的 LiveKit 凭据，`ListRooms`/`ListParticipants` 也使用同一房名；该命名空间不是访问控制：默认 `devkey`/`secret` 是公开开发凭据，能访问该 LiveKit 的调用方可签出实例级 token，影响共享实例上的其他测试房间及其元数据，列表/监听权限也随实例共享；必须把 LiveKit 本身限制在可信测试边界内，或更换默认凭据并按信任边界隔离实例；`canPublishSources` 在服务端限制媒体来源：默认关 `--audio-bridge` 时 host `canPublish:false`/`[]`、guest 仅 `["camera"]`，启用后 host 才允许 `["microphone"]`、guest 为 `["microphone","camera"]`；取消/到期不会踢已入房连接；
- 同账号自邀返回 403 `self_invite`；邀请码 10 位 base32、600 s。
- 本地服务没有持续 vendor 入房事件；取消前只读调用 `RoomService.ListRooms` + `ListParticipants`，按该房 guest 的 `vid` 是否在参与者中判断入房（只有 host 不算，positive 会记住该房间），查询在 worker thread 执行且批量候选一次一起查询；探测返回后按当前时钟重查结束状态，并发结束的房间跳过/拒绝且不覆盖 `ended_at`：单房取消遇到 guest 入房/已确认入房 → 409 `guest_joined`；未入房（包括只领过 guest 凭证）仍可撤销；单房查询失败 → 503 `livekit_unavailable` 且不改房间；批量按房间判定失败，只把失败房间留 unknown，其他可独立判定的待邀请仍取消并返回 503 带 `cancelled`/`unknown`。批量清理按同样的 guest-vid 证据保留活动房、撤销未入房邀请；要求请求与房间 `X-Client-Id` 都非空且相等，不信任调用方活动列表，一次最多结束 100 个，超过时先结束 100 个并返回 503 `cleanup_incomplete`（`cancelled:100`），需重试到清理返回 200。新建 host 房间先把签发过的 `visit_id` 原子持久化到 `visit_seen_rooms.json`（0600；写失败返回 503 `storage_unavailable`且不建房），重启后同 id 建房返回 409 `role_taken`，旧回执不会命中新房间。同一 `--data-dir` 只允许一个服务进程（`.visit_server.lock` 独占锁，第二个进程明确报错退出）；已存在但为空/损坏/结构错误/含无效条目的占位文件会让启动报错并保留原文件。同一账号知道另一安装 `X-Client-Id` 的调用方仍能取消该安装未入房的房间；本地替身无法独立验证 client id 归属，要真正隔离需客户端设备凭据/签名协议。已签出的 JWT 仍可能到自身过期前入房；本地替身不调用 DeleteRoom/踢人。
- 私有文件：`--data-dir` 与 `--write-session` 的 `NEKO_USER_DATA_DIR` 先设为 `0700`；私钥、`server_secret.hex`、`visit_accounts.json`、`visit_seen_rooms.json`、`social_session.json` 以 `0600` 创建并原子替换，权限收紧失败不替换正式文件；已有权限过宽的密钥/账号文件先收紧。`.visit_server.lock` 保持原位、直接打开并以同一个文件描述符加锁（`0600`），不做原子替换。Windows 上 `chmod` 不改变 ACL，自定义目录需自行限制访问。
- **仅开发/本地**：固定 token、内存房间、无配额/封禁/跨区/限速，不调用 LiveKit API 删房；不要把固定 token 的服务暴露到局域网。转录上传只记完成回执、不保存正文，举报只记内存编号、不保存原因/证据；客户端会把回执当作已接管而清掉本地待传文件，需要保留时请接真实 Servers 或自行另存。指向它后其它社区功能（云存档等）会失败，只应在专门 profile 里使用。

### 4.2 客户端侧需要的本地配置（不改代码）

- 两个隔离 profile 各放一份 `social_session.json`：`NEKO_USER_DATA_DIR` 存在时读 `<userData>/social_session.json`，否则读数据根下 `social_session.json`；字段为 `token`、`baseUrl`（与 `NEKO_SOCIAL_BASE_URL` 同源）、`local_user_id`（= `/api/users/me` 的 `user.id`）、`auth_source: "oauth"`；工具可用 `local_visit_server.py --print-session-config <token> --write-session` 生成；打印的 legacy 路径通过只读 `peek_app_docs_dir()` 探测（拿不到为 `null`），不会构造 `ConfigManager` 或改动日常数据目录。
- 启动两个实例时设 `NEKO_SOCIAL_BASE_URL=http://127.0.0.1:48990`、`NEKO_VISIT_DEV_LIVEKIT_URL=ws://127.0.0.1:7880`；不要设 `NEKO_VISIT_DEV_KEYFILE`；不设 `NEKO_BEHIND_PROXY`；有 `HTTP_PROXY` 时保证 `NO_PROXY` 含 127.0.0.1。
- 用户设置里 `visitEnabled` 默认关：打开（设置页，或 `POST /api/config/conversation-settings {"visitEnabled":true}`，需 `Origin` + `X-CSRF-Token`，令牌取自 `/api/config/page_config` 的 `autostart_csrf_token` → 来自 `config.AUTOSTART_CSRF_TOKEN`）。
- 角色需要已确认的串门人设 `config/visit_persona/<character_uid>.json`（`reviewed: true`）。
- 其余走现有流程：`POST /api/visit/rooms` → `GET /api/visit/rooms/current?catgirl=...` 拿邀请码 → guest `preview`/`join` → host `accept`。

### 4.3 单机语音：回声的原因与默认策略

- 每句台词**只在说话方合成一次**（各自 `speech_id` 不同）；但串门的设计是说话方实例本地播放自己的 TTS（`static/visit/voice-relay.js`），而对端实例在 `remote_audio{on:true}` 时把经 LiveKit 收到的同一条音频用外部语音通道再播一次。
- 于是**同一台机器上的两个实例**会各自播放"自己的猫 + 对方的猫"，每句被播两遍 → 听感是回声。另一台机器串门时每台设备只播一次。
- 因此 `local_visit_server.py` **默认不返回 `publish:{audio:true}`**（客户端按 `publish.audio != true`：不发也不收语音轨，两侧只播本地 TTS）→ 单机每句恰好响一次。要在两台机器上互相听到对方 TTS 时，启动加 `--audio-bridge` 才返回 `publish:{audio:true}`。注意 `visitVoiceEnabled=false` 是另一回事（本侧全场静音，不发也不播），不能用来消回声。
- 音色：两个角色建议配不同 `_reserved.voice_id`（免费线路可选 `config/api_providers.json` 的 `free_voices`，如 `yui_cn`=YUI（中文）、`gentleMaiden`=温柔少女）。音色不同**不能**消除回音（回音是播了两遍），只是便于分辨两只猫。

### 4.4 开场白同时开口（现有设计，未改）

- 两侧激活后都会调用 `start_opening_line()`（`services/visit/runtime/session.py`、`talk.py`），设计稿 §3.6.3 第③条明确「开场双方 `rt==""` 的两句并存（豁免）」；之后按 `reply_to` / `tail_ms` / 间隔轮流。
- 这是现有设计；本次改动没有改这部分行为。

## 5. Steam 版（已安装发行版）怎么用

Steam 版（AppID 4099310）安装目录一般是 `<Steam 库>\steamapps\common\n.e.k.o`（本机 `C:\Program Files (x86)\Steam\steamapps\common\n.e.k.o`）：

- `N.E.K.O.exe` —— Electron 桌面壳（0.9.1-rc4）；
- `resources/bin/projectneko_server.exe` —— 打包的 Python 后端（Nuitka，约 555 MB，合并模式）；
- `resources/app.asar` —— 壳的 JS。这里只读解包 `src/main.js` 看了看行为；**不要修改安装目录**——Steam 更新会覆盖，壳也不在本仓库。

壳对多开已有的支撑：

- `NEKO_USER_DATA_DIR` 在 `app.requestSingleInstanceLock()` **之前**被 `app.setPath('userData', …)`；不同 userData 的壳可以同时运行。
- 壳读 `<userData>/core_config.txt`（用户配置优先，回退安装目录 `resources/core_config.txt`）里的 `customPorts` / `customUrls`；`customPorts` 决定它扫描/连接哪组端口，并写到 `<userData>/port_config.json`。
- 启动后端时壳给子进程注入 `NEKO_USER_DATA_DIR = app.getPath('userData')` 和它自己的端口组；若该端口组上已有一个完整、实例签名一致的后端，壳 **attach** 到它（`Existing N.E.K.O backend found, reusing.`），不启动自带的 `resources/bin/projectneko_server.exe`；否则才启动自带后端。
- Steam 版默认的数据根是 `%LOCALAPPDATA%\N.E.K.O`，壳的 userData 是 `%APPDATA%\N.E.K.O`（Windows）。

Steam 版的三种可用组合：

| 组合 | 做法 | 说明 |
|---|---|---|
| **Steam 版壳 + git 版后端**（内测 fork 改动，不重打包） | `multi_instance.py launch <profile> --shell "<Steam 库>\steamapps\common\n.e.k.o\N.E.K.O.exe"`：先按 profile 起 git 后端（`.venv` 的 `launcher.py`），再以该 profile 的 `NEKO_USER_DATA_DIR` 启动 Steam 壳；壳在 `customPorts` 的端口上发现健康后端就 attach，不启动自带 exe | 页面、角色、本地串门都能跑 |
| **Steam 版壳 + Steam 版后端（纯多开）** | 同样给每个 profile 独立 `NEKO_USER_DATA_DIR` + `core_config.txt` 的 `customPorts` + 数据根 + 锁目录；每个 profile 让壳启动自带后端（或直接 `launch` 时不预起 git 后端） | 多个 Steam 版实例（各一壳一后端）可同时运行，端口各自独立 |
| **Steam 版单实例（原样）** | 从 Steam 照常启动，即单个角色桌宠 | 原版行为 |

Steam 版多开的硬注意点（纯 Steam 版后端同样适用）：

- **每个实例必须独立 `NEKO_USER_DATA_DIR`**。共用默认 `%APPDATA%\N.E.K.O` 时，第二个壳的单实例锁拿不到（会退出并聚焦已有窗口），登录态、窗口位置、端口配置也共用。
- 每个 profile 的 `core_config.txt` 要有**不同**的 `customPorts`（`multi_instance init` 已生成）；如果仍是默认 48911 等而那里已有健康后端，壳会 attach 到它，而不是起新实例。
- 数据根（`NEKO_STORAGE_SELECTED_ROOT` = `NEKO_STORAGE_ANCHOR_ROOT`）和锁目录（`NEKO_RUNTIME_STATE_DIR`）同样要独立；新数据根要有 `state/storage_policy.json`（见 §3）。
- 插件端口（48916）与 ZMQ 端口（48961-63）不跟随实例配置，由 launcher 自动回退。
- Steam 环境级共享：Steam 账号 / Steamworks 是环境级（两实例会同时初始化同一个 AppID 4099310）；云存档并发行为需自行确认，副实例建议 `NEKO_CLOUDSAVE_DISABLED=1`；`NEKO_DO_NOT_TRACK=1` 关遥测。
- 版本混用：不同版本的壳与后端混用时要自行确认（新壳调到后端不存在的接口会报错）；若遇到，走官方发版路线（壳 + 后端一起更新），或把后端重新打包进 Steam 版目录（属发版工作）。
- 工具只写 profile 目录（默认 `%LOCALAPPDATA%\N.E.K.O-instances`）和各 profile 的 `data/userdata/runtime`，**不写 Steam 安装目录**。

Steam 版要内置这些功能还需要：

- 改壳（`N.E.K.O.-PC`）：在 Electron 下放开「在新窗口打开」/固定角色页，或多角色窗口/多开入口；能按 profile 传递 `NEKO_USER_DATA_DIR` 与端口配置。
- 改启动器/打包版：让多开管理器能从 Steam 安装目录定位 `N.E.K.O.exe` 与后端并管理 profile（当前 `multi_instance.py` 的 `launch` 面向源码 `.venv`）。
- 若本地串门成为随包功能：发布包需带或引导安装 `livekit-server`；本地 Visit Servers 的安全边界要评审（固定 token、仅回环）。

## 6. 接进产品（内置/发布）时可以做的

1. **多开入口**：把 `multi_instance.py` 的逻辑并入官方启动器/设置页（"按角色启动实例"/"多开"），打包版能定位后端；每个 profile 预置存储策略并裁剪到单角色。
2. **桌面壳**（不在本仓库）：放开 Electron 下角色卡的「在新窗口打开」/固定角色页（当前被隐藏：`static/js/character_card_manager/card-list-and-panel.js`），或提供多窗口/多实例入口——现在是一个壳进程只有一个 Pet 窗口，多桌宠靠多开壳实例。
3. **本地串门成为可选正式模式**：设置或启动参数自动起本地 Visit Servers + 本地 LiveKit、自动写本地身份、自动准备人设与 `visitEnabled`；串门面板加邀请码/本机互串 UI 入口（本地模式下好友列表为空，目前只能走 API）。需要安全评审（固定 token、无配额，只应回环）。
4. **端口可预测**：让 `USER_PLUGIN_SERVER_PORT` 与 ZMQ 端口跟随实例配置（现在只自动回退）。
5. **文档**：`scripts/*.md` 的用法可以并入开发者文档；本记录挂在 `docs/design/` 索引。

## 7. 相关文件

- 工具：`scripts/multi_instance.py`、`scripts/local_visit_server.py`
- 用法：`scripts/multi_instance.md`、`scripts/local_visit_server.md`
- 测试：`tests/unit/test_local_visit_server.py`、`tests/unit/test_multi_instance.py`
- 相关设计：[串门基础设施](/design/visit-infrastructure)、[串门 Servers 契约](/design/visit-servers-contract)、[猫形态串门](/design/cat-form-visits)
- 调试入口：`docs/contributing/developer-notes.md` 的「Neko visit: local development loopback」
