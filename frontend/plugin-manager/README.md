# NekoPower 控制台前端（插件管理器）

桌面端和网页端的 NekoPower 窗口：使魔、插件、知识库、设置，以及开发者中心（插件工坊、打包、运行记录、插件诊断等）。它由插件服务（默认端口 48916）在 `/ui/` 下提供。

写插件看 [docs/plugins](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/docs/plugins)。改 Hosted TSX 的运行时或打包器，先读 `.agent/skills/plugin-host-pitfalls/references/hosted-ui-host-side.md`。

技术栈：Vue 3、TypeScript、Pinia、Vue Router、Element Plus、Axios、Vite、Vitest、Playwright。

## 开发

下面的命令都在仓库根目录执行。首次检出，或根目录的 `package-lock.json` 更新后，先运行一次 `npm ci`；跑过 `build_frontend` 脚本就不用。

```bash
npm run dev --workspace=frontend/plugin-manager          # 开发服务器
npm run build --workspace=frontend/plugin-manager        # 类型检查并构建
npm run type-check --workspace=frontend/plugin-manager
npm run test:unit --workspace=frontend/plugin-manager
npm run check:i18n --workspace=frontend/plugin-manager
npm run format --workspace=frontend/plugin-manager
```

进入 `frontend/plugin-manager/` 后可以省略 `--workspace`。

开发页面在 `http://localhost:5173/ui/`。后端默认不信任这个来源，启动插件服务前要在它的环境里设置：

```text
NEKO_PLUGIN_MUTATION_ALLOWED_ORIGINS=http://localhost:5173
```

否则页面拿不到 CSRF token，启停、安装这些写操作都会被拒绝。换了地址或端口就填实际的完整来源，多个用逗号分隔。名单里的网页能读到主服务和插件服务共用的实例 token，只填可信的开发页面；正式部署不需要这一项。

| 环境变量 | 作用 |
| --- | --- |
| `VITE_BACKEND_URL` | 开发代理转发到哪里，默认 `http://localhost:48916` |
| `VITE_API_BASE_URL` | 浏览器里的程序直接请求哪个地址，写在 `.env` 里 |

开发代理只转发用到的后端路由，准确的名单在 `vite.config.ts`。新增后端路由时在那里补一条，不要放行整个 `/api`。

## 目录

| 目录 | 内容 |
| --- | --- |
| `src/views/` | 页面；路由在 `src/router/` |
| `src/components/` | 组件，按功能分目录（`plugin/`、`authoring/`、`power/`、`knowledge/` 等） |
| `src/components/plugin/hosted/` | Hosted TSX 的编译、桥和 UI 组件 |
| `src/api/` | 后端接口。组件不直接发请求 |
| `src/stores/` | Pinia 状态 |
| `src/composables/`、`src/utils/` | 共用逻辑 |
| `src/i18n/` | 八种语言的文案。公共的在 `locales/`，按页面拆开的各有自己的目录；改一条就改全八种 |

## 插件工坊

在「开发者中心 > 插件工坊」。前端在 `src/components/authoring/`，给作者看的说明在 [docs/plugins/coding-agents.md](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/coding-agents.md)。这里只记实现上要知道的：

- 项目清单存在运行数据目录的 `plugin-authoring.json` 里，只有项目 ID 和源码目录。名称、版本、入口每次从项目的 `plugin.toml` 读。
- 添加已有目录时，目录名必须等于插件 ID，ID 不能和已安装的插件或别的项目重复。目录不见了只标记状态，不会自动移除。
- 项目插件的来源是 `project`。它不会自动启动，也不能在插件页卸载。「从工作台移除」会停掉插件、移出列表，不删磁盘上的文件。
- 「依赖」页的行为见 [Use Python packages in a plugin](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/project-python-packages.md)。
- 「发布」页的检查、建仓和发布任务要用插件工具环境：源码版直接可用，桌面版先在「准备工具」这一步点一次「准备插件工具」。

## 测试

| 命令 | 内容 |
| --- | --- |
| `test:unit` | 全部 Vitest |
| `test:hosted`、`test:hosted-script` | Hosted TSX 运行时和检查脚本 |
| `check-hosted-tsx` | 编译内置插件的全部 TSX 面板；后面加 `-- plugin/plugins/<id>` 只查一个 |
| `test:hosted:e2e`、`test:boot:e2e` | Playwright：面板 iframe、启动和布局 |

这些在 PR 上不自动跑，只在合入 `main` 之后跑；`test:hosted:e2e` 完全没有接入 CI。改到这里时请在本地跑相关的那几条。
