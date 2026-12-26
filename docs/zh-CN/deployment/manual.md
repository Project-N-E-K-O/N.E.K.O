# 源码手动部署

```bash
git clone https://github.com/Project-N-E-K-O/N.E.K.O.git
cd N.E.K.O
uv sync
```

使用 Python 3.11，通过 `uv run` 运行所有 Python 模块、脚本、测试和临时命令。重新构建前端需要 Node.js `^22.12.0 || >=24.0.0`，版本范围见根目录 `package.json`。

## 构建前端

```powershell
.\build_frontend.bat
```

```bash
./build_frontend.sh
```

两份脚本都会解包内置 PNGTuber 和 Live2D 模型，在仓库根目录运行一次 `npm ci`，生成应用壳（`static/dist/app-shell/`）、插件管理器（`frontend/plugin-manager/dist/index.html`）和共享 React 聊天界面（`static/react/neko-chat/neko-chat-window.iife.js`）。

## 正常启动

```bash
uv run python launcher.py
```

launcher 规划端口、启动 memory/main/agent、协调关闭，并在服务前应用暂存的 cloud-save snapshot。使用它报告的 URL；48911 只是首选值。

## 诊断拆分模式

```bash
uv run python -m app.memory_server
uv run python -m app.main_server
uv run python -m app.agent_server
```

从源码单独启动主服务时，前端入口文件缺失或为空会发出警告，服务继续启动。可在仓库根目录运行提示中的构建脚本，或用 `NEKO_SKIP_FRONTEND_BUNDLE_CHECK=1` 关闭此提示。

只有 memory + main 时主 UI 可加载，但 Agent、托管插件、浏览器/电脑控制等需要 agent/tool。拆分模式不复现 launcher 的端口回退与生命周期。

在诊断拆分模式下手动分别启动三个进程时，请在三个终端中导出相同的 `NEKO_INSTANCE_ID`（或统一设置 `NEKO_AUTOSTART_CSRF_TOKEN`；它优先于前者，三个终端要么都设成同一个值，要么都不设）。否则各进程会各自随机生成不同的 `AUTOSTART_CSRF_TOKEN`，导致 `agent_server` 与插件 `console_proxy` 转发到 `main_server` 的内部写请求因 CSRF 校验不匹配返回 `403` / `502`。几个进程都没设时，主页面上的喵能力开关照常能用，因为 `agent_server` 这时不查令牌；但控制台页面上的开关仍会失败，任务要你确认时，聊天窗口里也看不到、答不了，只能到控制台里答。`agent_server` 设了而 `main_server` 拿的是另一个时，主页面上的开关也会失败。

Cloud Save 的 Steam RemoteStorage 路径应通过 Steam/桌面 launcher 验证。拆分 main server 可执行后备 snapshot 导入并通知 memory reload；退出不会自动把运行时变化暂存，需由 Cloud Save Manager 准备上传 snapshot。

在主 URL 的 `/api_key` 选择当前 Core/Assist Provider、填写密钥并运行连通性检查。源码模式不消费 Docker API 初始化变量。`/health` 用于启动诊断。
