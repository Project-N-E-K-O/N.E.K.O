# 键鼠与双轨浏览器（`nekopower/builtin/`）

形态、工具清单和各种边界情况都在设计稿 `docs/design/nekopower-rewrite.md` 第 11 节：11.4 形态和用到才加载，11.6 浏览器，11.7 键鼠，11.8 横幅事件和叫停入口，11.9 落地说明（代码入口、消耗表、实测）。`#4246` 新增了独立静默无头浏览器轨 `headless_browser`（与 `keyboard_mouse`、`browser` 并列为三组内置工具），下面只写补充。

工具实现在 `nekopower/builtin/`，占用、图片回传、权限在 `nekopower/host/`，开关和事件在 `app/agent_server/`，工具定义和说明在 `config/prompts/prompts_nekopower_builtin.py`。

## 用到才加载：定下来、容易被改回去的点

做法见 11.4 节，代码在 `nekopower/host/gateway.py`。

- **「第一步」只认这一步本身**（`BUILTIN_GROUP_FIRST_CALLS`）：日常浏览器（`browser`）是带非空 `url`、`type` 不写或写 `url` 的 `browser_navigate_page`；静默无头浏览器（`headless_browser`，对外组别名 `headless`）是同理的 `headless_navigate_page`；键鼠（`keyboard_mouse`，对外组别名 `desktop`）是 `action` 为 `screenshot` 的 `computer`。同一个导航工具的后退、前进、刷新不算：它们动的是 task agent 还没看过的页面，刷新还可能把表单重发一遍。不要放宽成「任何导航都算」。
- **第一步没办成，只回报错**：不带整组，不记「交过」，整组留到下一次调用再交。运行时把报错当一条文字，整组混在里面会被一起裁掉。
- **「交过没有」按令牌记**（`Grant.loaded_groups`）；整组从下一条模型回复起才算在手（`Grant.handed_in` 对照 `tools/call` 的 `_meta` 里的 `nekopower/reply`）。模型一条回复里可以写好几个调用，写后面几个的时候前一个的结果还没回到它手里，所以同一条回复里排在后面的调用（第一步除外）不执行，只回一句「先读再调」。这条限制只对在 `_meta` 里带了 `nekopower/reply` 的调用生效（本仓库的运行时每次都带）；不带回复 id 的客户端按「交出去就算在手」处理，后续调用照常执行（`gateway.py` 的 `_in_hand`）。
- **第一步带回的整组是结果里单独的一块文字**（运行时网关客户端的 `GatewayResult.parts`），运行时按块限长和裁剪，见 `runtime.md`。
- **三组的工具都不进 task agent 的常驻工具清单**（除非首轮设备工具直挂命中），连「打开网页」这一个入口也不留。试过留一个入口：模型盯着清单里那一个工具反复调，填表任务大多失败（11.4、11.9 节有数字）。另外试过靠改那一行介绍的措辞让模型少绕路（少先去试 `web_fetch`、少单独加载），各试了一两遍，看不出效果（实测观察，样本小）。
- **压缩后重新带回整组已实现**（`#3889` / `#4259`）：内置运行时每次 `tools/call` / `tools/list` 经 `GATEWAY_COMPACTIONS_META_KEY`（`nekopower/compactions`）上报当前会话的压缩次数；压缩次数变化时，网关自动清空 `Grant.loaded_groups`（`gateway.py` 的 `_note_compactions` / `tool_definitions`），下一次调用该组工具时重新带回整组说明和定义（`#4259` 同时支持经 `prior_loaded_groups` 在压缩后恢复先前已加载组）。dsh 不在 `tools/call` 里带这个计数，仅在标准配置且首轮挂载了设备工具时，由守卫在压缩后调 `_device_view` → `tools/list` 上报并清空 `Grant.loaded_groups`（同时重算设备清单并记压缩事件）；未首轮挂载设备的纯按需路径（或非标准配置 / 关闭首轮挂载时）仍不上报。
- 测试里直接用运行时的 `GatewayClient` 连调同一组的两步，中间要调一次 `next_reply()`，否则第二步被当成「同一条回复里写的」而回绝。

## 键鼠与双轨浏览器补充不变式（`#4227` / `#4246` / `#4264`）

- **键鼠安全红线与局部截屏**：`nekopower/builtin/desktop.py` 拒绝点击或键入 N.E.K.O. 权限弹窗、系统锁屏 / UAC / 凭据对话框和密码管理器（`#4227`）；`computer(action="screenshot")` 支持可选 `region: [x1, y1, x2, y2]`（全屏 0..999 坐标）在缩放前对原生高分辨率帧做无损裁剪，点击/拖拽坐标仍为全屏 0..999（`#4264`）。
- **双轨浏览器边界（`#4246`）**：
  - `browser`（17 个 `browser_*` 工具，开关 `browser_use_enabled`，资料目录 `browser_profile` 或 `attach`）与 `headless_browser`（17 个 `headless_*` 工具，开关 `headless_browser_enabled`，固定 `--headless=new` + 独立干净资料目录 `browser_headless_profile`，绝不 `attach` 用户日常浏览器）完全隔离。
  - `BuiltinLeases._shared_groups` 同时包含 `browser` 和 `headless_browser`（多委托按顶层委托号分标签页并行），但 `headless_browser` 静默运行、不发桌面横幅、`GET /builtin/activity` 刻意跳过它；`POST /builtin/stop` 仍支持传入 `group: "headless_browser"`（或不传 `group` 一起停）。
  - `headless_browser` 空闲 180 秒自动 `aclose()`（超时兜底 `kill()`），且在关 `headless_browser_enabled`、`end_all`、修改浏览器可执行路径或应用退出时一律关闭回收。
  - `BuiltinOutcome.denied_reason` 结构化区分 `"settings"` / `"browser_closed"` / `"browser_reopen"`；页面在点击/输入中途被关闭报 `BROWSER_CLOSED_DURING_CALL_BY_USER`（`denied_reason=None`，不误记为审计拒绝）。

## 浏览器收尾

规则表在 11.6 节「浏览器什么时候由应用来关」「用户关掉以后」，各入口对应的函数在 11.9 节末尾。改这一块时最容易错的几处：

- 「留着」是窗口、标签页、调试连接都不动。连接不能断：本应用自己端口的拦截挂在调试连接上，断开就没有了。
- 「这个浏览器不留」（保存了有变化的设置）要在保存的那一刻同步记下（`BrowserSession.no_longer_wanted`），不能等后台的关闭任务开始才记：「全部终止」会取消后台任务，可能在它开始之前。
- 对整个浏览器开的请求拦截只管得到开了以后才出现的东西。接上一个早就在跑的浏览器时，页面、跨站内嵌页面、service worker 要逐个补开；shared worker 补开也拦不住，只能关掉；页面自己的 worker 跟着页面走，不用单独问（`_keep_what_was_open`）。
- 补不上拦截的页面：被操作时先再补一次，还补不上就拒绝操作这一页（`_not_kept`）。「补不上就把那个目标关掉」这类建议不采纳：那一页可能正是要留给用户看的，跨站内嵌页面也没法单独关。
- 接上的浏览器有没有窗口，看 `Browser.getVersion` 回的 `userAgent` 里有没有 `HeadlessChrome`；`product` 有没有窗口都一样，不能用。窗口属于哪个进程，问 `SystemInfo.getProcessInfo`，不用启动时的进程号（Edge 启动后会换进程）。

设计稿里没有的一条实测观察（Chrome 156）：`Input.setIgnoreInputEvents(true)` 会把调试协议自己发的鼠标点击也忽略掉（`Input.insertText` 仍然生效），不能拿它来挡用户的输入。浏览器操作时不拦用户是已定的；这条只是防止以后有人想用这个命令。

## 测试上的坑

- ⚠️ **发给页面执行的脚本在 CI 里从不执行**。`nekopower/builtin/browser/session.py` 里的 `_SELECT_OPTION`、`_PREPARE_FILL`、`_FOCUS_FOR_TYPING`、`_REACHES` 这些 JavaScript 字符串，假浏览器（`tests/unit/nekopower/fake_cdp_browser.py`）不跑，它用自己的 Python 实现顶替。改了这些脚本，必须手工跑真浏览器测试：设 `NEKO_TEST_REAL_BROWSER=1` 跑 `tests/unit/nekopower/test_builtin_browser_real.py`（要指定浏览器再设 `NEKO_BROWSER_PATH`）。它不开窗口、用临时资料目录、只访问本进程起的小站，每条测试结束时核对浏览器进程已经退出。
- 假浏览器里元素句柄按对象组管理，一次调用结束整组放掉。测试里跨调用留着句柄的写法会红；真实实现也是每次调用结束放组（11.6 节）。
- `app/agent_server/nekopower_builtins.py` 的 `provider` 是进程里所有测试共用的单例，`provider.shut_down()` 置位后不可逆。走到关停路径的测试要把 `_shut_down` 还原（`tests/unit/test_agent_browser_lifecycle.py` 的 `modules` 夹具已经做了，新测试复用它或照着做）。
- `tests/unit/test_agent_end_all_notify.py` 的 `srv` 夹具把 `browser_window_stays` 固定成假。要测「全部终止之后窗口留着」，在测试里自己改回真。
- **键鼠工具会接管真实桌面**，仓库里只有单元测试。任何真机上的量测或验证，都要用户当次明确同意才跑。
- Windows 上 `--basetemp` 指到很深的目录时，会冒出几条和改动无关的失败（路径太长），换一个短路径再跑（实测观察）。

## Docker 镜像里的浏览器

说明在 `docker/seccomp/README.md` 和设计稿第 15 节。规矩：

- 不给浏览器加回 `--no-sandbox`。
- `docker/seccomp/chromium.json` 是「上游默认配置加一条放行创建命名空间的规则」。要更新就跑 `docker/seccomp/update.sh`，不要手改；`update.sh --check` 核对它和上游只差这一条，CI 也跑。
- 这份配置由覆盖文件 `docker/compose.browser.yaml` 接到容器上，只给 full 镜像用，不要并进 `docker-compose.yml`：standard 镜像没有浏览器，不该跟着放开；只拷了一个 Compose 文件的部署也会因为找不到配置文件起不来。
- 这份配置只服务部署镜像里的浏览器，不是 task agent 的沙箱。
