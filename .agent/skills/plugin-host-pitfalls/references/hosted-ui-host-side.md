# hosted UI：宿主这一侧

插件作者怎么写 surface，看 `.agent/skills/neko-plugin/references/hosted-ui-authoring.md` 和 `hosted-ui-api.md`。这里讲改**打包器、桥、UI context** 时要知道的事。

## 1. 模块打包与前后端职责边界

hosted TSX surface 跑在沙箱 iframe 的 `srcdoc` 里，自包含，没有浏览器原生 ESM 模块加载器。surface 一旦引用同插件相对模块（`import './sibling'` 或 `export ... from './sibling'`），宿主就要在注入前把模块编译并链接成一段自包含脚本。

前后端职责明确分层，**不在 Python 侧重复手写 TS 语法审查**：

| 位置 | 用途 | 做法 |
|---|---|---|
| `frontend/plugin-manager/src/components/plugin/hosted/hostedTsxModule.mjs` | 浏览器运行时（`tsxRuntime.ts` 调 `compileHostedTsxBundle`）和离线检查脚本（`scripts/check-hosted-tsx.mjs`）共用 | 对入口与每个相对依赖逐模块调已内置的 `sucrase`（`.tsx`/`.jsx` 开 `typescript` + `jsx` + `imports`，`.ts`/`.js` 开 `typescript` + `imports`）编译成 CJS 闭包并经 `__require` 链接；编译前统一校验导入导出契约 |
| `plugin/server/application/plugins/ui_query_service.py` 里的 `_hosted_*` 函数 | 后端 `/plugin/{id}/hosted-ui/source` 端点收集相对依赖文件 | 仅提取顶层相对路径 `import` 与 `export ... from`（跳过纯 `type`），并守住 `plugin_root` 目录边界、404 缺文件、400 循环依赖与 32 文件 / 512 KiB 配额 |

支持的模块形态：同插件相对模块（`.tsx`/`.ts`/`.jsx`/`.js`）与 `@neko/plugin-ui`（`neko:ui`）；支持 `export const/let/var`（含 CJS 实时绑定）、`export function` / `async function` / generator、`export class` / `abstract class`、`export enum` / `const enum`、`export { … }` 列表、同插件相对路径 `export … from` / `export * from`、只含类型的声明，以及入口文件的 `export default`。

明确拒绝（在 `hostedTsxModule.mjs` 编译前与 `check-hosted-tsx.mjs` 门禁统一拦截）：
- 相对路径与 `@neko/plugin-ui` 之外的裸外部模块（运行时无 npm 包解析器）；
- 动态 `import()`（`srcdoc` 无异步模块加载器）；
- `sucrase` 3.x 在严格模式 CJS 下会擦除或错编的 3 种冷门导出：`export namespace` / `export module`、解构导出（`export const { a } = obj`）、单条语句多声明（`export const a = 1, b = 2`）。

为什么这样分层：
- 所有面板（包括用户本地安装的第三方插件）打开时都必经前端 `compileHostedTsxBundle`，契约在前端编译器入口处守一份即可覆盖在线运行与离线检查，彻底避免了过去 JS / Python 两套手写原始 TSX 字符串扫描器在 JSX 文本、TS 泛型、正则前缀与 `export default` 裸正则上双向漂移的问题。
- 离线检查脚本 `scripts/check-hosted-tsx.mjs` 通过仓库 Python 标准库 `tomllib` 批量解析 `plugin.toml`，用 TypeScript 官方语法树做类型诊断、动态 `import()` 与未遮蔽全局 `api.` 检查，并直接调 `compileHostedTsxBundle` 做运行期编译冒烟。

前后端依赖收集仍须保持一致的几个不变式：

- 只含类型的导入/重导出要擦掉、不进运行时依赖图：`import type …`、`import { type Foo }`、`export type …`、`export { type Foo } from './x'`。
- 空的 `import {} from './x'`、`export {} from './x'` 和裸的 `import './x'` 不是只含类型，要进依赖图并保留副作用执行。
- `import { type as kind }` 与 `import type from './x'` 导入的是名字叫 `type` 的**值**，属于运行时依赖。按 TypeScript 的消歧规则，`{ type as }` 和 `{ type as as Alias }` 是名字叫 `as` 的纯类型导入，会被擦除；`{ type as as }` 又是值 `type` 改名为 `as`。前后端扫描器两边要一起改。
- 依赖图的上限：32 个文件、512 KiB（`_HOSTED_TSX_DEPENDENCIES_MAX_FILES` / `_MAX_BYTES`）。
- 嵌套过深、扫描器递归爆栈的模块：后端返回 400 `PLUGIN_UI_DEPENDENCY_TOO_DEEP`，前端抛出 “nested too deeply to scan”，不让裸的 `RecursionError` / `RangeError` 冒出去。
- 前端链接器在每个模块的工厂开头，按源码顺序先 `require` 该模块的静态运行时相对依赖，再执行模块体，对齐 ESM 的「依赖先执行」语义（Sucrase 自己会把 `require` 留在原 `import` 位置）。纯类型导入不在解析表里，不会被执行。
- 工厂签名是 `function(exports, require, module)`，Sucrase 的输出直接引用这几个名字。插件顶层的同名运行时绑定由 `assertHostedReservedBindings` 在编译前统一拒绝（三个名字一视同仁，报错给出 `文件:行:列`），门禁 `check-hosted-tsx` 调同一个函数。判断用的是 Sucrase 解析器给每个标识符标的作用域角色（`isTopLevelDeclaration`），不是文本扫描；函数内部、对象属性、类型名不受影响。
- `check-hosted-tsx` 冒烟编译之后，会用 `vm.Script` 把链接好的最终脚本按经典 `<script>` 只解析、不执行，`import.meta`、顶层 `await` 这类只在模块里合法的写法会在这里被拦下。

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

surface 的 iframe 是 `sandbox="allow-scripts"`，没有 `allow-same-origin`，来源是不透明的。

- **直接 `fetch('/runs')` 在浏览器里一定失败。** 请求带的是 `Origin: null`，而插件服务的 CORS 只放行配置的来源和 localhost，并且带凭据（`plugin/server/http_app.py`）。桌面端窗口里能不能通，取决于壳的窗口安全设置，不要依赖它。同一结论在 `.agent/skills/neko-plugin/references/hosted-ui-authoring.md` 的 What The Sandbox Does Not Have 一节也有。
- **支持的路径是 `props.api.call(actionId, args)`。** 它经 `postMessage` 交给宿主页面，再打到 `POST /plugin/{id}/hosted-ui/action/{action_id}`。
- 桥的后端（`ui_query_service.call_surface_action`）有授权门 `_resolve_authorized_action_entry_id`：只放行出现在这个 surface 的 UI context `actions` 列表里的 action。而 `actions` 列表由 `host._collect_ui_actions()` 生成，它**只收带 `@ui.action` 元数据的入口**。普通的 `@plugin_entry` 不在里面，调它得到 403 `PLUGIN_UI_ACTION_FORBIDDEN`。

所以碰到「surface 想调一个普通入口」：

- 做法是给那个入口加 `@ui.action`，并在清单里给 surface `action:call` 权限。
- 不要为了绕过授权门，在 surface 里改回直接 `fetch`。那等于把这个面板做成只在某一种运行环境里能用。
- 「给沙箱来源放行 CORS」或「把所有入口都自动暴露成 UI action」是平台级的改动，不是在单个 surface 或单个插件的 PR 里顺手做的。

## 3. UI context 的 actions 和 provider 是解耦的

`plugin/core/host.py` 的 `_handle_ui_context`：

- `actions` 只从 `@ui.action` 装饰器的元数据算出来，不执行插件写的任何代码。
- 插件自己写的 `@ui.context` provider 缺失、抛错或超时，都**不能**把 `actions` 一起弄丢。这时返回 `actions` 加一个 `context_error` 字段，渲染路径把它变成一条 surface 警告。

为什么：`actions` 同时是 `api.call` 的授权白名单。以前两者绑在一起，provider 一出问题，面板上每个按钮都 500 `PLUGIN_UI_CONTEXT_QUERY_FAILED`，和真正的原因毫无关系。回归测试在 `plugin/tests/unit/core/test_host_ui_context_actions_decoupled.py`。

聊天卡片的按钮用的 context id 是 `__chat_card__`，它只要 action 列表，不调面板的 state provider。

## 4. 宿主往 handler 里注入的参数

宿主触发入口时会往参数里放一个 `_ctx`。`plugin/sdk/shared/core/entry_runtime.py` 的 `prepare_entry_kwargs` 负责在 handler 的签名接不住它时把它丢掉，包括没有声明 params 模型的入口、零参数入口、只写了 `input_schema` 的入口。

规则：**以后宿主再往 handler 里注入别的保留参数，也要在这里按签名过滤。** 不能指望插件作者都写了 `**kwargs`。文档里教的最简单写法 `async def greet(self, name: str)` 就没有 `**kwargs`，以前点执行直接 `TypeError`。
