# 架构概览

## 下一代认知架构 {#cognition}

实时语音模型负责当下这段对话。共同的记忆和未完成的事，还要延续到下一次见面。N.E.K.O. 把对话、判断、人格与行动组织在同一个角色之下，让她能同时照顾眼前的人和手里的事。

![Yui 位于中央，Brainstem 如神经网络般环绕 Talker、Thinker、Worker 和 Persona，协调她何时听、何时说、何时行动。](/cognition.svg)

| 职责 | 承担的工作 | 在代码中的落点 |
|---|---|---|
| **Talker** | 实时交谈，识别打断，用角色的语气决定怎样回应。 | 主会话与表达层 |
| **Thinker** | 在需要权衡时读取相关事实，提出有时效的建议。 | 独立判断与会话分支 |
| **Persona** | 维护角色身份、人设、偏好和记忆，按当前话题取回需要的部分。 | 角色资料、记忆服务与活动记录 |
| **Worker** | 调用工具、插件或使魔，跟踪任务状态和实际结果。 | 计时器、任务宿主与插件 |

**Brainstem** · 图中的外环是四种分工共用的本地控制机制。它负责分配注意力、确认输入归属、处理中断、淘汰过期结果并管理资源预算。即使模型还在思考，程序也能先处理打断。

### 为什么适合 Live 模型

- **交谈不用等推理结束。** 语音会话可以继续听，后台任务有自己的进度。启动独立判断不会给语音首句增加一次必须等待的推理。
- **让任务拥有自己的上下文。** 角色会话可以用 `fork` 建立分支，分支用 `publish` 发布精简的结果，主会话用 `read` 核对角色、版本和时效。过程留在分支里。
- **让用户决定节奏。** 播报被打断、任务被取消、建议已过期是三件事。提醒和任务结果还要经过投递判断，不能因为后台刚完成就抢话。

四个名字描述职责，程序与模型可以分担。底层由三个 Python 服务协作。不同供应商支持的打断、工具和上下文更新方式各有差异，Live 指实时语音与视觉模型这一类能力。

::: tip 源码版试用
角色运行时默认开启。要关闭，设置 `NEKO_ROLE_RUNTIME=0` 后重启。独立判断需要明确设置 `NEKO_ROLE_RUNTIME=1` 和 `NEKO_DELIBERATION=1`，并配置判断来源。模型调用可能单独计费。[试用与回退](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/design/role-runtime-preview.zh-CN.md) · [独立判断](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/design/role-deliberation.zh-CN.md)
:::

[关于 N.E.K.O.](/zh-CN/about)

## 服务如何部署

Project N.E.K.O. 由三个 Python 服务组成。主服务器负责 UI 和实时会话，记忆服务器负责持久记忆，Agent 服务器记录并执行角色派发的任务。启动器可以合并运行这三个服务，也可以分进程运行。

::: details 展开原有服务与模块图
![架构图](/framework.svg)
:::

## 主要服务

| 服务 | 默认端口 | 独立启动入口 | 职责 |
|---|---:|---|---|
| **主服务器** | 48911 | `app/main_server/__main__.py` | Web UI/静态资源、REST API、浏览器 WebSocket、逐角色会话、外部 TTS |
| **记忆服务器** | 48912 | `app/memory_server/__main__.py` | 对话接收、近期上下文、事实/反思/persona、启动上下文渲染与召回 |
| **Agent / Tool Server** | 48915 | `app/agent_server/__main__.py` | 能力状态、喵能力（NekoPower）宿主（任务台账、派发、task agent）、取消与任务汇报 |

每个服务的 FastAPI app 与实现都位于对应 package 中。特别是 Agent 实现位于 `app/agent_server/`。

Agent 进程还会在独立线程中，于 `127.0.0.1:48916` 托管内嵌的 user-plugin FastAPI 服务。它是第二个 HTTP listener，不是第四个主要进程。

## 通信图

下图展示多进程模式。[合并模式](/zh-CN/architecture/three-servers)默认在共享事件循环上投递受管内部请求和 Agent 事件。

```text
浏览器
  │ HTTP + WebSocket
  ▼
主服务器 :48911
  ├── HTTP ───────────────> 记忆服务器 :48912
  ├── HTTP control ───────> Agent Tool Server :48915
  ├── HTTP proxy/call ────> 内嵌 User-Plugin :48916
  └── ZeroMQ bridge
       PUB  :48961 ───────> Agent SUB       session/lifecycle 事件
       PUSH :48963 ───────> Agent PULL      可靠 turn-check request
       PULL :48962 <─────── Agent PUSH      ACK、任务更新、汇报
```

多进程下，Main 绑定三个 ZeroMQ socket，Agent 连接对应的 socket。合并模式启用事件直连时，Main 保留 PUB 和接收插件消息的 PULL。Agent 汇报没有 HTTP 回退。

## 关键运行时模式

### 逐角色 ownership

`app/main_server/character_runtime.py` 为每个 `lanlan_name` 拥有一个 role-state slot：`LLMSessionManager`、异步 WebSocket lock、sync-message queue 和 cross-server connector asyncio task。非活动 manager 可在停止长期任务后替换；活动中或启动中的 manager 会被保留。

### 显式会话模式与条件热切换

文本输入使用 `OmniOfflineClient`，音频输入使用 `OmniRealtimeClient`；manager 不会在两者间静默 failover。Pending-session 准备由回合/token 阈值、renew 状态或排队上下文触发，并非每次启动会话都无条件执行。

### Async、线程与进程边界

- FastAPI lifecycle、WebSocket I/O、模型回调、cross-server connector 和主服务器侧 Agent bridge 协调运行在 asyncio 上。
- 外部 TTS provider worker 运行在逐角色线程中，通过请求/响应队列通信。
- Agent ZeroMQ bridge 使用后台接收线程包装同步 socket，以兼容 Windows Proactor loop。
- 内嵌 user-plugin HTTP server 在自己的线程运行，但与 Agent 共用一个进程。
- Memory 与 Agent 在两种模式下都各自管理状态，调用方通过服务路由和事件桥访问。

## 下一步

- [三服务器设计](/zh-CN/architecture/three-servers) —— 服务 ownership 与启动边界
- [数据流](/zh-CN/architecture/data-flow) —— 浏览器输入、模型输出与持久化路径
- [会话管理](/zh-CN/architecture/session-management) —— 模式选择与热切换生命周期
- [记忆系统](/zh-CN/architecture/memory-system) —— 持久化、自动渲染与按需召回
- [Agent 系统](/zh-CN/architecture/agent-system) —— 任务工具、喵能力宿主、汇报与事后检查
