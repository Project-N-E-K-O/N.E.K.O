# multi_instance.py — 同机多实例 / 多角色并行

`scripts/multi_instance.py` 在一台机器上创建并管理多个**互相隔离**的 N.E.K.O 实例（每个实例固定一个角色，也就是"一个角色一只桌宠"）。它只做编排，不改 N.E.K.O 核心逻辑：隔离依赖后端本来就支持的 `NEKO_*` 环境变量。

要点：
- 每个 profile 独立数据根、运行锁目录、Electron userData、端口组；
- Steam 版壳读 `<userData>/core_config.txt` 的 `customPorts`；该端口组上已有完整后端时壳会直接 **attach** 到它，不再启动自带的 `projectneko_server.exe`；
- 主端口组按配置隔离；插件端口 / ZMQ 端口冲突由 launcher 自动回退（后启动的实例会被分到 48919 / 48964-66 之类的备用端口）。

## 一个 profile 是什么

```
<root>/<name>/
  data/        # 数据根：config/ memory/ plugins/ live2d/ vrm/ ... + state/storage_policy.json
  runtime/     # NEKO_RUNTIME_STATE_DIR：单实例锁 launcher.lock / launcher.json
  userdata/    # NEKO_USER_DATA_DIR（Electron）：core_config.txt（customPorts）、port_config.json 等
  logs/        # launcher.out.log / launcher.err.log（launch 时写入）
```

`<root>` 默认：Windows `%LOCALAPPDATA%\N.E.K.O-instances`；macOS `~/Library/Application Support/N.E.K.O-instances`；Linux `$XDG_DATA_HOME/N.E.K.O-instances`（或 `~/.local/share/...`）。清单在 `<root>/profiles.json`，用 `--root` 可换。profile 名必须是 1–32 位 `[A-Za-z0-9_-]`，首字符必须是字母或数字，且 `all` 是保留字（`launch all`/`stop all` 表示全部 profile），`init all` 会被拒绝。

`init` 会：
1. 从 `--from-data` 复制 `config/` 里的 `core_config.json`（含 API Key/模型设置）、`user_preferences.json`、`voice_storage.json`（如存在）和 `characters.json`，并复制订阅配置 `state/subscriptions.json`（订阅计划/档位/API key，如存在）；不传 `--from-data` 时配置默认读日常数据根（Windows `%LOCALAPPDATA%\N.E.K.O`）的 `state/storage_policy.json`：有绝对路径且可用的 `selected_root` 就用它（用户在应用里搬过存储位置）；**只有策略文件不存在或没有 `selected_root` 字段时才退回日常数据根**；策略文件不可读/JSON 无效或顶层不是对象、`selected_root` 为空/非字符串/非绝对路径/目录不存在或无法访问时都直接报错退出（提示修复策略/恢复目录或显式传 `--from-data`，不会悄悄改用旧数据根，也不会在 `--force` 时先停掉旧实例）；**订阅文件跟着锚点目录走，不跟 `selected_root`**：不传 `--from-data` 时优先读日常数据根 `state/storage_policy.json` 里的绝对 `anchor_root`（它由存储策略/环境变量决定，可能不是日常数据根），没有这一字段或不是绝对路径才退回日常数据根；从该锚点的 `state/subscriptions.json` 复制，而不是从 `selected_root/state/` 复制（显式 `--from-data` 时从该来源的 `state/` 复制）。最终采用的来源会打印在 `source :` 行；
2. 把 `characters.json` 的 `猫娘` **裁剪为只有一个角色** 并设 `当前猫娘`（`--keep-roles` 可关闭裁剪）——每个实例只加载这一个角色，省内存；新角色请先在日常数据里配好，再用新名字 `init` 一个 profile；`init --force` 会从头重建已有 profile（先校验来源/角色/端口，再停掉在跑的该 profile 并等它退出，再重建目录），**该 profile 已有聊天记忆，或记忆目录读不了、搬迁后的数据盘没接上、该 profile 的策略文件缺失/损坏而无法确认时，默认拒绝**，备份后加 `--discard-memory` 才会丢弃记忆继续重建；
3. 拒绝覆盖**未登记在清单里**的同名已有目录（`--force` 也不绕过；请自行移走/删除），并拒绝来源目录位于目标 profile 目录内、或 profile 目录位于来源目录内的路径组合；
4. 写入 `data/state/storage_policy.json`（`first_run_completed: true`、`anchor_root = selected_root = data`）。**没有它，全新数据根会卡在 `selection_required` 的 limited-mode**（弹出存储位置选择，业务接口 409）；
5. 按 `49111 + 100n` 选一组空闲端口：`MAIN_SERVER_PORT` / `MEMORY_SERVER_PORT` / `TOOL_SERVER_PORT` / `USER_PLUGIN_SERVER_PORT`；显式 `--port-base` 必须让 `base..base+5` 落在 `1..65535`，且不能与已登记 profile 的端口块重叠（`--force` 重建自身除外）、这四个端口都要空闲；自动选择到 65535 还没有空块会明确报端口耗尽。资源复制先在临时目录完成，写完清单才切换目录；暂存树从第一个 `mkdir` 起为 `0700`，配置复制以 `0600` 创建目标文件后再写入内容（避免 API Key 短暂落到其他本机账号可读的暂存副本），最终 profile 目录保持 `0700`；重建时目录切换/清单提交在清单锁内，并在切换前写 `.rebuild-<name>.json` 日志（含旧目录备份/新目录暂存/新 `build_id`，暂存/备份路径带本次 `build_id`）。进程在切换中途被杀后，下一条命令会自动恢复：只有清单仍属于旧构建才回滚到旧备份并清掉暂存；回滚前若清单里仍有存活/身份未知的进程会中止并保留备份与日志；已提交的清掉备份和暂存；清单已删除或被另一代重建时只清理本次遗留，不会复活旧目录（旧格式日志缺 `old_existed` 且清单已消失时直接中止，不推断回滚）；**日志不可读/格式无效、回滚失败、目录（目标/备份/暂存）清理不完整都会直接报错并阻止这条命令继续**（保留备份和日志，修好文件系统问题后重试）；首次 init 若清单保存失败且未登记的临时安装目录删不掉，同样保留日志供下次恢复重试；`stop` 遇到被已验证存活进程阻断的重建/删除恢复时会先放行本次停止，停止成功后自动重试恢复（身份未知的进程仍拒绝）；成功清理后只在清单锁内、且日志仍属于本次 `build_id` 时才删除日志，避免两个并发 `init --force` 互相删日志；`init` 取得清单锁后会先解析该 profile 尚待恢复的重建/删除日志并重新读取清单，再写自己的日志，避免覆盖旧日志使备份成为孤儿；
6. 生成 `userdata/core_config.txt`（从日常 Electron `core_config.txt` 复制模板，替换 `customPorts` / `customUrls=null` / `apiBaseUrl`）与 `port_config.json`；
7. 可选 `--copy-assets` 复制 `live2d/ vrm/ mmd/ pngtuber/ character_cards/ card_faces/ avatar_tools/` 以及本地创意工坊模型 `workshop/`；同时复制 `config/workshop_config.json`（如存在）和配置引用且位于来源数据根内部的目录（例如 `user_mod_folder=<来源>/mods`、`user_workshop_folder`），其中指向来源数据根内部的路径改到新 profile 的最终 `data/`（不是暂存目录），外部路径保持原样；配置无效，或配置的目录是来源数据根本身、`config/`、`state/`、`memory/`（会把来源的配置和记忆一起带过去）时，在停止旧实例和复制资源之前就报错；内置模型（yui-lolita 等）自带，只有自建/导入的模型资源才需要复制；
8. 可选 `--visit-persona "文本"` 为该角色写一个已确认的串门人设（`config/visit_persona/<character_uid>.json`，`edited=true, reviewed=true`）；没有角色 UID（旧配置）、UID 不是 32 位小写十六进制或 `--keep-roles` 时跳过。

注意：**记忆不复制**（每个 profile 的记忆从空白开始，重建也一样，所以 `init --force` 遇到已有记忆会先拒绝）；配置/人设是快照，之后不会自动同步回主 profile。

## 命令

```bash
# 在仓库根（已 uv sync、build_frontend）
uv run python scripts/multi_instance.py init momo --role MOMO
uv run python scripts/multi_instance.py init yui  --role YUI --visit-persona "我是 YUI，一只嘴硬心软的猫娘，喜欢游戏与日常。"
uv run python scripts/multi_instance.py status
uv run python scripts/multi_instance.py launch momo --open-browser
uv run python scripts/multi_instance.py launch all --shell "C:\Program Files (x86)\Steam\steamapps\common\n.e.k.o\N.E.K.O.exe"
uv run python scripts/multi_instance.py stop all
uv run python scripts/multi_instance.py remove momo
```

- `launch` 用 `.venv` 的 python 起 `launcher.py`（`--python` 可指定别的解释器/打包入口），设置：`NEKO_<PORT>`×4、`NEKO_STORAGE_SELECTED_ROOT/ANCHOR_ROOT`、`NEKO_RUNTIME_STATE_DIR`、`NEKO_USER_DATA_DIR`（= profile 的 `userdata`，这样 `social_session.json`/壳都落在这里）、`NEKO_DO_NOT_TRACK=1`、`NEKO_CLOUDSAVE_DISABLED=1`（`--allow-cloudsave` 可关掉这条；同 Steam 账号多实例不建议开云存档；旧版留在“文档”目录里的角色和记忆不会被并进 profile，只有用户日常使用的数据目录才会接收）、`NEKO_OWNER_RELAUNCH=1`，以及 CLI 生成的 `NEKO_INSTANCE_ID`、owner 随机生成并记入清单的 `NEKO_RUNTIME_SHUTDOWN_TOKEN`（token 不走命令行参数）和 owner 自己的 pid `NEKO_OWNER_PID`（Windows 的 venv 会在中间多一层 `python.exe`，不给的话 owner 被单独结束后后端会留着没人管）。`NEKO_STORAGE_SELECTED_ROOT` 每次启动都会先读 profile 的 anchor 目录下 `state/storage_policy.json` 里已提交的绝对 `selected_root`（只有 policy 读不到、空值或不是绝对路径时才退回清单缓存 `storage_selected_root`，再退回 `data_root`）；如果已提交的绝对路径不存在或无法探测，命令会在启动后端前以 `committed storage root is unavailable: ...` 报错退出，不会悄悄退回旧数据根；`NEKO_STORAGE_ANCHOR_ROOT` 仍是 `data_root`；传进来的 `NEKO_STORAGE_CLOUDSAVE_ROOT` / `NEKO_STORAGE_RUNTIME_LAYOUT` 会先被清掉，避免继承外层残留。`--shell` 复用同一套 profile 隔离环境（`NEKO_<PORT>`、存储/运行/用户目录、串门地址、云存档/遥测开关、`NEKO_OWNER_RELAUNCH=1`），但**不带 `NEKO_RUNTIME_SHUTDOWN_TOKEN`**，也不会继承调用方环境里残留的 `NEKO_INSTANCE_ID`/token，避免桌面壳误关后端或连到别的实例。
- **就绪判断**：不删旧 `<runtime>/launcher.json`（旧记录由 launcher 取得单实例锁后清理/覆盖，无条件删除可能删掉别的活跃实例记录）；等 launcher 写出 `state: "ready"` 且 `instance_id` 等于本次生成值的运行记录，再用记录里的**实际主端口**请求 `/health`，返回的 `instance_id` 也一致才报告就绪（`--wait` 秒，默认 120）。本机探测不走 HTTP_PROXY。就绪后把实际端口（含插件端口回退）写回清单的 `ports`、`userdata/core_config.txt` 的 `customPorts` 和 `port_config.json`；浏览器地址和 `status` 用同一组实际端口。其它实例占着预设端口时 launcher 会换端口/attach，这里不会误认成当前 profile。
- **`launch` 非 0 不代表实例已退出**：端口提交时若 launcher 已换代、等待 owner 登记 launcher PID 超时，或写 Electron 端口配置失败（`OSError`）等情况，CLI 会保留当前实例和端口交接日志并返回非 0；此时后台 owner/后端可能仍健康运行（可能在备用端口），但清单/Electron 配置可能仍是旧端口且桌面壳未启动。先运行 `status`（会用匹配 `instance_id` 的就绪 `runtime/launcher.json` 实际端口）核对，需要重启时先 `stop <name>` 确认实例停掉后再 `launch`，不要把 CLI 的失败当作后端已退出。
- **端口交接日志**：写 `core_config.txt` / `port_config.json` 和清单 `ports` 之前，先在 root 写 `.ports-<name>.json`（`name`/`instance_id`/`build_id`/`launcher_pid`/`launcher_token`/`ports`），三处写完再尽力删除。`launcher_pid`/`launcher_token` 是产生这批端口的 launcher 身份：提交时用就绪记录里的 launcher PID（Windows venv `python.exe` 包装进程时同时接受记录里的 `parent_pid`，对应清单登记的 `pid`/`pid_token`）和期望的 owner 身份在清单锁内核对当前登记；如果实例和 owner 仍匹配、只是清单还没有登记新 launcher PID（首代 owner 先登记自身再登记 launcher），释放清单锁并在 5 秒内有期限重试等待登记（若启动时 3 秒 owner 登记超时用过包装进程 fallback，CLI 会等就绪后重新读取 helper 已登记的 owner 身份，不把 fallback 到真实 owner 的替换当成换代）；已经登记但 launcher 身份不符说明 owner 已换了一代（`instance_id` 沿用），放弃这次旧端口提交并由后继完成交接，CLI 不调用会停止当前实例的清理。若 owner 或 CLI 在写入中间中断，下一条命令（`main()` 在执行任何子命令前）读取日志：日志与清单都有完整 launcher 身份且不一致，确认是后继，不重放旧端口，改用清单最后提交的 `ports` 恢复两份 Electron 配置后删除日志；身份资料不全（旧版日志没有 launcher 字段，或原 launcher 已退出、owner 清掉 pid/token 但仍留 `instance_id`）不能证明换代，保留日志，只有当前就绪记录仍报告同一组端口（且清单登记的 pid 与记录 pid/parent 一致）时才补写配置与 `ports`；否则保持原样，等下一次就绪或 `stop` 清掉 `instance_id` 后按 `build_id` 恢复。profile 已删除、实例或构建已换则按清单最后提交的端口修复 Electron 配置并丢弃日志；日志损坏/不可读则报错阻止命令。`_write_electron_ports` 读取 `core_config.txt` 时只在文件不存在时使用空配置，读/解析失败会抛 `OSError` 并保留原文件（不会丢掉其它 Electron 设置）。日志删除失败只告警并保留，不会终止常驻 owner。`stop` 遇到有效日志暂时无法重放时先停已验证进程，停后再重试，仍失败则保留日志并继续（损坏日志与身份未知进程仍拒绝），因此 `stop all` 不会被某个 profile 的端口文件占用卡住；`status` 遇到同样情况也只警告，照常显示实例和实际端口。
- **旧清单的进程标识**：macOS 新版 `ps -o lstart=` 标识带 `utc:` 前缀、固定 `LC_ALL=C`/`TZ=UTC`。旧版无前缀 lstart token 是写它的进程环境本地时区时间（未保存时区），而上一过渡版本也写过无前缀 UTC token；两者无法可靠区分，所以**无前缀 ps token 一律按身份未知处理**，不再用当前本地时区或 UTC 重新匹配，不会据此发信号。只有带 `utc:` 前缀的 token 才与当前 marked-UTC 查询比较（同为 `utc:` 格式但不匹配才视为 PID 复用）。启动标识查询失败（`ps` 超时/失败、Windows `OpenProcess` 权限不足等）同样按身份未知，不当作已退出；不过 Windows 上 `OpenProcess` 被拒绝时会用 `psutil` 的系统进程表创建时间兜底：与记录的 FILETIME 明显不同（相差超过 2 秒）才判 dead，时间接近或取不到仍为 unknown；只有 PID、没有 `*_token` 的旧记录也视为身份未知。身份未知的 PID 不会发信号，`stop`、`remove`（含 `--force`）、`init --force`、`launch`（含 `--force`）都会拒绝操作并报错，直到确认旧进程已退出、从清单里移除这些 pid 字段。`status` 会显示 `unverified`。
- **后台 owner 进程**：`launcher.py` 依赖父进程存活（父进程退出时它会自行停止），所以 `launch` 自己不会直接当它的父进程，而是起一个独立的后台 `_owner` helper 持有 `launcher.py`，等就绪后命令才返回；退出终端不会带走实例。Windows 上 owner 用 `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW` 启动（隐藏控制台）；不能用 `DETACHED_PROCESS`：它只让 owner 自己没有控制台，后代控制台程序（如 owner 用默认参数起的 `launcher.py`）仍会被系统分配新控制台窗口，而 `CREATE_NO_WINDOW` 的隐藏控制台会被后代继承（实测窗口列表不再新增控制台窗口）。owner/后端/壳的 pid 与启动标识（进程启动时间）都记在 `profiles.json`；macOS 用 `ps -o lstart=` 取启动标识时固定 `LC_ALL=C` 和 `TZ=UTC`，避免本地时区/夏令时改变文本。带 `--allow-cloudsave` 时修改存储位置会触发 launcher 退出重启；owner 读取 launcher 的 `NEKO_EVENT storage_migration_restart`（`payload.relaunch == "owner"`）作为明确委托信号（并兼容旧的 `state/root_state.json` 里 `restart_pending:`/`restart_rebind:` 标记）后拉起下一代替换 launcher（最多连续 5 次），并更新清单里的 pid/启动标识。事件 payload 里的 `layout` 会被带入下一代替换 launcher 的环境变量（`NEKO_STORAGE_SELECTED_ROOT` / `ANCHOR_ROOT` / `CLOUDSave_ROOT`），已提交的 `selected_root` 也会写回清单的 `storage_selected_root`，后续 `launch` 不会回到旧数据根。即使只有 `root_state` 重启标记、owner 没收到带 `layout` 的事件，owner 也会在拉起下一代前重新读取已提交策略、重建环境并保存新的 `storage_selected_root`；已提交的存储根不存在或无法探测时，环境重建会在拉起下一代替换 launcher 前明确报错，不会带着不可用根继续。owner 换代后同样等待运行记录 `ready` + `/health` 核对同一个 `instance_id`，再把后继 launcher 的实际端口写回清单与 Electron 配置（`core_config.txt` / `port_config.json`）；这样即使主端口变了，`status`/`stop` 也指向新端口。若首次等待超过就绪期限，owner 不会停在旧端口配置不管：只要后继进程还活着，它会继续重试运行记录 + `/health` 的实际端口交接（后继退出则停止重试并回收）。owner 把 launcher 的 stdout 转发进日志并解析事件，所以日志行为与原来一致。stdout 读取线程尚未退出时不在 owner 里同步 `close()` 管道，让它随继承的写端关闭异步退出，避免 `close()` 卡住读线程。
- **优雅停止**：`stop` / `launch --force` / `remove --force` / `init --force` 走同一套停止逻辑：先按记录的启动标识确认还是当初那个进程（避免 pid 复用误杀），再用 `X-Neko-Runtime-Shutdown-Token` + `X-Neko-Instance-Id` 调 `POST /api/runtime/shutdown`，等 launcher 完成有序关闭（最多 50 秒，覆盖 launcher 45 秒的清理预算）；请求失败/超时才回退到终止进程树（POSIX 只对确认是 session leader 的 owner/壳发组信号）。发关闭请求前先请求 `/health` 确认监听者正是 `service: main` 且 `instance_id` 匹配——端口在 owner 换代或清单过期后可能已属于别的进程，不能把关闭 token 发给未确认身份的监听者。`stopping` 标记只在清单锁内确认快照的 `instance_id`/`build_id`、owner/backend/shell/launch 进程身份与 `ports` 都没变后才写入；owner 可能先登记后继 PID 再提交新端口，若快照里的旧端口已变就放弃本次停止（不向旧端口发关闭请求、也不回退误杀），重新读取清单后再试；快照过期则放弃本次停止，不改新一代。停止查询角色状态时每个角色只查一次：任一 `alive` 尝试关闭，任一 `unknown` 就拒绝停止并保留记录，只有确认所有角色都 `dead` 才清空 pid/token；不会因第一次查询 alive、第二次查询暂时失败而把进程记录清掉。若后继 launcher 已 ready 但清单 `ports` 尚未提交，`stop` 会从 `runtime/launcher.json`（`instance_id` 一致、记录 PID 仍存活、`/health` 命中同一实例）取实际端口发优雅关闭请求，再走进程树兜底；不会因旧端口健康检查失败就强杀已就绪后继。优雅关闭请求被接受后的等待期间，进程查询临时失败（unknown）不会提前中断等待或转强杀，而是继续等到 50 秒超时；超时后最终状态仍 unknown 就保留记录并返回失败。启动壳的 `_spawn_shell_for_generation` 在同一清单锁内除了核对 `instance_id` 还会检查 `stopping`，停止期间不会登记新壳；`_owner_register`、`_owner_register_fallback` 与 `_commit_launch_ready` 也在清单锁内拒绝 `stopping`，停止开始后 owner 不能登记后继 launcher 或提交其端口；`_shutdown_profile` 在判断结果前会重新读取同代次清单的所有角色（owner/backend/shell，含身份未知进程），把停止期间新登记且仍存活的任何角色都计入 `still` 并返回失败，不会只补查壳而误报停止成功。owner（连同后端）、后端和桌面壳都会停掉并等它们真正退出，同时清掉 manifest 里的 token/instance_id。`stopping` 标记防止 owner 在停止过程中因存储重启再拉起新代。`init --force` 先校验来源/角色/端口，再停在跑的 profile 并重建目录；`remove` 不带 `--force` 时如果 profile 还在跑会拒绝删除。
- 桌面壳在独立会话/进程组里启动（POSIX 新 session，Windows 新进程组），停止时不会波及调用方所在的终端或其他进程；`profiles.json` 的每次更新都在跨进程文件锁内重新读取再写入，两个终端同时操作不同 profile 不会互相覆盖；在 Windows 上替换目标文件时若遇到其它进程（`status`/测试轮询）短暂打开文件导致的 `PermissionError`，会短暂重试后再报错；`stop` 遇到未知 profile 或停止失败返回非 0。
- `launch` 在写新 `instance_id` 前会核对清单条目仍在且没有待处理删除日志；写启动代次时在同一清单锁内重新核对预期 `build_id`/`instance_id`、是否有已验证或身份未知的记录进程、以及是否已有活动的启动预留，并在覆盖前检查重建/删除日志；同时把当前 CLI 进程的 `launch_pid`/`launch_token` 记为该代次的预留，两个并发 `launch` 不会清掉对方已登记的 owner/backend/shell 与关闭 token（预留进程退出后才会恢复）。`launch`/`stop`/`remove`/`init` 也会拒绝与仍在进行的启动预留并发。owner 登记自身/后端 PID 也在清单锁内核对条目仍存在、`instance_id` 匹配、`stopping` 为假且没有待恢复的重建/删除日志，不匹配立即退出（已启动的 launcher 会被终止且不写记录）。`launch` 的超时兜底登记同样核对 `instance_id`、重建/删除日志，并且不覆盖已经存活的 owner；代次已变化就放弃登记与后续等待。`launch` 在就绪提交时在清单锁内再次核对本次 `instance_id` 且拒绝 `stopping`，只有仍是本次启动且未在停止才把实际端口写回清单和 Electron 配置；启动壳与登记 `shell_pid` 也在同一把清单锁内再次核对 `instance_id` 与 `stopping`（代次变了或正在停止就不启动壳；登记前失败会终止刚启动的壳），不会写进其它代次的记录；失败清理只清理自己的代次。`remove` 在同一清单锁事务里先处理待恢复的重建/删除日志，并在删除前同时核对 `build_id` 与 `instance_id`（`--force` 只接受本次停止清空的 `instance_id`；并发重建/新启动代次都拒绝）；删除目录前先写 `.remove-<name>.json` 提交点：若删目录中途失败，清单条目和日志都保留并报错；若删完目录后在更新清单前中断，下一条命令会完成注销（删不动目录时阻止 launch 等命令继续）；删除目录失败（例如文件被占用）时保留清单条目并报错，可重试。`profiles.json` 的临时文件创建时即按 `0600` 写入（后续 chmod 仅作旧临时文件兜底；Windows 依赖 `%LOCALAPPDATA%` 的每用户 ACL，自定义共享 root 时应自行限制访问），因为里面存有运行时关闭 token。
- `--shell <N.E.K.O.exe>`：先把壳路径解析成绝对路径并检查文件存在（再启动后端）；等后端就绪后以 `NEKO_USER_DATA_DIR=<profile userdata>` 启动桌面壳；壳读 `userdata/core_config.txt` 的 `customPorts`，发现该端口上已有完整后端就 **attach**（不启动自带 `projectneko_server.exe`）。每个 profile 一只桌宠。
- 没有 `--shell` 时用 `--open-browser` 打开 `http://127.0.0.1:<main_port>/`（`pin_role` 固定角色 URL 由页面自身处理，当前角色就是这个 profile 的 `当前猫娘`）。

## 本地串门（B2）怎么配合

1. 起本地基础设施（只需一次）：
   ```bash
   # 本地 LiveKit（官方 dev 模式；默认 key=devkey / secret=secret）
   livekit-server --dev --bind 127.0.0.1        # 监听 7880
   # 本地 Visit Servers（仓库自带，dev 用）
   .venv/Scripts/python.exe scripts/local_visit_server.py --port 48990 --data-dir <某个目录>
   ```
2. 两个 profile 各写一个本地身份（默认用户 `local-dev-1`/`local-dev-2`），并让后端指向本地服务：
   ```powershell
   $p = "$env:LOCALAPPDATA\N.E.K.O-instances\momo\userdata"
   $env:NEKO_USER_DATA_DIR = $p
   .venv\Scripts\python.exe scripts\local_visit_server.py --port 48990 --print-session-config local-dev-1 --write-session
   Remove-Item Env:NEKO_USER_DATA_DIR
   ```
   （解释器用 `.venv` 的；`--write-session` 写到 `$NEKO_USER_DATA_DIR\social_session.json`，必须绝对路径。另一个 profile 用 `local-dev-2`。）
3. 启动时带上本地串门环境变量：
   ```bash
   uv run python scripts/multi_instance.py launch momo --social-base http://127.0.0.1:48990 --livekit-dev-url ws://127.0.0.1:7880 --open-browser
   uv run python scripts/multi_instance.py launch yui  --social-base http://127.0.0.1:48990 --livekit-dev-url ws://127.0.0.1:7880 --open-browser
   ```
   （客户端要求 `NEKO_VISIT_DEV_LIVEKIT_URL` 才能接受明文 `ws://127.0.0.1:7880`；不要设 `NEKO_VISIT_DEV_KEYFILE`；有 `HTTP_PROXY` 时让 `NO_PROXY` 包含 `127.0.0.1`。）
4. 每条串门前：在设置里打开 `visitEnabled`（用户设置，默认关；也可 `POST /api/config/conversation-settings {"visitEnabled":true}`，需带 `Origin` + 页面配置里的 `X-CSRF-Token`），并确认该角色有已确认的串门人设（`visit_persona/<uid>.json`，`reviewed:true`；`init --visit-persona` 可预置）。
5. 走现有串门流程：一个 profile 发起（`POST /api/visit/rooms`，等 `/api/visit/rooms/current` 给出 `invite_code`），另一个 profile 预览并加入（`GET /api/visit/invites/{code}/preview` → `POST /api/visit/rooms/{id}/join {catgirl, invite_code, confirm:true}`），发起侧接待（`POST /api/visit/rooms/{id}/accept {catgirl, accept:true}`）。页面会自动挂 transport iframe 连本地 LiveKit；文本/字幕经数据通道；语音默认各播本机角色的本地 TTS（单机不互发音频轨，详见 `scripts/local_visit_server.md` §1.1）。

## Steam 版（安装版）怎么用

Steam 版安装目录一般是 `<Steam 库>\steamapps\common\n.e.k.o`（本机 `C:\Program Files (x86)\Steam\steamapps\common\n.e.k.o`）：`N.E.K.O.exe` 是 Electron 桌面壳（0.9.1-rc4），`resources/bin/projectneko_server.exe` 是打包后端，`resources/app.asar` 是壳的 JS。**不要改安装目录**（Steam 更新会覆盖）。壳已支持：`NEKO_USER_DATA_DIR`（在单实例锁之前 `app.setPath('userData', ...)`）、读 `<userData>/core_config.txt` 的 `customPorts`、以及发现端口组上的健康后端就 attach（不再启动自带 `projectneko_server.exe`）。

- **Steam 壳 + git 版后端**（内测 fork 改动，不重打包）：`launch <profile> --shell "<Steam>\...\N.E.K.O.exe"`，先起 git 后端（`.venv` 的 `launcher.py`），壳用该 profile 的 `NEKO_USER_DATA_DIR` 启动并 attach。
- **Steam 壳 + Steam 版后端**（纯多开）：同样每个 profile 独立 `NEKO_USER_DATA_DIR` + 各自 `core_config.txt` 的 `customPorts` + 数据根 + 锁目录，让每个壳启动自带后端。
- **单实例**：从 Steam 照常启动，即原来的单个桌宠。

注意：

- 共用默认 `%APPDATA%\N.E.K.O` 时第二个壳拿不到单实例锁（退出并聚焦已有窗口）；必须每个 profile 一个 `NEKO_USER_DATA_DIR`（`init` 已建好 `userdata/`）。
- 每个 profile 的 `customPorts` 要不同；否则新壳会 attach 到默认端口上已有的后端。
- 新数据根要预置 `state/storage_policy.json`（`init` 已做），否则 limited-mode。
- Steam 账号/Steamworks 是环境级共享；云存档并发行为需自行确认，副实例建议 `NEKO_CLOUDSAVE_DISABLED=1`；`NEKO_DO_NOT_TRACK=1` 关遥测。
- 插件端口/ZMQ 端口仍由 launcher 自动回退。
- 版本混用：不同版本的壳与后端混用时要自行确认（新壳调到后端不存在的接口会报错）；要 Steam 版内置这些功能，需要外层壳放开 Electron 下固定角色/多窗口入口，并把多开管理器并进启动器/打包版。

## 边界 / 后续可做的

- **桌面壳**：本仓库不含 Electron 壳源码（`N.E.K.O.-PC` 不在公开仓库）。已安装的壳支持 `NEKO_USER_DATA_DIR` 在单实例锁之前覆盖 userData，且能 attach 到外部的同端口组后端——这使"一个 profile 一只桌宠"在现有壳上可行；但 Electron 下角色卡的「在新窗口打开」按钮被隐藏（`static/js/character_card_manager/card-list-and-panel.js:344-346`），后续可以放开它并支持多实例壳/多宠物窗口的正式入口。
- **端口**：`USER_PLUGIN_SERVER_PORT` 与 ZMQ 端口目前不跟随 `NEKO_USER_PLUGIN_SERVER_PORT`，由 launcher 自动回退（第二个实例变 48919 / 48964-66）。如果希望每个实例的端口完全可预期，可以让 launcher/agent 真正采用传入的 internal ports。
- **资源**：每个实例仍是完整后端（加载一个角色 + 全部服务）。Windows 上 2 个完整实例（含安装版壳）加任务管理器约 13.6/15.8 GB；N 个实例前先评估内存。
- **数据**：每个 profile 一套独立的 config/memory/plugins/token 统计；Steam/Cloud Save 是环境级共享，建议副实例 `NEKO_CLOUDSAVE_DISABLED=1`。社区账号按 profile 各自 `social_session.json`，彼此独立。
- **本地 Visit Servers 是开发工具**：固定 token、内存房间、不做配额/封禁/跨区，只绑定 127.0.0.1，不要暴露到局域网/公网；它不替代生产 Servers。
