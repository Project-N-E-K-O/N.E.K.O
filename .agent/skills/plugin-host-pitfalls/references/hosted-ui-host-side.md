# hosted UI：宿主这一侧

插件作者怎么写 surface，看 `.agent/skills/neko-plugin/references/hosted-ui-authoring.md` 和 `hosted-ui-api.md`。这里讲改**打包器、桥、UI context** 时要知道的事。

## 1. 模块打包与前后端职责边界

hosted TSX surface 跑在沙箱 iframe 的 `srcdoc` 里，自包含，没有浏览器原生 ESM 模块加载器。surface 一旦引用同插件相对模块（`import './sibling'` 或 `export ... from './sibling'`），宿主就要在注入前把模块编译并链接成一段自包含脚本。

前后端职责分层：**前端精确、后端宁多勿漏**，两边不再各写一份 JS/TSX 扫描器。

| 位置 | 用途 | 做法 |
|---|---|---|
| `frontend/plugin-manager/src/components/plugin/hosted/hostedTsxModule.mjs` | 浏览器运行时（`tsxRuntime.ts` 调 `compileHostedTsxBundle`）和离线检查脚本（`scripts/check-hosted-tsx.mjs`）共用 | 用 Sucrase 自带解析器（`sucrase/dist/parser`）的 token 流分析每个模块：真实的静态 `import` / `export … from`、是否纯类型、导出契约、保留名；再逐模块调 `sucrase`（`.tsx`/`.jsx` 开 `typescript` + `jsx` + `imports`，`.ts`/`.js` 开 `typescript` + `imports`）编译成 CJS 工厂并经 `__require` 链接。缺文件、循环依赖、语法错误、契约违规都在这里报，带 `文件:行:列` |
| `plugin/server/application/plugins/ui_query_service.py` 的 `_hosted_relative_specifier_candidates` / `_load_hosted_tsx_dependencies_sync` | 后端 `/plugin/{id}/hosted-ui/source` 端点决定随入口一起发哪些文件 | 不解析 JS/TSX：线性扫描 `from` / `import` 后面（中间可隔空白和注释）的 `./`、`../` 引号字符串，注释和字符串里的也收；每段注释只扫一次，插件内容放大不出平方级耗时。解析不到的文件、读不出来（I/O 或非 UTF-8）的候选文件都跳过，已收过的文件（含入口自己）不再重复收；遍历用显式栈，不随文件数递归。只保留安全约束：必须落在 `plugin_root` 内、依赖总字节 4 MiB，另有 512 个文件的宽松上限（空文件不占字节，用它兜住读取次数） |

支持的模块形态：同插件相对模块（`.tsx`/`.ts`/`.jsx`/`.js`）与 `@neko/plugin-ui`（`neko:ui`）；支持 `export const/let/var`（含 CJS 实时绑定）、`export function` / `async function` / generator、`export class` / `abstract class`、`export enum` / `const enum`、`export { … }` 列表、同插件相对路径 `export … from` / `export * from`、只含类型的声明，以及入口文件的 `export default`。

明确拒绝（在 `hostedTsxModule.mjs` 编译前与 `check-hosted-tsx.mjs` 门禁统一拦截，报错带 `文件:行:列`）：
- 相对路径与 `@neko/plugin-ui` 之外的裸外部模块（运行时无 npm 包解析器）；
- 动态 `import()`（`srcdoc` 无异步模块加载器）；
- `sucrase` 3.x 在严格模式 CJS 下会擦除或错编的 3 种冷门导出：`export namespace` / `export module`、解构导出（`export const { a } = obj`）、单条语句多声明（`export const a = 1, b = 2`）；
- 顶层名为 `require` / `exports` / `module` 的运行时绑定（链接器的工厂参数）。

为什么这样分层：
- 判断「这是不是顶层的真实 import」要正确跳过字符串、注释、模板、JSX 和正则，而 `/` 是除号还是正则、`<` 是 JSX 还是泛型，只看前一个字符判断不了，需要语法上下文。手写扫描器在这上面反复出边角错（`i++ / 2`、`this.#return / 2`、`for (… of /re/)` 等），而且前后端各一份要同步修。Sucrase 本来就随运行时加载，是完整的 TS/JSX 解析器，交给它就没有这类歧义。
- 后端只决定多发哪些文件：多发一个用不上的文件无害（前端只链接真实导入的模块，多余文件连解析都不做），漏发才有害，所以后端只需「宁多勿漏」，不需要读懂语法。
- 离线检查脚本 `scripts/check-hosted-tsx.mjs` 通过仓库 Python 标准库 `tomllib` 批量解析 `plugin.toml`，用 TypeScript 官方语法树做类型诊断、动态 `import()` 与未遮蔽全局 `api.` 检查，并直接调 `compileHostedTsxBundle` 做运行期编译冒烟。
- `sucrase/dist/parser` 不是公开 API（包没有 `exports` 字段限制，可以深导入），所以 `package.json` 把 `sucrase` 锁在 `~3.35.1`；升级 Sucrase 时先跑 hosted vitest。

前端分析和链接要守住的不变式：

- 只含类型的导入/重导出不进运行时依赖图：`import type …`、`import { type Foo }`、`export type …`、`export { type Foo } from './x'`。单项是否纯类型看 Sucrase 给 token 打的类型标记（它按 TypeScript 的规则处理 `{ type as as Alias }` 这类写法）；语句级的 `import type` / `export type` 在 token 上没有标记，要按语法判断，注意 `import type from './x'` 和 `import type, { a } from './x'` 导入的是名字叫 `type` 的**值**。
- 空的 `import {} from './x'`、`export {} from './x'` 和裸的 `import './x'` 要进依赖图并保留副作用执行（Sucrase 会删掉空的具名导入，所以编译前改写成 `import './x'`）。
- 后端发来的多余文件不会被分析或编译；只有从入口沿真实导入能到达的模块才进链接图。
- 后端不再返回 `PLUGIN_UI_DEPENDENCY_NOT_FOUND`（404）、`PLUGIN_UI_DEPENDENCY_CYCLE`（400）、`PLUGIN_UI_DEPENDENCY_TOO_DEEP`（400）。对应情况由前端报：`Missing hosted TSX dependency: ./x (from ui/panel.tsx:3:22); …`、`Circular hosted TSX dependency: a -> b -> a (closed by the import at b:2:40)`、`Hosted TSX module … is nested too deeply to scan`。安全相关的配额仍由后端返回：`PLUGIN_UI_DEPENDENCIES_TOO_LARGE`（依赖总字节超过 4 MiB，`_HOSTED_TSX_DEPENDENCIES_MAX_BYTES`，入口自身不计）和 `PLUGIN_UI_DEPENDENCIES_TOO_MANY`（候选文件超过 512 个，`_HOSTED_TSX_DEPENDENCIES_MAX_FILES`，读不出来而被跳过的候选也算）。
- 前端链接器在每个模块的工厂开头，按源码顺序先 `require` 该模块的静态运行时相对依赖，再执行模块体，对齐 ESM 的「依赖先执行」语义（Sucrase 自己会把 `require` 留在原 `import` 位置）。纯类型导入不在解析表里，不会被执行。
- 工厂签名是 `function(exports, require, module)`，Sucrase 的输出直接引用这几个名字。插件顶层的同名运行时绑定在编译前统一拒绝（三个名字一视同仁），判断用 Sucrase 给每个标识符标的作用域角色（`isTopLevelDeclaration`）；函数内部、对象属性、类型名不受影响。
- `check-hosted-tsx` 冒烟编译之后，会用 `vm.Script` 把链接好的最终脚本按经典 `<script>` 只解析、不执行，`import.meta`、顶层 `await` 这类只在模块里合法的写法会在这里被拦下。

支持边界：下面这些写法**不支持，也不做专门检测**。遇到时的表现是依赖没被收集或没被识别，面板报 `Missing hosted TSX dependency` 或在运行时出错；请改成右边的常规写法，不要为它们加识别代码。

| 写法 | 改成 |
|---|---|
| `import` / `from` 与路径字符串之间夹 U+FEFF 等非常规空白；`require` 与 `(` 之间夹注释 | 正常空格，`require('./x')` |
| 用 U+2028 / U+2029 结束 `//` 行注释（后端只认 LF 作为行注释结尾） | 普通换行 |
| 跨文件只用于类型的导入写成普通 `import { Props } from './b'`（`Props` 是 interface / type）：依赖分析不判断名字是否只当类型用，按普通运行时导入处理，两个文件这样互相引用时报 `Circular hosted TSX dependency`（报错里会提示改用 `import type`） | `import type { Props } from './b'` 或 `import { type Props } from './b'` |
| 用 `import type` 把类型起别名为 `require` / `exports` / `module`（`import type { HostedApi as exports } from '@neko/plugin-ui'`）：保留名检查只看声明位置，会报这三个名字被占用 | 换一个别名 |
| 默认导出一个非函数值（`const Panel = 42; export { Panel as default }`、`export default 42`）：`check-hosted-tsx` 只按语法确认存在默认导出，不判断类型，打开面板时才报错 | 默认导出一个函数组件 |
| 路径里含引号或反斜杠转义（`import "./it's.ts"`、`'./a\'b'`） | 文件名不用引号和反斜杠 |
| 用 `\u` 转义拼出 `require` / `exports` / `module` 作为顶层名字（`const m\u006fdule`） | 不要用这三个名字 |
| 模块顶层块里用 `var` 声明这三个名字（`if (x) { var require = 0 }`、`for (var module of …)`） | 换别的名字，或改用 `let` / `const` |
| 默认导入名叫 `from`（`import from, { type T } from './x'`） | 换一个绑定名 |
| `import type {} from './x'` / `export type {} from './x'` | 删掉这行 |
| `export const a = 1` 不加分号，下一行以 `expr, [ … ]` 开头 | 语句末尾加分号 |
| `export import X = require('./x')` / `export import A = B.C` | 先 `import`，再 `export { X }` |
| 空模块名 `import ''` | 删掉 |
| TypeScript 的 `import x = require('./y')` | `import x from './y'` 或 `import * as x from './y'` |
| 模块顶层声明 `Object`（`const Object = …`），会遮蔽编译产物里用到的全局 `Object` | 换一个名字 |

相关验证命令（Python 单测在 PR 上由 `plugin-tests.yml` 自动跑；`frontend/plugin-manager` 的前四条在 `unit-tests.yml` 中仅于合入 `main` 后及 `workflow_dispatch` 运行，PR 阶段改到时须在本地跑齐，Playwright hosted e2e 亦按需本地补跑）。

前置条件：`test:hosted-script` 和 `check-hosted-tsx` 用 Python 标准库 `tomllib` 解析 `plugin.toml`，需要 Python 3.11+。脚本依次尝试环境变量 `PYTHON`、仓库 `.venv` 里的解释器、`PATH` 上的 `python3` / `python`，找不到能 `import tomllib` 的就直接失败；只有 Node、或系统只有 Python 3.10 时，先 `uv sync` 建好 `.venv`，或用 `PYTHON=/path/to/python3.11` 指定解释器。

```bash
cd frontend/plugin-manager
npm run test:unit          # post-merge CI 会跑，含 hosted 目录下的 vitest
npm run type-check         # post-merge CI 会跑
npm run test:hosted-script # post-merge CI 会跑，检查脚本自己的 node:test
npm run check-hosted-tsx   # post-merge CI 会跑，扫描内置插件全部 hosted-tsx surface
npm run test:hosted:e2e    # 本地按需跑 Playwright iframe e2e
cd ../..                   # 回到仓库根再跑 Python 测试
uv run pytest plugin/tests/unit/server/test_plugin_ui_query_service.py -q
```

## 2. surface 调入口：只能走桥，只能调 UI action

surface 的 iframe 是 `sandbox="allow-scripts allow-forms"`（Markdown 只有 `allow-scripts`），没有 `allow-same-origin`，来源是不透明的。

- **`allow-forms` 只是为了让 `onSubmit` 能触发**，去掉它浏览器会在派发 submit 事件之前就拦下提交。面板自己的表单仍然不能往外发，也不能让面板重新加载，靠的是三处一起：`hosted/hostedSandbox.ts` 的 `form-action 'none'`、`ui-kit/runtime.js` 开头的 submit 监听和 `form.submit()` 空函数。少一处都有漏的写法。从网络加载的子页面不继承这份策略，能提交它自己的表单；它本来就能用 `fetch` 发，所以没有另外去堵。测试是 `src/e2e/hosted-form-submit.e2e.ts`（happy-dom 测不出来）。

- **直接 `fetch('/runs')` 在浏览器里一定失败。** 请求带的是 `Origin: null`，而插件服务的 CORS 只放行配置的来源和 localhost，并且带凭据（`plugin/server/http_app.py`）。桌面端窗口里能不能通，取决于壳的窗口安全设置，不要依赖它。同一结论在 `.agent/skills/neko-plugin/references/hosted-ui-authoring.md` 的 What the Sandbox Blocks 一节也有。
- **支持的路径是 `props.api.call(actionId, args)`。** 它经 `postMessage` 交给宿主页面，再打到 `POST /plugin/{id}/hosted-ui/action/{action_id}`。
- 桥的后端（`ui_query_service.call_surface_action`）有授权门 `_resolve_authorized_action_entry_id`：只放行出现在这个 surface 的 UI context `actions` 列表里的 action。而 `actions` 列表由插件进程里的 `TenantCommandKernel.collect_ui_actions()`（`plugin/core/tenant_kernel.py`）生成，它**只收带 `@ui.action` 元数据的入口**。普通的 `@plugin_entry` 不在里面，调它得到 403 `PLUGIN_UI_ACTION_FORBIDDEN`。

所以碰到「surface 想调一个普通入口」：

- 做法是给那个入口加 `@ui.action`，并在清单里给 surface `action:call` 权限。
- 不要为了绕过授权门，在 surface 里改回直接 `fetch`。那等于把这个面板做成只在某一种运行环境里能用。
- 「给沙箱来源放行 CORS」或「把所有入口都自动暴露成 UI action」是平台级的改动，不是在单个 surface 或单个插件的 PR 里顺手做的。

## 3. UI context 的 actions 和 provider 是解耦的

`plugin/core/tenant_kernel.py` 的 `TenantCommandKernel.handle_ui_context`（独立进程和共享进程共用）：

- `actions` 只从 `@ui.action` 装饰器的元数据算出来，不执行插件写的任何代码。
- 插件自己写的 `@ui.context` provider 缺失、抛错或超时，都**不能**把 `actions` 一起弄丢。这时返回 `actions` 加一个 `context_error` 字段，渲染路径把它变成一条 surface 警告。

为什么：`actions` 同时是 `api.call` 的授权白名单。以前两者绑在一起，provider 一出问题，面板上每个按钮都 500 `PLUGIN_UI_CONTEXT_QUERY_FAILED`，和真正的原因毫无关系。回归测试在 `plugin/tests/unit/core/test_host_ui_context_actions_decoupled.py`。

聊天卡片的按钮用的 context id 是 `__chat_card__`，它只要 action 列表，不调面板的 state provider。

## 4. 宿主往 handler 里注入的参数

宿主触发入口时会往参数里放一个 `_ctx`。`plugin/sdk/shared/core/entry_runtime.py` 的 `prepare_entry_kwargs` 负责在 handler 的签名接不住它时把它丢掉，包括没有声明 params 模型的入口、零参数入口、只写了 `input_schema` 的入口。

规则：**以后宿主再往 handler 里注入别的保留参数，也要在这里按签名过滤。** 不能指望插件作者都写了 `**kwargs`。文档里教的最简单写法 `async def greet(self, name: str)` 就没有 `**kwargs`，以前点执行直接 `TypeError`。
