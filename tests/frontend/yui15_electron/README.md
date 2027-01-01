# Electron 联测

三轮破冰的多语言、途中关闭和普通输入回归见[回到普通聊天](AFTER.md)。

在仓库根目录运行。使用本机已安装的 Electron、配套桌面壳源码、已构建的 app-shell 与 React，以及浏览器联测所需的静态包和 Python 依赖。启动器通过 `uv run --offline` 运行一次性的合成后端。不会启动桌面壳的系统服务。

- `QA_ELECTRON` 指向 Electron 可执行文件。已用 Windows x64 的 41.10.7 验证。
- `NEKO_DESKTOP_SOURCE` 指向含 `src/preload/entries/pet.js`、`compact-chat.js` 和 `src/main/tutorial` 的配套 PC 工作树。
- `QA_PYTHON` 可指向已有项目解释器。省略时使用当前工作树的环境。
- `YUI15_QA_DIR` 可指向已有的联测输出目录。默认在系统临时目录下逐次新建目录。也可用 `--out` 指定本次独立输出路径。

```sh
node tests/frontend/yui15_electron/run.cjs --day 1 --same-window
node tests/frontend/yui15_electron/run.cjs --day 1 --same-window --surface minimized
node tests/frontend/yui15_electron/run.cjs --day 1 --same-window --surface full
node tests/frontend/yui15_electron/run.cjs --day 13 --same-window --choice both --scenario tests/frontend/yui15_electron/day11-13.cjs
node tests/frontend/yui15_electron/run.cjs --day 1 --desktop
node tests/frontend/yui15_electron/run.cjs --day 1 --monitor
node tests/frontend/yui15_electron/run.cjs --day 1 --surface minimized
node tests/frontend/yui15_electron/run.cjs --day 1 --surface full
node tests/frontend/yui15_electron/run.cjs --day 2 --scenario tests/frontend/yui15_electron/day2.cjs
```

首日从自然进度开始。三种起点分别是紧凑聊天条、已收起的毛线球、仅打开完整聊天窗。最后一种在收到原生准备请求时才创建紧凑窗。首日测试通过鼠标点击和滚轮驱动页面，检查聊天窗准备回执、道具操作、回复选择、缩放、完成进度及原始形态恢复。离屏渲染不会在窗口之间自动转发鼠标，测试把同一个屏幕坐标转换为两窗各自的局部坐标，并在点击前记录桌面输入模块的穿透判断。输出的 `report.json` 保留阶段、渲染状态、输入判定、消息数量及资源哈希。截图和独立资料目录同时保留，方便复查。

Windows 与 macOS 的 PC 宿主验收请传 `--same-window`。这会自动启用 `--desktop`，等待宠物页加载完毕且本地合成后端就绪后开启聊天。PC 的 `installSameWindowChatHost` 和 `createSurface` 把真实 `/chat` 页面作为 `WebContentsView` 挂在宠物窗上。操作系统中的宠物窗始终隐藏，测试用离屏渲染器收到过画面且正在绘制作为宿主可见条件。报告的 `hosted.osVisible` 与 `hosted.presented` 分别记录这两个状态。聊天条点击既要落在 PC 裁剪后的输入区域内，也要通过原生宿主最终生效的穿透判定。Windows 默认用整屏视图，页面位图按 `getContentBounds()` 的左上角定位，显示的局部区域对应 `getBounds()`。离屏渲染的实际位图可能与 PC 声明的页面尺寸略有差异。录制时按渲染器的像素比例合成，保留原图比例。本测试只覆盖主屏，不创建辅助宿主窗。

不带 `--same-window` 时，测试用单独的透明 `BrowserWindow` 承载紧凑聊天条，覆盖独立窗口路径。宠物窗默认以 1360×790 启动。以下两种尺寸选项可任选其一，与 `--surface` 组合使用。

- `--desktop` 复用 PC 的 `getPetStartupBounds`、`schedulePetBoundsRepair` 和完整聊天窗的 `computeFullChatBounds`。保存的位置始终为空，按新用户首次运行测试。PC 目前在主屏上沿和左侧各留 1 像素。`report.json` 的 `desktop` 保存目标及各阶段实际边界。
- `--monitor` 直接使用主显示器完整边界，包含任务栏区域。保留完整聊天窗的测试尺寸。

两种模式都只读取显示器几何信息，保持离屏渲染。紧凑窗沿用桌面壳的首次建窗位置，随原版预加载脚本的布局自动调整。

`--locale` 设置语言。需要手动重播的场景可传 `--manual`。其他天使用 `--scenario` 选取导出异步函数的 CommonJS 场景，并可用 `--choice` 传入分支。函数接收 `pet`、`chat`、`windows`、`day`、`origin`、`out`、`wait(win, label, fn, ...args)`、`evaluate(win, fn, ...args)`、`click(win, selector)`、`hover(win, x, y)`、`delay(ms)` 等属性。选用 `full` 时请等跨窗请求后再读取 `ctx.chat`。可在首日传 `--after` 接管结语页，或用 `--record` 在场景开始前挂载录制器，返回卸载函数。仅加载本地受信任的测试脚本。自定义 `--host` 必须提供相同的回环服务和 stdin 退出协议，并自行核对消息计数。

测试使用真实 Electron 进程、Jinja 页面、PC 预加载脚本、IPC 路由、聊天形态控制器和引导接管模块。角色与连接来自合成后端。测试专用窗口管理器负责离屏建窗和系统边界。鼠标坐标由测试驱动提供，桌面光标查询只返回这个合成坐标，也不向系统查询光标按键状态。托盘、系统快捷键、用户配置、屏幕采集和线上服务均未连接。测试结果覆盖页面的渲染、IPC 和输入命中，不涵盖物理桌面焦点和系统窗口堆叠。

## 按天复测

在仓库根目录执行 `node tests/frontend/yui15_electron/run.cjs --same-window --day N`，把 N 改成天数，按下表添加参数。`--scenario` 所列文件都位于 `tests/frontend/yui15_electron/`，参数要包含目录。默认模拟已经完成此前集数的新一天。测试用的独立浏览器档案与进度不会写回应用。

| 天数 | 场景脚本 | 额外参数或准备 |
| --- | --- | --- |
| 1 | 默认 | 破冰另加 `--host tests/frontend/yui15_electron/seat_host.py --after tests/frontend/yui15_electron/seat.cjs` |
| 2 | day2.cjs | 历史记录、摸头和灵感回复 |
| 3、6 | game.cjs | 原版设置和练习任务 |
| 4、5、9、14 | day4.cjs、day5.cjs、day9.cjs、day14.cjs | 选择对应的脚本 |
| 7、8、10 | profile.cjs | 测试进程环境中设 `YUI15_PHOTO_QA=1`，启用合成档案头像 |
| 11 | day11-13.cjs | 加 `--host tests/frontend/yui15_electron/memory_host.py` |
| 12 | day11-13.cjs | 核对思路书签 |
| 13 | day11-13.cjs | 加 `--choice both` 或 `--choice count` 选择结局 |
| 15 | [教程小剧场](../tutorial_encounter/README.md) | 使用该目录的场景与合成后端 |

下面两条命令用 `--manual` 留在普通聊天。第一条验证临时让位、嵌套关闭、恢复、用户已关窗时不打扰。加 `--surface minimized` 可验证恢复毛线球。第二条使用原生输入事件验证停笔后侧耳与继续编辑时归位，也可以把 `--same-window` 换为 `--desktop`。

```sh
node tests/frontend/yui15_electron/run.cjs --same-window --manual --scenario tests/frontend/yui15_electron/cover.cjs
node tests/frontend/yui15_electron/run.cjs --same-window --manual --scenario tests/frontend/yui15_electron/typing.cjs
```

## 构图与操作接力

- 第 1 至 14 天分别从 `static/tutorial/yui15/layouts/NN.js` 读取本集机位。`actor` 指头部中心和相对缩放，`bar` 指原聊天条中心，`card` 指提示卡水平中心和上沿。位置用当前视口的比例表示。每个动作或台词从本集默认值重新取值。喂糖中的反应台词保留当时的操作机位。
- 五键按入场时的侧别排列。换侧测试应在教程启动前用原版控件把角色移到屏幕另一侧。检查菜单展开时按钮不移动，文字和画板笔迹方向不变，退出时恢复常规布局。
- 可见的输入框和带有提示、选项或消息的整条紧凑栏都需要收起胸前字幕。毛线球、透明历史容器或只有气泡时仍可看到当前句。检查中途收起和再展开，确认不会重放上一句。
- 对照第 4 天烟雾与小猫的中心、第 5 天表情管理器的星星眼预览、第 7 天档案头像和第 9 天的原生拖动。子窗实际显示引导时，主窗收起重复说明。按下跳过、手动操纵模型或切换角色后，不应留下临时机位或改变原来的聊天位置。
- 第 15 天使用原剧场播放器。选项出现及淡出时收起胸前字幕，离场后检查常规聊天和未发送的草稿。

## 检查舞台、字幕和鼠标命中

在仓库根目录使用上面的本地桌面夹具。第 1 天检查聊天条和五个常驻按钮，第 7 天检查设置与编辑器，第 14 天检查画板。两种窗口都要跑，才能同时覆盖嵌入式聊天条和独立聊天窗。

```powershell
$runner = 'tests/frontend/yui15_electron/run.cjs'
$pointer = 'tests/frontend/yui15_electron/pointer.cjs'
foreach ($day in 1,7,14) {
    node $runner --day $day --same-window --scenario $pointer
    node $runner --day $day --desktop --scenario $pointer
}
node $runner --day 1 --scenario $pointer
node $runner --day 1 --same-window --choice feed --scenario $pointer
node $runner --day 1 --desktop --choice feed --scenario $pointer
node $runner --day 1 --same-window --host tests/frontend/yui15_electron/seat_host.py --after tests/frontend/yui15_electron/seat.cjs
node $runner --day 1 --same-window --choice cushion --host tests/frontend/yui15_electron/seat_host.py --after tests/frontend/yui15_electron/seat.cjs
```

- 客厅覆盖桌面时，点空白处由桌宠接收。退出后在同一点检查穿透是否恢复。独立窗模式还要检查桌宠会把命中聊天框的点击交给聊天窗。嵌入模式检查原生宿主的判断与子视图裁剪范围。
- 开场、操作中和离开前都检查右上角跳过。字幕贴近角色，长句在按钮列与屏幕边界之间换行。额外使用 `--locale en`、`--locale ru` 或 `--locale pt` 复看第 13 天的靠近镜头。
- 首日的原版紧凑输入条在开场、喂糖和回应时承载当前台词，滚轮练习前让位。若用户原先收起毛线球、已关窗或只开了大窗，不能因为开场预览改变状态。检查首次展开时的偏好写入、草稿恢复及每个本地练习的真实回执。
- 关闭托盘提示后，悠怡请你藏糖。默认脚本在第二问手输一条把棒棒糖藏在耳后的动作，`--choice cushion` 改用点击界面选项并从坐垫发现糖。前者用本机合成识别回执，两者验证眼部实际提交、输入时偷看或等待后偷看、语音与界面文字重合、完整消息顺序及交出输入权后的草稿。挂起结束回执时按回车不能误发，也不能在结束后自动补发。
- 独立原声校验、重录和打包见[首两周语音](../../../experiments/yui-week/README.md)和[小剧场](../../../experiments/yui-everyday/README.md)。
