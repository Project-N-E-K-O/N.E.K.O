# 在插件里使用 Python 包

插件要用 [PyPI](https://pypi.org) 上的库（比如 `httpx`）时，看这一页。只用标准库和 `plugin.sdk.plugin` 的插件，不需要这里的任何内容。

在插件的 `pyproject.toml` 里声明要用的包：

```toml
[project]
name = "hello_world"
version = "0.1.0"
dependencies = ["httpx==0.28.1"]
```

把它装进插件的 `vendor/` 文件夹：

```bash
uv run neko-plugin sync hello_world --clean
```

重载插件，然后像平常一样 `import`。如果插件会给别人安装，还要看[带编译代码的包](#packages-with-compiled-code)。

如果一个包要联网、启动程序或读文件，也要声明[权限](./permissions#declare-what-you-use)，和你自己的代码一样。

## 添加、更新和移除包 {#add-update-and-remove-a-package}

**在应用里：** 打开**插件工坊**，选中你的项目，再点**依赖**。先停止插件，因为只有插件停着时才能在这个标签页里安装。

1. 点**添加软件包**，填上名称，比如 `httpx`。在**版本**里选**指定版本**，填上版本号。
2. 点**添加并安装**。**仅保存**只写 `pyproject.toml`，什么都不装。
3. 重新启动插件。

要改或要移除一个包，点它那一行的**编辑**或**移除**，再点**保存并安装**。

**安装 / 更新**会把声明过的包全部重装一遍。**检查依赖**能找出缺少的包和互相冲突的版本。它不会真的去导入这些包，所以每次改完都要亲自试一下插件。

用安装版 N.E.K.O 时，第一次安装还会下载 `uv` 和 Python。一次安装最多 20 分钟，到时间就会停止。

**在命令行里：** 改 `pyproject.toml` 里的 `dependencies`，再运行 `sync <plugin> --clean`。

| 规则 | 为什么 |
| --- | --- |
| 导入的每个包都要声明 | N.E.K.O 自带很多包，不声明也能导入。但 N.E.K.O 的任何一次更新，都可能把它去掉。 |
| 每次改完都要同步，再重载 | 启动插件时，不会安装 `pyproject.toml` 里的任何东西，只拿里面的列表和 `vendor/` 比对。少一个包就启动不了，报 `MissingPythonDependencies`，哪怕 N.E.K.O 自己有这个包。 |
| 用 `==` 写死版本 | 写成范围的话，下次同步时，或者在 GitHub 上构建时，可能装上另一个版本 |
| 不要用 `requirements.txt` | `check` 和 `build` 会拒绝它 |
| 不要提交 `vendor/` | 生成的 `.gitignore` 已经排除了它。每次发布时 GitHub 会重新构建。 |

同步失败时，原来的 `vendor/` 保持不变。

要移除最后一个包，请留一个空列表 `dependencies = []`，再运行 `sync --clean` 或点**安装 / 更新**。如果整行都没有，`vendor/` 会被当成你手动建的，原样留着。`precheck` 和 `publish` 从不清空 `vendor/`。

来自网址、Git 或本地文件夹的包，**依赖**标签页会保留，但没法在那里添加。请用编辑器把它们写进 `pyproject.toml`。如果标签页提示这个文件的布局不支持编辑，也这样做。

带 `vendor/` 或 `uv.lock` 的插件，一律在[独立进程](./runtime-model#where-your-plugin-runs)里运行。

## 带编译代码的包 {#packages-with-compiled-code}

有些包含有编译过的代码，每个系统各有一个 wheel，比如 `aiohttp` 和 `numpy`。只要别人会安装你的插件，就要注意这一点：

- 没有 `uv.lock` 时，GitHub 在 Linux 上构建 `vendor/`。所有人拿到的都是 Linux 的文件，这个包在 Windows 或 macOS 上可能加载不了。
- 在自己电脑上运行 `build`，打进去的只有你这个系统的文件。

想知道一个包需要什么，打开它 PyPI 页面上的 **Download files**。文件名以 `none-any.whl` 结尾的 wheel 到处都能用。它依赖的包也要算上。想一次看全，同步之后翻一翻 `vendor/`：以 `.pyd`、`.so` 或 `.dylib` 结尾的文件就是编译过的代码。

你有两个选择：换用纯 Python 的包（用 `httpx`，不用 `aiohttp`），或者带上 `uv.lock`。

## 用 `vendor/` 还是 `uv.lock` {#vendor-or-uv-lock}

| | `vendor/`（默认） | `uv.lock` |
| --- | --- | --- |
| 安装包里有什么 | 装好的库 | 只有一份写明确切版本的列表 |
| 用户要下载这些库吗 | 不用 | 要，首次启动前下载一次。用户会看到带大小的列表，点**安装并启动**。 |
| 带编译代码的包 | 只支持一个系统 | 每个用户拿到适合自己系统的文件 |
| 包可以来自哪里 | 哪里都行 | 只能是 PyPI，而且只能是 wheel |

要用锁文件，先在 `pyproject.toml` 里写明 Python 版本。N.E.K.O 用的是 Python 3.11：

```toml
[project]
name = "hello_world"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = ["aiohttp==3.14.4"]
```

然后生成锁文件，照着它安装，再提交 `pyproject.toml` 和 `uv.lock`：

```bash
uv lock --directory plugin/plugins/hello_world
uv run neko-plugin sync hello_world
```

有了锁文件，`sync` 装的就是锁文件里写的那些版本，`build` 会把 `vendor/` 留在外面。`build --include-vendor` 两样都打进去。

- 每次改了 `dependencies`，都要重新运行 `uv lock`。**依赖**标签页不会替你做。它安装时看的也是 `pyproject.toml`，不看锁文件，所以带锁文件的插件要用命令行来测试。
- 在你自己的电脑上，`check` 仍然要求 `vendor/` 里已经装好包。放在 `plugin/plugins/` 里的插件也是从 `vendor/` 启动，从不按锁文件安装。两种情况都要运行 `sync`。
- 在插件文件夹里运行 `uv run`，会生成一个 `uv.lock`。不需要的话就删掉它，否则下次构建会把 `vendor/` 留在外面。

锁文件有问题时，`sync`、`build`、`precheck` 和 `publish` 都会拒绝：

| 问题 | 怎么办 |
| --- | --- |
| `uv.lock is out of date` | 在插件文件夹里运行 `uv lock` |
| 插件要求的 Python 和 N.E.K.O 的不一样 | 写上 `requires-python = ">=3.11"`，再运行 `uv lock` |
| 某个包只有源码包 | 选一个有 wheel 的版本，或者换一个包 |
| 某个包来自 Git、网址、本地文件夹或别的索引 | 用 PyPI 上发布的版本，或者删掉 `uv.lock`，改为附带 `vendor/` |
| `uv is needed` | [安装 uv](https://docs.astral.sh/uv/) |

如果只是警告某个系统没有对应的 wheel，构建不会停，但这个插件在那个系统上装不了。

## 使用 PyPI 镜像 {#use-a-pypi-mirror}

运行命令或启动 N.E.K.O 之前，把环境变量 `UV_DEFAULT_INDEX` 设成镜像的地址。镜像要登录的话，把登录信息写进地址里。

索引的地址会写进 `uv.lock`。`build` 只接受 PyPI 和它的清华、阿里云、中科大、腾讯镜像，别的索引都不行。
