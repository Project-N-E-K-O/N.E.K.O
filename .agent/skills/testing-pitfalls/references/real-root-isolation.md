# 测试和真实运行数据目录的隔离

开发机上有一份真实的运行数据（角色名册、记忆、配置、日志）。测试进程一旦解析到这个目录，就会往里写。发生过的后果：角色名册被替换成测试夹具的内容，配置文件被截断，记忆目录下多出几十个夹具目录，日志目录里的旧日志被清掉。名册被抹之后还会有次生现象，比如改名时报「目标目录已存在、拒绝覆盖」——那不是改名功能的缺陷，是名册和磁盘对不上。

## 写进真实目录的两条通路

1. **存储根环境变量泄漏。** `NEKO_STORAGE_SELECTED_ROOT` 及其同族变量（anchor、cloudsave）在 `utils/config_manager/storage_roots.py` 里优先级高于所有目录候选。只要它们留在进程环境里，测试辅助函数里对目录候选打的桩全部失效。来源有两个：
   - 从应用里起的 shell 把变量带给了 pytest；
   - 某条用例走到了会导出布局的代码而没打桩。`launcher_core/runtime.py` 的 `_resolve_storage_layout_for_launch` 和 `plugin/core/host.py` 的 `_refresh_child_storage_layout_env` 都调 `export_storage_layout_to_env(layout)` 直接写 `os.environ`，布局来自机器上真实的存储策略。
2. **导入时的迁移。** `get_config_manager()` 默认 `migrate=True`，而不少产品模块在模块级就调了它（例如 `utils/preferences.py`）。谁第一个被导入，谁就在当时解析到的根目录上跑完整的迁移链。这条通路不依赖环境变量。

## 现有的隔离手段

都在 `tests/` 下，各文件的 docstring 写了每一步为什么在那里：

- `tests/process_isolation.py` 的 `isolate_test_process()`：`tests/conftest.py` 和 `plugin/tests/conftest.py` 在导入任何产品模块之前调它。它先装上写入守卫（见下一条），再做四件事：
  - 设 `NEKO_DO_NOT_TRACK=1`。用量上报的开关在 `utils/token_tracker/reporting.py` 里只在导入时读一次，之后创建的 tracker 会注册进程退出时的上报，所以必须先于导入。
  - 清掉继承来的存储根环境变量。
  - 把日志的兜底目录改到临时目录。
  - 调 `tests/real_root_isolation.py` 把 ConfigManager 的目录解析指到一次性的临时根。
- `tests/real_root_isolation.py`：替换 ConfigManager 的四个目录解析方法（标准数据目录候选、两个旧版候选、旧版应用根候选）。只挡标准目录不够，旧版扫描照样会去读真实的文档目录并在里面建工作区。被测对象就是这套解析的用例，用 `real_root_resolution` fixture 临时换回真方法。
- `tests/storage_root_env_guard.py`：会话开始时丢掉继承值并给出警告；每条用例前后快照并还原那几个变量，改了没还原的用例直接报错并点名。
- `tests/real_data_write_guard.py`：兜底的总闸。上面几条各堵一条「怎么找到真实目录」的路，没人发现的路照样会写；这一条不看路，只看落点。它在改道之前算出这台机器的真实数据目录（应用数据目录、文档目录、日志的两个兜底目录下的 `N.E.K.O`，加上存储策略文件里用户选定的根），用审计钩子在写发生之前拦下落在这些目录里的新建、修改、删除，抛 `PermissionError`，并在那条用例的 setup / call / teardown 结束时判它失败，报出路径和调用栈。只拦写，不拦读。
  - 光拦不够：产品代码把「目录写不了」当成平常事处理（日志处理器吞掉、ConfigManager 换下一个候选），用例照样通过，所以要记下来再判。
  - 用例已经失败时不盖掉原来的原因，拦截记录作为一段附在失败报告里。不在任何用例里发生的（导入、收集阶段，后台线程），算到下一个结束的阶段头上并注明；会话结束时还剩下的，把退出码改成失败。到进程退出都没人判过的（会话结束之后才被拦的写，或者装了守卫却不跑 pytest 的进程，比如自己调 `isolate_test_process()` 的探测脚本），有父进程就交给父进程去判，没有就打到标准错误。
  - 测试起的 Python 子进程也带：测试进程把 `tests/real_data_write_guard_site` 放在 `PYTHONPATH` 最前面，里面的 `sitecustomize.py` 给子进程装同一个钩子，子进程被拦的记录写成文件交回测试进程。`child_process_env()` 给出的环境不管以什么为底都带着守卫，并且把守卫的目录排在最前；守卫的 `sitecustomize.py` 装完钩子会接着执行路径上的下一个 `sitecustomize.py`，所以用例给子进程写的那个照样生效。管不到的：用例手工拼环境时把 `PYTHONPATH` 换掉了的、把自己的 `sitecustomize` 排在守卫前面的、用 `-I` / `-E` / `-S` 起的子进程，不是 Python 的子进程，以及原生库不经过 Python 直接写的文件。
  - `plugin/conftest.py` 也装了它。`plugin/plugins/<name>/tests` 那几棵树只把日志改到临时目录（`process_isolation.redirect_logs()`），数据目录不改道，靠它拦。`neko-plugin check -r` 测仓库外的插件时用 `-p plugin.conftest` 加载同一个文件；不管插件放在哪，它还会在任何 `conftest.py` 被导入之前清掉继承来的存储根变量、把日志改道（`plugin_import_alias.py`），所以插件的 `conftest.py` 在导入时写日志也没事。直接跑 `pytest` 没有这一步，日志要到 `pytest_configure` 才改道。打包版的命令行没有 `tests/`，装不了它，靠环境变量把数据目录指到自己的私有目录。
- `tests/unit/test_pytest_process_isolation.py`、`plugin/tests/unit/test_suite_isolation.py`：守这套隔离本身。其中一条断言 `PRODUCT_MODULES_BEFORE_ISOLATION == ()`，即隔离安装之前没有任何产品模块被导入。

## 写测试时要遵守的

- ⚠️ conftest 里在 `isolate_test_process()` 之前不要导入任何产品模块，也不要把它挪到后面。
- 测试起的 Python 子进程不跑 conftest，只继承了 `NEKO_DO_NOT_TRACK` 和写入守卫。守卫只拦不改道：子进程里一导入产品模块，日志就往真实目录下建，被拦下后那条用例失败。用 `tests/process_isolation.py` 的 `child_process_env(runtime_root)` 生成子进程环境。这些变量只放进子进程的环境，测试进程自己不能带。
- 被写入守卫判失败时，看失败信息里的调用栈是哪个产品函数算出了目录，把它改道到临时目录（进程内照 `tests/process_isolation.py` 的做法，或者在用例里 `monkeypatch` 到 `tmp_path`）。⚠️ 不要捕获那个 `PermissionError`，也不要为了让用例通过去放宽守卫。
- 要设存储根变量的用例用 `monkeypatch.setenv`，它在收尾时还原，不会被守卫点名。
- 测用量上报本身的用例，打桩 `reporting._DO_NOT_TRACK` 并把上报地址指到本地收集器，见 `tests/telemetry_capture.py`。
- ⚠️ 不要拿 `LOCALAPPDATA` 当隔离开关。它同时是 uv 的缓存目录，改掉之后 uv 写不了缓存，会有和本项目无关的用例失败。
- ⚠️ 「把某一处模块级的 `get_config_manager()` 改成 `migrate=False`」解决不了问题：模块级单例有好几处，裸调用有几百处，换一个测试文件触发者就变了。杠杆在 ConfigManager 自己的目录解析上。
- `tests/` 和 `plugin/tests` 是两棵独立的树，各有各的 conftest。验证隔离相关的改动要分开跑，混在一条命令里跑会互相掩盖。

## pytest 之外也会碰真实目录

没有 conftest 就没有隔离。在 pytest 之外执行 `python -c "import memory"` 这样的裸导入，日志模块会在真实目录下初始化并清理旧日志，模块级的 `get_config_manager()` 还可能跑迁移。

- 语法检查只用 `python -m py_compile <文件>`。
- 要确认导入路径，看 `sys.path`，或者把导入放进一条 pytest 用例。
- 临时脚本要导入产品模块时，先自己设好存储根变量指向一个临时目录。

## 测「拦截外发」的钩子

写一个钩子去拦截联网请求（审计钩子、socket 补丁）并自测时，⚠️ 绝不能拿真实的服务地址当测试目标。自测的前提是「拦截已经生效」，而这正是被测的东西：钩子文件只要因为语法错误没加载上，那次自测就是一次真实的外发。

- 目标一律用假的：文档保留网段的地址（`192.0.2.1`）或本机端口，并把目标地址做成可以通过环境变量替换。
- 先单独确认钩子加载了（导入它并打印 `__file__`），再跑任何会联网的东西。

## 排查「谁写了真实目录」

- 怀疑隔离有漏洞时，不要靠比文件修改时间：同时有别的进程在跑就分不清来源。
- 可靠的办法是审计钩子，`tests/real_data_write_guard.py` 就是这么做的，跑测试时一直开着：命中真实根目录的写在发生之前被拦下，调用栈在失败信息里。pytest 之外的脚本要查，可以照它的做法让 `PYTHONPATH` 指向一个只含 `sitecustomize.py` 的目录，在里面用 `sys.addaudithook` 记录 `open`（写模式）、`os.mkdir`、`os.rename`、`os.remove` 这些事件的调用栈。子进程会自动继承。
- 想看一次运行往替身根目录里写了什么，设 `NEKO_TEST_KEEP_APPDATA_ROOT=1`，进程退出时就不删它。
- 更稳妥的做法是先把真实目录换成一棵假的目录树（或者临时改名备份），跑完比较整棵树。

## 日志目录可写性探测

`utils/logger_config.py` 的 `_test_directory_writable` 用带进程号和线程号的探测文件名。早先用固定文件名时，多个进程并发探测会互相删文件，误判「不可写」后回落到文档目录下的日志路径。改这段时保持探测文件名按进程、线程唯一。
