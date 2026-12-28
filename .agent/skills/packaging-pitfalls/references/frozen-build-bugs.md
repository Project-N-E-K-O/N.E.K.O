# 冻结版才出现的问题

这一类问题的共同点：源码模式正常、单元测试全绿，只有 Nuitka 编出来的二进制出错。PR 的 CI 不编 Nuitka，所以只能靠 nightly、本地最小复现和静态守卫发现。

## Nuitka 4.3.1 丢返回值（#3491）

**症状**：冻结版里某个函数的返回值变成 `None`；同步函数还可能静默退出（退出码 0）或段错误。

**触发形状**：`try` 块里 `return`，同一个 `try` 的 `finally` 里含 `while` 循环。

```python
try:
    return value          # 返回值在这里被丢掉
finally:
    while not done():     # finally 里有 while
        ...
```

不受影响的写法：`finally` 里用 `for`；或者先把值存进变量，`try/finally` 结束后再 `return`。4.2.x 正常。

**现行规则**：

- `build-desktop.yml` 和 `build-desktop-linux.yml` 都锁 `nuitka==4.2.2`，本地打包脚本用同一个版本。三处一起改。
- 守卫 `tests/unit/test_no_return_through_looping_finally.py` 用 AST 扫描所有可能进包的 `.py`，发现这个形状就失败。被它拦下时按「先存值、后 return」改，`main_logic/voice_identity_service/resource_manager.py` 的 `_run_worker` 是现成的例子。
- 升级 Nuitka 之前，先用上面这个最小形状编一个小程序，确认新版已经修好；不要为了跟上新版直接解锁。

**怎么查**：冻结版里「返回值莫名其妙是 `None`」，而同一段代码源码模式没问题，先怀疑编译器，再怀疑业务逻辑。当时的现场是唤醒词冒烟拿 worker 结果做下标访问时报 `TypeError`。

## Nuitka 4.2.2 编译期崩溃 `listcomp_1__.0_clone`（#4075）

**症状**：Nuitka 在编译阶段就停下来，报内部断言 `AssertionError: listcomp_1__.0_clone`（推导式种类不同时，名字里的 `listcomp` 会变）。整个桌面构建三个平台一起红，源码模式和单测全绿。

**触发形状**：`finally` 里有列表、集合或字典推导，并且它所在的 `try` 有两种及以上的出口。出口分四种：正常走完、`return`、`break`、`continue`。Nuitka 按出口种类各复制一份 `finally`，两份复制里的推导式临时变量重名。

```python
try:
    with lock:
        return value      # 出口一：return
                          # 出口二：编译器静态地认为 with 之后能正常走完 try，
                          # 因为上下文管理器的 __exit__ 可能吞掉异常；普通锁运行时
                          # 走不到这里，这个形状照样触发
finally:
    stale = [k for k in handlers if k.startswith(prefix)]   # finally 里有推导式
```

不受影响的写法：同一种出口有多个（两个 `return`、两个 `break`）；只靠异常离开；`finally` 里用普通循环；生成器表达式（它的函数体是独立函数，但第一个可迭代对象在 `finally` 里求值，那里的推导式照样算）。

**改法**：`finally` 里把推导式改成普通循环，比如 `for key in list(handlers): if ...: del handlers[key]`；或者让 `try` 只剩一种出口。

**守卫**：`tests/unit/test_no_comprehension_in_multi_exit_finally.py` 扫描所有可能进包的 `.py`（包括 `plugin/tests`，因为打包用了 `--include-package=plugin`）。当时触发的是 `plugin/tests/unit/sdk/shared/test_permission_narrowing.py` 的 `_host_scan`。

**怎么复现**：只编出问题的那一个文件，不跑整个打包：`python -m nuitka --module --nofollow-imports --generate-c-only <file>.py`。这个崩溃发生在 Python 层的优化阶段，不需要 C 编译。

## Windows 编译内存耗尽 `C1002`（`google.genai.types`）

**症状**：只有 Windows 挂在 Nuitka 步骤，MSVC 报 `fatal error C1002: compiler is out of heap space in pass 2`，时好时坏。同一时刻在编的小文件（见过 `httpcore` 的几个）可能一起报，看哪个文件每次都在。

**根因**：`google-genai` 从 1.75.0 升到 3.12.0（#5113）后，`types.py` 从 777 KB 涨到 929 KB，转成的 C 文件太大。

**现行做法**：三处 Nuitka 步骤都加 `--noinclude-custom-mode=google.genai.types:bytecode`，这个模块以字节码进包、不转 C，由 `tests/unit/test_genai_packaging_contract.py` 守着。不要改用 `--nofollow-import-to`，那会把模块排除在包外，Gemini 运行时直接 import 失败。

**以后再遇到别的大文件**：从日志里找到每次都报的那个模块，用同样的写法处理。

## PyAV 的影子 `.py`（#3212）

**症状**：冻结版 import `av` 的子模块时报 `No module named 'cython'`。实测观察：macOS 上如果包里恰好带了 Cython，报的是 `Shadow` 模块相关的另一种错误。

**根因**：PyAV 的 wheel 里，一部分扩展模块旁边带着同名的 Cython 纯 Python 模式 `.py` 源码（里面有 `import cython`，不一定在首行）。`--include-package=av` 会遍历目录，把这些 `.py` 编进二进制，运行时盖掉真正的 `.pyd` / `.so`。

**现行做法**（三处 Nuitka 步骤一致，由 `tests/unit/test_pyav_packaging_contract.py` 守着）：

- 用 `--include-module=av`，让子模块走正常的 import 解析去选扩展模块；
- 加 `--no-prefer-source-code`，把「扩展模块优先」显式钉住。Nuitka 把这个默认值标为未决，翻成源码优先就会复现同样的失败；
- 不允许出现 `--include-package=av` 或 `--prefer-source-code`。

Nuitka 版本现在虽然锁了，这两个参数和契约测试仍然保留：它们表达的是「必须用扩展模块」这个意图，不依赖某个版本的默认行为。

**连带的一点**：`av.video.frame.to_image()` 在扩展模块内部才 import PIL，Nuitka 看不到这条依赖，目前靠别的模块顶层 `import PIL` 把它带进包。`scripts/check_frozen_media.py` 的冒烟覆盖这条路径；如果哪天清理掉了那些顶层 import，这个冒烟会红。

**推广**：其他 wheel 只要是「同名 `.py` 和扩展模块并存」，理论上同样会中招。新增带原生扩展的依赖、并且打算用 `--include-package` 时，先看一眼 site-packages 里它的目录结构。

## 冻结版的验证都在哪

`build-desktop.yml` 的 `build-python` 任务在 Nuitka 之后依次跑：

| 步骤 | 查什么 | 平台 |
|---|---|---|
| `Smoke test frozen Owner voice identity runtime` | 起冻结的可执行文件跑声纹冒烟，看退出码和成功标记 | Windows |
| `Verify bundled offline assets` | 向量模型、tiktoken 缓存、端点检测和声纹权重逐个文件非空，且权重只打包一份 | 全部 |
| `Verify frozen Windows wake runtime with pinned model` | 唤醒词运行时加模型的冒烟 | Windows |
| `Verify Nuitka dist invariants` | `check_nuitka_dist.py`（资源在不在、插件载荷和分阶段清单是否逐字节一致）和 `check_frozen_media.py`（PyAV、编解码、worker） | 全部 |
| `Verify dist CPU architecture` | `check_dist_arch.py` 读每个原生二进制的头 | 全部 |

`check_nuitka_dist.py` 明确不做两件事：不启动可执行文件；不检查编进二进制的 Python 模块（从外面枚举不出来）。所以「某个包没被编进去」这类问题，它查不到，要靠冒烟或者源码层的守卫。

给冻结版加新能力时，如果它依赖动态导入、子进程或原生库，考虑照声纹和唤醒词的做法加一个环境变量开关的冒烟入口。

## 本地最小 Nuitka 复现的注意事项

以下是在 Windows 上实测观察到的：

- 输出目录用短路径。路径太长时拷贝 DLL 会因为超过系统路径长度上限而失败。
- 多个 Nuitka 构建不要并行跑，它们共用缓存目录，会互相抢文件。
- 工作目录不要设在仓库里，Nuitka 的崩溃报告会写进当前目录。
- 非 standalone 模式编出来的程序，运行前要把 Python 安装目录加进 `PATH`，否则找不到 `python311.dll`。

## 编进二进制的常量

- `config/application.py` 的 `APP_VERSION` 被编进可执行文件。改完必须全量重编；只重跑校验、签名和封包的「续跑」出来的包，版本号还是旧的。
- 判断一个 dist 是什么时候编的，不要看可执行文件的修改时间（签名会刷新它），看 Nuitka 中间目录里生成的 `.c` 文件的时间。
- 不要用搜字符串的办法在可执行文件里确认版本号：包里的更新日志等数据本身带着多个版本的字符串，新旧版本都能搜到。
