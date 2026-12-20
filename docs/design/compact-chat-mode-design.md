# 首页紧凑聊天框

> **文档性质：current implementation record + external integration boundary。** 本页记录本仓库 React Chat 与网页宿主的 Compact 模式（2026-12-03 按最新 main 核对，近期变化见文末“2026-12-03 状态”）。N.E.K.O-PC 的原生窗口裁切、穿透和置顶行为必须在外部仓库单独验证。

## 单一 UI 实现

聊天 UI 的实现位于 `frontend/react-neko-chat/`，构建为 `neko-chat-window.iife.js`，由主页和独立聊天页挂载到 `#react-chat-window-root`。旧 `#chat-container` 不是新增功能入口。

网页宿主适配拆在 `static/app/app-react-chat-window/`，其中：

- `minimize-and-idle-dock.js` 管理 surface、Compact 子状态和最小化；
- `resize-drag-and-api.js` 管理拖拽、geometry 和对外 API；
- `message-bundle-actions-and-prompts.js` 管理消息动作、位置与 Compact 交互请求；
- `minimized-message-preview.js` 与 `minimized-message-view.js` 管理收起为毛线球后的新消息提示和只读预览气泡（样式在 `static/css/minimized-chat-message.css`，气泡和球之间的毛线、星图和开合动作在 `frontend/app-shell/src/chat-host/minimized-yarn-thread.ts`）。「气泡文字」开着时，收成球后她正在说的话写在她头边的气泡里（`static/avatar/avatar-speech-words.js`，由 `avatar-reaction-bubble.js` 在页面起来后再加载，出场和定位也在那里），这一轮说完才亮球上的未读；头边那一页连续 8 秒没再报「还在说」，就不等了，照平常亮。开关关着时头边不写字，未读照平常亮。代码块和表格只在展开的聊天记录里看：聊天条和球上的气泡里只留她说的话，整条回复只有代码、表格时写一句「写在聊天里了」；她头边在一轮里第一次碰到时写这一句，之后的直接跳过。行内的短代码照写，只去掉反引号。

同目录还有 `bootstrap-state-and-geometry.js`、`geometry-and-messages.js` 等分片，以经典全局脚本按 `templates/index.html` 与 `templates/chat.html` 中写死的同一顺序加载（不是按文件名排序，例如 `resize-drag-and-api.js` 最后加载）。

## 状态合同

聊天 surface 是 `full`、`compact` 或 `minimized`。Compact 内部还有展示、输入、工具/历史等临时 UI 状态；它们不能替代 surface 真相。

- surface 变更由宿主统一提交，React 根据 props/事件渲染；
- 从 minimized 展开时恢复上一个真实 surface，而不是永远回 full；
- Compact 的拖拽表面与按钮/输入等 no-drag 区域必须分离；
- 进入输入、工具扇面或历史时，geometry 变化要通过统一事件同步；
- 页面隐藏、模型切换、idle dock 和教程锁定都必须清理临时 Compact 状态；
- Full 与 Compact 共用消息、语音、道具和历史业务逻辑，只允许呈现差异。

## Geometry 合同

geometry payload 应描述可交互区域的稳定 id、矩形与可选语义。矩形来自当前 DOM 测量，窗口缩放或状态改变后必须刷新。外部宿主可以消费这些矩形来设置 native hit region，但本仓库只保证 producer 结构；不能在这里断言外部 preload 当前实现。

不要用写死像素复制 DOM 布局，也不要让 Electron 专用分支渗入 React 业务组件。

## 输入与历史

Compact 输入仍走普通 composer 提交流程，语音和发送状态与 Full 对偶。历史导出/拖放必须使用现有 React 组件和宿主 action；不能绕过消息验证直接拼 payload。切换 surface 不应丢失未发送草稿或重复发送。

## 验证

```bash
npm --prefix frontend/react-neko-chat test -- --run
uv run pytest tests/unit/test_react_chat_window_static.py tests/unit/test_react_chat_idle_dock_static.py -q
```

手工验收覆盖网页主页、独立 `/chat` 页面和 Electron 环境；后者只有在 N.E.K.O-PC 实测后才能标记通过。

## 修改规则

- 在 React 源码修改聊天 UI，不恢复旧 DOM 聊天实现；
- Full/Compact 同类能力保持结构对称；
- 每个新增 geometry/action 都要有稳定命名和 teardown；
- 原生窗口协议变更要同步外部仓库并分别测试，不能只改单侧。

## 2026-12-03 状态

过去 21 天合入、与 Compact/最小化相关的变化（以代码为准）：

- **语音消息录制界面**（#3690）：完整窗和迷你窗的 composer 增加麦克风入口、录音条和试听，消息列表增加语音气泡。发送链路随后由 #4111 接通：`static/app/app-buttons.js` 通过 `setOnComposerAudioMessage` 注册发送函数，录音经 `/api/audio-message` 离线转写后按文字消息发送；麦克风按钮只在该接口报告当前角色可用、且实时语音未占用时显示。
- **小球上的问话角标**（#4134）：有喵能力问话处于等待回话状态时，React 经 `onNekoPowerAskWaitingChange` 上报，宿主在外壳上标 `data-nekopower-ask-waiting` 并显示角标，不自动展开；同时派发 `react-chat-window:nekopower-ask-waiting-change` 事件供桌面壳使用。
- **毛线球新消息提示与预览气泡**（#4297）：收起后有未读回复时外壳标 `data-minimized-message-unread` 并显示光效；悬停或触屏长按打开可滚动的只读预览气泡。Compact 展开态输入框随换行向上扩展，最多 5 行。

桌面壳里的独立小球窗口由 N.E.K.O-PC 绘制，角标和预览的桌面侧配合在外部仓库，本仓库未验证其当前实现。
