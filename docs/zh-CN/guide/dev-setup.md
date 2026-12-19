# 开发环境搭建

```bash
git clone https://github.com/Project-N-E-K-O/N.E.K.O.git
cd N.E.K.O
uv sync
```

`uv` 选择 `pyproject.toml` 固定的 Python 3.11。Python 模块、脚本、pytest 和临时命令全部通过 `uv run`。重新构建前端需要 Node.js `^22.12.0 || >=24.0.0`，版本范围见根目录 `package.json`。

## 构建前端

```powershell
.\build_frontend.bat
```

```bash
./build_frontend.sh
```

两份脚本都会解包内置 PNGTuber 和 Live2D 模型（Yui Lolita、Yui Origin、Yui Sister），在仓库根目录运行一次 `npm ci`，然后构建三个应用。应用壳输出到 `static/dist/app-shell/`，React 聊天界面输出到 `static/react/neko-chat/`，Vue 插件管理器输出到 `frontend/plugin-manager/dist/`。

## 单独开发一个前端应用

三个应用和两个共享包共用根目录的 `package-lock.json`。锁文件有更新时，在仓库根目录重新运行 `npm ci`。日常开发时在根目录按需选择下面的命令，同时运行多个服务时分别打开终端。

```bash
npm run dev --workspace=frontend/plugin-manager
npm run dev --workspace=frontend/react-neko-chat
npm run watch --workspace=frontend/app-shell
```

插件管理器使用 5173 端口，代理目标为 `VITE_BACKEND_URL`，默认是 `http://localhost:48916`。React 聊天界面使用 5174 端口，生产包由 `templates/index.html` 和 `templates/chat.html` 共用。应用壳的监听命令会自动重建由后端提供的静态资源。

在根目录用 `npm run build`、`npm test`、`npm run typecheck` 分别构建、测试和检查三个应用。进入对应应用目录后可省略 `--workspace` 参数。

如果 npm 11.6.2 在 `npm ls --all` 中将 KaTeX 0.19.1 标成无效，可以用 npm 11.21.0 复查。使用同一份根锁文件时，npm 10.9.2 和 11.21.0 都通过了依赖检查。根目录的 `overrides` 让渲染器和两个数学公式插件使用同一份 KaTeX。

## 启动与验证

```bash
uv run python launcher.py
```

打开 launcher 报告的 URL，首选默认值为 `http://127.0.0.1:48911`。在 `/api_key` 配置 Provider，启动异常查看 `/health`。

```bash
uv run pytest
uv run ruff check .
```

CI 还执行 async 阻塞、禁用日志库、prompt/i18n、LLM budget、API 末尾斜杠、模块分层、文档路径和 core 契约脚本。声称与 CI 等价前请读 `.github/workflows/analyze.yml`。
