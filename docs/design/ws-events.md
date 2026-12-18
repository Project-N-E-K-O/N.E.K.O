# WebSocket 事件契约

`config/ws_events.py` 按连接和消息方向登记协议。主聊天连接 `/ws/{lanlan_name}` 用 `type` 区分服务端下行事件，用 `action` 区分上行动作。网页和 Electron 聊天窗口使用同一份类型。音频二进制帧和上游模型服务的协议由各自的传输实现处理。

| 连接 | 下行 | 上行 |
| --- | --- | --- |
| 主聊天，含串门展示、游戏生命周期和浏览器配对 | `WsEventType` | `WsAction` |
| 串门媒体传输 | `VisitTransportEventType` | `VisitTransportAction` |
| VMC | `VmcEventType` | `VmcAction` |
| 浏览器字幕观察，判别字段为 `kind` | `BrowserViewingEventKind` | `BrowserViewingActionKind` |
| 插件管理与运行 RPC | `PluginRpcEventType` | `PluginRpcAction` |
| 插件日志 | `PluginLogEventType` | 无应用层上行动作 |

## 增改事件

1. 在对应枚举中添加成员。主聊天事件的第一个值是协议名，后面列出每个生产者都会填入的字段名。可选字段不用列出。允许字段值为 `None`，具体类型和业务校验由调用方负责。
2. 主聊天发送端优先用 `WsEventType.AUDIO_DONE.frame(speech_id=speech_id)` 这类构造器。构造器返回普通字典，保留字段值，拒绝遗漏必填字段或覆盖 `type`。发送顺序、麦克风租约、多终端复制规则仍由原模块负责。新增设备控制事件时检查 `terminal_control` 的只读终端隔离规则。
3. 在前端添加处理器并运行下列命令。生成文件 `frontend/shared-contracts/ws-events.ts` 导出 `WsEventType`、`WsFrame`、`WsAction` 和独立通道类型。类型声明约束已知事件的最小字段集合，不拒收新版本服务端发送的额外字段。
4. 确认新事件的发送方、接收方和权限边界均有用例。主聊天的 `pong` 和四个 `visit_cat_*` 事件分别由心跳机制、串门通用转发处理。`cozy_audio`、`expression`、`screen_share_error` 保留旧服务端接收兼容。

```powershell
uv run python scripts/check_ws_events.py --write
uv run pytest tests/unit/test_ws_events.py tests/unit/test_voice_control_plane_contract.py
npm --prefix frontend/app-shell run typecheck
npm --prefix frontend/app-shell test
```

## 检查范围

Analyze 工作流运行 `scripts/check_ws_events.py`。它解析 Python AST，从 WebSocket 发送调用、展示适配器和排队前的协议构造函数回溯消息。检查顶层判别字段、共享构造器和完整字面量消息的必填字段、已登记事件的生产者和 TypeScript 文件是否同步。存在多次赋值或合并时，只有在所有候选字典都缺少某个必填字段时才报告缺失。动态键和未知展开项无法静态确认字段集合，仍检查能解析的事件名。前端单测用 TypeScript AST 逐项比对分发器。

主聊天上行动作按 `websocket_endpoint` 的接收循环核对。提前结束当前帧的分支和带未知动作兜底的分发链才计为处理器。日志、输入门禁和只读终端等辅助路径仍检查动作名拼写，不能替代主连接的处理器。

扫描支持同文件变量别名、序列化、条件分支、常见字典更新、局部转发函数和一层直接导入的常量或构造函数。对明确构造但判别值无法解析的消息会报错。动态加载、任意层跨模块调用、任意队列消费者、运行时透传数据以及插件自行定义的服务代理流量无法完整静态追踪。新增此类发送路径时应在构造处使用共享契约，给扫描器补充明确的发送边界和正反例。普通业务记录、嵌套内容块和 HTTP 响应中的 `type` 不会仅因同名字段而被当成 WebSocket 消息。
