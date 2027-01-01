# 《雨还没停？》接聊联测

在仓库根目录运行。准备已安装的 Node 依赖、Playwright 及完整 Chromium、uv 和项目的 Python 测试环境。默认用 `uv run --offline --no-sync`，也可将 `QA_PYTHON` 指向已装好相同依赖的解释器，夹具仍由 uv 离线启动。需要本地已构建的 `frontend/app-shell`、`frontend/react-neko-chat`，按项目流程解包的 `static/yui-lolita/`，以及 `static/tutorial/encounter/` 下的 `stage.html` 和 `voices/`。应用包直接使用同源 React 和字典。`forms/` 是离线试玩包的专用文件。

只测宿主时，运行 `node tests/frontend/tutorial_encounter_host.browser.cjs`。默认使用模拟舞台，覆盖八语入口、草稿保留、重复回执、提前中断及角色切换，无需剧场资源或 Python。也可将 `YUI_STAGE_DIR` 指向含 `stage.html` 的应用候选目录，供该脚本与下方两项联测直接读取实包。应用候选可由 `node experiments/yui-everyday/build-app.cjs --out <输出目录>` 生成。

```sh
node tests/frontend/tutorial_encounter/check.cjs
node tests/frontend/tutorial_encounter/electron.cjs
```

- 第一条用 Chromium 跑两条路线，可在命令末尾指定 `a` 或 `b`。单窗 `a` 在悠怡说完第 1511 句后点 `#carry` 接聊，按 OpenAI 格式构造请求。双页 `b` 进入原版选剧，点《月台尽头的猫灯》并关闭，再点 `#returnToChat` 接聊，按 Gemini 格式构造请求。双页路线还会验证回到聊天时已有草稿原样保留。
- 第二条用原生 Electron 跑 `b`。需要 Windows x64，将 `QA_ELECTRON` 指向已解压的官方 Electron 41.10.7 的 `electron.exe`。脚本直接启动两个隐藏的离屏 BrowserWindow，使用原生鼠标、文本插入和回车事件。保留渲染器沙箱、上下文隔离和 Web 安全，使用临时配置目录，禁止外站和设备权限。**不附加 CDP 调试器。**
- 证据保存在启动时打印的系统临时子目录 `neko-tutorial-*`，每条路线独立生成 `result-*.json`。原生运行另有 `electron.json`，记录渲染进程是否独立、对外请求、窗口显示与退出清理。

## 通过条件与边界

在最小宿主页加载正式快捷菜单、剧场宿主、原包舞台、跨窗总线和 React 聊天。浏览器向随机本机端口实际提交同源 `begin` 和 `finish`，携带原请求头和 JSON 进入 FastAPI 的 ASGI 路由。第 1510 句和第 1511 句之间的媒体间隔约 2.16 秒，加上录音首尾静音，听感约 2.3 秒。测试按舞台时钟采样，允许 130 毫秒的帧调度误差。第 1511 句说完才谢幕，只有点选剧才播放第 1512 句。只有明确点击接聊才会触发 `finish`。打开聊天不代填、不代发。两次手动输入的合成文本各产生一帧，模型请求计数依次为 `0, 0, 0, 0, 1, 2, 2`。

首轮的剧场提示按顺序引用第 1510、1511 句，提供本次所选分支的前情，并区分演员林悠怡和当前角色小满。第二轮完整保留用户首轮输入和普通回复。第二轮请求、历史和同步队列都没有该提示，未触发破冰记忆和教程进度写入。测试截获生产发送逻辑的 `socket.send`，将原始帧交给后端文本处理流程，模型端用合成响应。未覆盖真实 WebSocket 建连传输、发行版 preload IPC、外部模型的实际回答及语音回放。

Windows 上曾在 Playwright 附加调试器的 Electron 试验中观察到舞台加载期渲染进程退出（`0xC0000005`）。同一资源在普通隐藏双窗和当前离屏双窗均通过。根因尚未确认，直接启动的验收不涵盖附加调试器的场景。

## 第 15 天桌面原生入口

`node tests/frontend/tutorial_encounter/finale.cjs` 用离线 Chromium 检查第 15 天八语、回执被拒绝、录音打断和实际输入框焦点。以下原生验收还需设置 `NEKO_DESKTOP_SOURCE` 指向桌面端源码根目录、`QA_ELECTRON` 指向已安装的 Electron 可执行文件。

Windows 默认同窗模式下，聊天页作为原生 `WebContentsView` 挂在桌宠窗口上。以下命令分别测试自然入场和带草稿重播。

```sh
node tests/frontend/yui15_electron/run.cjs --same-window --day 15 --host tests/frontend/tutorial_encounter/desktop_fixture.py --scenario tests/frontend/tutorial_encounter/desktop_finale.cjs
node tests/frontend/yui15_electron/run.cjs --same-window --day 15 --host tests/frontend/tutorial_encounter/desktop_fixture.py --scenario tests/frontend/tutorial_encounter/desktop_finale.cjs --manual --locale en
```

第一条走 B 分支，点击引导后检查独立选剧窗。合成剧目的“开始”按钮应可点击，测试只关闭选剧窗，再接着聊。第二条先在实际输入框写入未发送的测试草稿，重播走 A 分支直接接聊，返回时草稿应原样保留。两条都检查暂停、谢幕时机、回聊后焦点及 WebSocket 发送计数。选剧不得代开演，回聊不得代发。

从封面到点击接聊，测试在每次点击前和播放期间采样，核对聊天层已退出显示、原生输入停用、可点区域为空，且未标记用户关窗。返回后再检查聊天层恢复，输入框中心能通过原生命中判断。结果写入 `report.json` 的 `result.checks` 和 `result.samples`。

将两条命令的 `--same-window` 换成 `--desktop` 可验收独立聊天窗。省略这两个参数则用固定大小的桌宠窗口。独立窗按实际离屏可见性和聊天控制器快照分别检查。测试不改写聊天窗的可见性，不移动系统光标。离屏验收不涵盖真实桌面的前后台层级。
