# nekobox：长程记忆沙箱

一个模型扮演真实用户，逐轮（不是预制脚本）和 NEKO 用文字聊若干个模拟日。被测的是**原样的线上代码**：真实主服务加真实记忆服务跑在一个子进程里，后台记忆整理循环全开，数据落在每次运行自己的隔离目录；时间是模拟的，可以设起始日期、可以快进；语音固定关闭。

只在本地跑，不进 GitHub Actions。

目前是第 1 期（引擎）。画面库和发图、MCP 接口、评测和裁判、benchmark 在后续两期。

## 怎么跑

在仓库根目录：

```bash
uv run python -m tests.nekobox check                       # 看本机是否就绪
uv run python -m tests.nekobox plan --config one_day       # 只看日程，不联网
uv run python -m tests.nekobox run  --config one_day       # 跑一个模拟日
uv run python -m tests.nekobox run  --config eighteen_days # 跑完整 18 天
```

`tests/run_nekobox.cmd`、`.ps1`、`.sh` 是同一条命令的包装。`--days`、`--start`、`--name`、`--seed` 可以临时覆盖配置文件里的值。

跑之前要准备两样东西：

1. **模拟用户的 key**。新建 `tests/nekobox_data/nekobox_keys.local.json`（整个 `tests/nekobox_data/` 不进 git）：

   ```json
   {
     "openai": {
       "base_url": "https://api.openai.com/v1",
       "api_key": "<你的 key>",
       "sim_user_model": "gpt-6.2-sol"
     }
   }
   ```

   key 不许写进任何入库文件。运行记录写盘前会把读到过的 key 替换成 `<redacted>`。

   模拟用户每次请求带输出上限，默认 2048 token（运行配置里的 `simuser.max_tokens`）。一句话只有几十个 token，这个上限平时碰不到；但推理模型的思考 token 也算在里面，换成思考量大的模型时要把它调大，否则额度被思考用完，回复是空的，每次都会重试到上限。

2. **本地向量模型**。产品从 `data/embedding_models/` 找本地 ONNX 模型（准备方法见 `docs/deployment/embedding-models.md`）。没有的话向量检索降级，依赖向量的整理循环不干活，`check` 会给出警告。

NEKO 一侧不用配：沙箱给被测栈写的是免费版配置（`coreApi`、`assistApi` 都是 `free`）。

## 一次运行留下什么

`tests/nekobox_data/runs/<运行名>-<真实日期时间>/`：

| 路径 | 内容 |
| --- | --- |
| `root/` | 被测栈的隔离数据根：`config/`、`memory/<角色>/`、`logs/` 等，就是线上数据目录的样子 |
| `record/summary.json` | 汇总：耗时、各类调用次数和 token、每个后台循环醒了几次和干了几次活、提示词和记忆里的时间样本、真实数据目录核对结果 |
| `record/conversation.jsonl` | 双方每条消息和它的模拟时间 |
| `record/ledger.jsonl` | 真值账本：模拟用户说出口的每条事实（内容、模拟时间、属于哪天哪件事、是不是改口） |
| `record/simuser_calls.jsonl` | 模拟用户每次模型调用的 token |
| `record/neko_calls.jsonl` | 被测栈每次外发请求（主机、路径、模型、状态、耗时） |
| `record/neko_llm_requests.jsonl` | 被测栈每次模型请求的请求体（含提示词） |
| `record/advances.jsonl`、`events.jsonl`、`wakes.json`、`plan.json`、`run_config.json` | 每次快进、会话和主动搭话事件、后台任务醒来的时间、日程、所用配置 |
| `logs/child.log` | 被测栈子进程的标准输出 |

`run` 的退出码：0 正常；1 运行失败；130 被 Ctrl-C 打断（被测栈照常停掉，到那一刻为止的记录和 `summary.json` 照常写出。按一次一定如此；收尾还没完又接着连按，`summary.json` 可能来不及写，被测栈仍会自己停，它盯着父进程）；2 配置或 key 有问题；3 运行完成但真实数据目录有变化、有被拦下的写入，或者有目录没读到（核对不完整，`summary.json` 的 `real_data.unreadable` 列出是哪些）。

## 它是怎么搭的

```
编排器（父进程，不导入任何产品模块）
  ├─ 模拟用户：每轮调一次模型，写下一句话，并报告说出了哪些事实 → 真值账本
  ├─ 无头前端：WebSocket 加 HTTP，代替浏览器页面驱动真实主服务
  ├─ 日程：按作息和随机种子生成每天的会话安排
  └─ 控制通道（HTTP）─┐
                      ▼
被测栈（子进程，一个事件循环）
  ├─ 真实记忆服务 app.memory_server
  ├─ 真实主服务   app.main_server
  └─ nekobox 控制接口：读时间、快进、取外发请求记录和后台任务醒来记录
```

- **起法**。照线上打包版的 merged 模式（`launcher_core/_runtime_servers.py`）：两个服务在同一个进程、同一个事件循环里；不起 agent 服务。
- **隔离**。存储根和锚点指到运行目录；真实数据写保护（`tests/real_data_write_guard.py`）在父子进程里都生效；端口挪到 47911 一带，可以和日常应用同时开；遥测、云存档、Steam 关掉，社区地址指到死端口。子进程启动时自检，隔离没到位就拒绝启动。
- **不改产品代码**。产品里没有开关的几处，在子进程里运行时替换属性（`stack/isolation.py`）：清空旧目录迁移的候选列表、让 Steam 初始化失败、关掉日志保留期清理、给四个模块对齐文件时间。

### 时间

模拟时间始终等于「真实时间加一个只增不减的偏移」。平时按真实速度走，所以一次 4 秒的模型调用在模拟时间里也是 4 秒，超时的含义和线上一样。偏移只在没有东西在途时跳。

- 墙上时间（`datetime.now`、`time.time` 等）用 time-machine 平移，子进程在导入产品模块之前就开始。
- `time.monotonic` 和事件循环时钟加同一个偏移，所以所有 `asyncio.sleep`、`wait_for`、`call_later` 都跟着走。
- 快进（`clock/sim_loop.py`）：等到没有在途的东西 → 跳到下一个该醒的后台任务 → 放它跑到下一次等待 → 再跳。「在途」是：有外发请求没回、线程池里有活、就绪队列非空、刚有外发请求失败或被限速。
- 「该醒的后台任务」是产品代码设的、间隔不小于 30 秒的定时器（`speed.wake_min_delay`）。记忆服务所有整理循环的间隔都不短于这个数，它们醒来的模拟时间是准的。库的定时器和产品里更短的轮询、心跳（0.2 到 20 秒）不当落脚点：它们照样触发，每落一步至少跑一次，只是不逐个停。
- 时区用本机时区（Windows 上 time-machine 改不了时区）。

**够不到的地方**登记在 `clock/timing_registry.json`：线程里的真实睡眠、文件修改时间、数据库自己的时钟等。`tests/unit/test_nekobox_timing_guard.py` 会在产品代码新增了没登记的这类计时点时报红，报红时看它的文件头说明。新增 `datetime.now()`、`asyncio.sleep()` 这类不用登记，它们自动跟模拟时钟。

### 无头前端和主动搭话

`frontend/headless.py` 照页面的做法：用户发第一条消息时才 `start_session`；每条回复后调一次情绪分析；关窗口就是直接断开连接；连上后发 `greeting_check` 触发开屏问候。

主动搭话的定时器在线上是页面里的（`static/app/app-proactive.js`），后端只应答。`frontend/proactive.py` 复刻了它的退避算法，这部分是**近似**：页面上的几个闸门（教程期、多窗口选主、系统刚从睡眠醒来）当作始终放行；没有截图、窗口标题、音乐播放状态；每次停留最多请求 `proactive.max_requests_per_linger` 次（默认 3，为了控制花费和耗时；真实页面没有这个上限，无人应答时后端每次都会真的发出一条，而且每次都要去抓外部站点）。

### 模拟用户和真值账本

人设卡和 18 天生活日历是固定数据文件（`simuser/data/`），日历里有 6 处「改口」。每轮给模型的是：人设、到这一刻为止她生活里发生过的事（当天稍晚和以后的事不给，她说不出还没发生的事）、她已经说过什么、最近的对话。模型返回一句话，外加自报：这句话说出了哪些事实，临场编了哪些。两者都记进真值账本，第 3 期拿它当标准答案。

自报不保证准（说了没报，或者只是沾边就报了）。账本每条都带原话，留给以后审计；本期不审。

## 目录

| 路径 | 内容 |
| --- | --- |
| `engine.py`、`__main__.py` | 编排器和命令行 |
| `config.py`、`configs/` | 运行配置的结构和两份自带配置 |
| `stack/` | 被测栈：`provision`、`process` 在父进程；`child_main`、`isolation`、`instrument`、`control` 在子进程 |
| `clock/` | 模拟时钟、事件循环、够不到的计时点登记、独立进程自检 |
| `frontend/` | 无头前端和主动搭话定时器 |
| `simuser/` | 人设、日历、每轮生成、真值账本 |
| `schedule.py`、`loops.py`、`recorder.py`、`realroot.py`、`keys.py`、`llm.py` | 日程、后台循环报告、运行记录、真实数据核对、key、模型客户端 |
| `judge/` | 第 3 期评测用的裁判和打分表，本期只保证能独立导入 |

## 已知的限制

- 免费版的入口由产品按出口 IP 决定：出口在海外时走 `lanlan.app`，不是 `lanlan.tech`。
- 日常应用开着时可以同时跑，但两边共用免费版的限速，而且日常应用自己会改真实数据目录，运行结束时的前后对比会把这些变化也算进去（`summary.json` 里记了日常应用的端口当时有没有在听）。
- 主动搭话的视频、音乐、表情包模式会让被测栈去抓外部站点，这是产品自己的行为。
- 模型调用之外的真实等待（文件忙重试、锁等待）不被快进，量很小。
