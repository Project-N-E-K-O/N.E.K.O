# 发布和更新插件

插件已经能用了，想放到 [N.E.K.O 插件市场](https://market.project-neko.cn)，或者以后要发新版本，就看这一页。如果只是把插件给某一个人，这些都用不着：在**插件工坊**里，到项目的**概览**标签页点**打包下载**，或者运行 `neko-plugin build`，再把 `.neko-plugin` 文件发给对方。

有两种方式，做的事是一样的：

- **「发布」标签页。** 打开**插件工坊**，选择你的项目，再点**发布**。安装版和源码版都能用。它会显示每一步要做什么、还缺什么，以及该点哪个按钮。
- **命令行。** 需要一份源码（见[快速开始](./quick-start)）。例子里的插件叫 `hello_world`，命令都在 N.E.K.O 根目录运行。

| 步骤 | 「发布」标签页 | 命令行 |
| --- | --- | --- |
| 0. 工具 | **准备工具** | `git`、`uv`，需要的话再加上 `gh` |
| 1. 公开仓库 | **公开仓库** | `create-repo`、`git push` |
| 2. 检查 | **验证工作流** | `precheck`，然后是 GitHub 上的 Verify |
| 3. 审核，只在第一次 | **Market 投稿** | 市场网站 |
| 4. GitHub 上的版本 | **GitHub Release** | `publish` |
| 5. 市场上的版本 | **Market 版本** | `publish` 会一起完成 |

## 开始之前 {#before-you-start}

你需要一个 GitHub 账号，一个验证过邮箱的市场账号，设置好名字和邮箱的 [Git](https://git-scm.com/downloads)，还有 [uv](https://docs.astral.sh/uv/)。安装版会自己准备 `uv`：点一次**准备插件工具**就行。

[GitHub CLI](https://cli.github.com/)（`gh`）不是必需的，但有它会方便些。用 `gh auth login` 登录，或者设置环境变量 `GH_TOKEN`。两样都没有的话，GitHub 每小时只允许读取 60 次，时间较长的 `publish` 可能会卡在这个限制上。

### 发布需要的文件 {#files-that-publishing-needs}

`neko-plugin init` 和**新建插件**会把它们全部创建好：

```text
hello_world/
├── .git/
├── .github/workflows/verify.yml
├── .github/workflows/release.yml
├── .gitignore
├── .vscode/settings.json
├── .vscode/tasks.json
├── README.md
├── __init__.py
├── plugin.toml
└── tests/test_smoke.py
```

如果你的插件比较旧，或者少了其中几个，运行下面的命令。你已有的文件会保留：

```bash
uv run neko-plugin setup-repo hello_world --git --github-actions
```

插件文件夹必须有自己的 Git 仓库。只由 N.E.K.O 仓库跟踪的插件不能发布。

### ID 和版本号 {#id-and-version}

- ID 定了就不能改。用户的数据和市场上的条目都跟着它走。它必须符合 `^[a-z][a-z0-9_]*$`，最多 100 个字符。
- 版本号以 `X.Y.Z` 开头，是有效的 [PEP 440](https://peps.python.org/pep-0440/) 版本，最多 50 个字符。
- 每个版本号只能用一次。撤回之后也不能再用，正式版和 beta 版之间也不能重复。

### 限制 {#limits}

| 对象 | 上限 |
| --- | --- |
| 单个文件 | 2 MiB。常见的图片、音频、视频、字体和模型文件不受限制。 |
| 安装包 | 32 MiB |
| 解压后的安装包 | 128 MiB |
| 文件和文件夹总数 | 5000 |
| 程序、编译好的库、压缩包、wheel 文件 | 不允许 |

市场目前没有强制执行这些限制，`precheck` 也不检查。但还是请遵守，因为它们随时可能恢复。想按这些限制检查安装包，就把环境变量 `NEKO_PLUGIN_MARKET_SECURITY_CHECKS` 设为 `1`，再运行 `precheck`。

## 1. 把插件放进公开仓库 {#_1-put-the-plugin-in-a-public-repository}

**「发布」标签页：** 在**公开仓库**这一步点**创建 GitHub 仓库**。没有 `gh` 时，页面会列出手动操作的步骤。然后用页面上给出的命令提交并推送。

**命令行：**

```bash
uv run neko-plugin create-repo hello_world
```

它会在你的账号下创建公开仓库 `n.e.k.o_plugin_hello_world`，并设为 `origin`。它不会推送，提交和推送要你自己来：

```bash
cd plugin/plugins/hello_world
git add -A
git commit -m "Initial commit"
git push -u origin main
cd ../../..
```

没有 `gh` 的话，就在 GitHub 上创建一个空的公开仓库，不要带 README。推送之前，在插件文件夹里运行 `git remote add origin <仓库 URL>`。仓库名只是习惯，市场接受任何名字。

::: warning 在插件文件夹里提交
Git 命令要在 `plugin/plugins/hello_world/` 里运行。不要把 N.E.K.O 仓库当成你的插件推送上去。
:::

## 2. 通过检查 {#_2-pass-the-checks}

每次推送后，GitHub 都会运行 **Verify N.E.K.O Plugin** 工作流。先在自己的电脑上运行同样的检查。

**「发布」标签页：** 在**验证工作流**这一步点**开始检查**。

**命令行：**

```bash
uv run neko-plugin precheck hello_world
```

只运行 `check` 不够。它不运行 lint、测试和构建。见[检查级别](./cli-reference#check-levels)。

然后推送，打开仓库的 **Actions** 页面，等工作流变绿。

## 3. 提交插件审核 {#_3-submit-the-plugin-for-review}

每个插件只需要做一次。审核员会看你的仓库，这一步还不会发送安装包。

**「发布」标签页：** 在**Market 投稿**这一步登录，选一个分区和 1 到 5 个标签。然后点**创建草稿**，再点**提交审核**。

**命令行：** 没有对应的命令。打开[投稿页面](https://market.project-neko.cn/#/upload)，登录，填写仓库 URL。

市场审核的是某一个确切的提交，也就是你投稿时的那个。等待期间不要改动插件，也不要提高版本号。如果第一个版本是从别的提交构建的，就要重新审核。

| 状态 | 怎么办 |
| --- | --- |
| 已提交、审核中 | 等待 |
| 需要你处理 | 看审核意见，修改代码，提交，运行 `precheck`，再推送。然后点**提交新一稿**，写明改了什么，再点**提交**。在网站上操作的话，把新的提交（`git rev-parse HEAD`）填到你的投稿里。 |
| 已通过 | 发布第一个版本 |
| 已驳回、已撤回、已被取代、已关闭 | 修改代码，推送，再为同一个仓库创建新的投稿 |

新一稿会替换掉正在审核的提交。它不是插件的新版本。

审核通过后，市场上会出现这个插件，但谁都还不能安装。要做完第 4 步才行。

## 4. 发布版本 {#_4-publish-the-version}

**「发布」标签页：** 在**GitHub Release**这一步点**发布到 GitHub + Market**。

**命令行：**

```bash
uv run neko-plugin publish hello_world
```

这条命令依次做下面的事，遇到第一个问题就停下：

1. 检查所有改动都已提交，`release.yml` 是最新的，`origin` 只指向一个 GitHub 仓库。
2. 同步依赖包，再运行发布检查，包括你的测试和一次安装包构建。
3. 检查提交已经推送，运行 `lint`，再检查仓库是公开的。
4. 推送标签 `v<version>`，版本号取自 `plugin.toml`。
5. 等 GitHub 构建好 Release，里面有三个文件：`hello_world.neko-plugin`、`hello_world.market-release-check.txt` 和 `market-evidence.json`。
6. 请市场把这个 Release 发布为正式版。

它从不推送你的代码，只推送标签。它最多等 GitHub 15 分钟（`--timeout`），等市场 30 分钟（`--market-wait`）。这两个选项的单位都是秒。

最后它会打印市场的答复。答复是 `published` 或 `already_published` 时，用户就能安装这个版本了：

| `[MARKET] status=` | 含义 | 怎么办 |
| --- | --- | --- |
| `published`、`already_published` | 版本已经上线 | 什么都不用做 |
| `accepted`、`waiting_build`、`verifying`、`retry_wait` | 市场还在处理 | 晚一点看市场上的版本列表 |
| `pending_review` | 需要审核员看一下，通常是因为它不是从审核通过的那个提交构建的 | 等待 |
| `approved` | 审核员之前已经批准了这个 Release | 看看市场的版本列表里有没有它 |
| `rejected` | 市场拒绝的就是这一个 Release | 修好后发布新版本 |
| `superseded` | 同一版本有了更新的 Release，取代了它 | 看市场上的版本列表 |
| `platform_attention` | 需要市场团队处理 | 联系 N.E.K.O 团队 |

最后三种会让命令失败。其他的都以退出码 `0` 结束。

## 5. 发布更新 {#_5-publish-an-update}

更新不需要重新投稿。

1. 修改代码。
2. 提高 `plugin.toml` 里的 `version`，或者在项目的**概览**标签页改。它必须高于当前的正式版。
3. 先提交，再运行 `precheck`。插件不在 `plugin/plugins/` 里时，有没提交的文件它就会停下。查出问题就改好，再提交一次。
4. 推送，然后像第 4 步那样发布。

```bash
git -C plugin/plugins/hello_world add -A
git -C plugin/plugins/hello_world commit -m "Improve the greeting"

uv run neko-plugin precheck hello_world

git -C plugin/plugins/hello_world push
uv run neko-plugin publish hello_world
```

## Beta 版和更新说明 {#beta-versions-and-release-notes}

`publish` 总是发布到正式版渠道，也不带更新说明。想发 beta 版，或者想写更新说明，就只创建 GitHub Release：

```bash
uv run neko-plugin publish github hello_world
```

在**发布**标签页里，对应的按钮是**仅创建 GitHub Release**。然后登录市场，打开插件的版本页面，选择这个 Release，选正式版或 beta 版，再写上更新说明。

Beta 版不能用同一个版本号变成正式版。要先提高版本号，再发布新的 Release。

## 发布中途停下时 {#when-publishing-stops}

看最后一行 `[FAIL]`。修好以后，再运行同一条命令。它会重新检查一遍，然后接着用已经存在的标签或 Release 往下走。

| 消息 | 怎么办 |
| --- | --- |
| `does not have its own git repository` | 运行带 `--git` 的 `setup-repo`，写法见[发布需要的文件](#files-that-publishing-needs) |
| `uncommitted changes` | 提交这些文件，或者把它们加进 `.gitignore` |
| `git remote 'origin' must ...` | 只连接一个 GitHub 仓库，见[第 1 步](#_1-put-the-plugin-in-a-public-repository) |
| `dependency sync did not pass`、`release checks did not pass` | 原因在上面几行里。`precheck` 也会显示。 |
| `standard release workflow is not current` | 见[更新工作流](#update-the-workflows) |
| `has no upstream`、`HEAD is not pushed` | 运行它打印出来的 `git push` 命令 |
| `is private`、`is not visible` | 在 GitHub 上把仓库设为公开 |
| `Ruff check failed` | 运行 `uv run neko-plugin lint hello_world`，修改它指出的那些行 |
| `remote tag v0.1.0 points to ..., not HEAD` | 这个版本已经存在，而且代码不同。提高版本号。 |
| `local tag v0.1.0 points to ..., not HEAD` | 提高版本号，或者用它打印的命令删掉这个标签 |
| `release workflow for v0.1.0 concluded failure` | 打开链接。如果只是网络问题，在 GitHub 上重新运行工作流，再运行一次 `publish`。如果必须改代码，就提高版本号。 |
| `GitHub API rate limit reached` | 运行 `gh auth login`，或者设置 `GH_TOKEN` |
| `timed out waiting for ...` | 看一下 **Actions** 页面，再运行一次 `publish` |
| `still not accepted after ... s` | 晚一点再通知市场一次，方法见下文 |
| `release_version_not_newer` | 提高版本号。如果打印了市场的链接，就在登录状态下打开它，在那里把这个 Release 发布一次。 |

只想重做最后一步，就在命令里写上 Release 的 URL。在**发布**标签页里，对应的按钮是**仅通知 Market**：

```bash
uv run neko-plugin publish market https://github.com/your-name/n.e.k.o_plugin_hello_world/releases/tag/v0.1.0
```

如果插件还没通过审核，或者投稿时用的是另一个仓库，市场会拒绝。

### 更新工作流 {#update-the-workflows}

**「发布」标签页：** 在**公开仓库**这一步点**预览工作流更新**，再点**应用工作流更新**。

**命令行：**

```bash
uv run neko-plugin setup-repo hello_world --upgrade-github-actions --dry-run
uv run neko-plugin setup-repo hello_world --upgrade-github-actions
```

然后提交并推送。它只会改 `verify.yml`、`release.yml` 和 `ruff.toml`。如果其中有你改过的文件，命令会打印 `[CONFLICT]` 和文件名，什么都不改。这时把你自己的步骤移到另一个工作流文件里，删掉它点名的文件，再运行一次命令。

## 撤回版本 {#withdraw-a-version}

在市场上打开插件的版本页面，填写原因，撤回这个版本。撤回后不能恢复，这个版本号也不能再用。修好插件，发布一个更高的版本。

## 插件在仓库的子文件夹里 {#plugin-in-a-subfolder-of-its-repository}

`publish` 要求 `.git` 直接在插件文件夹里，所以插件在子文件夹里时不能用它。要这样做：

把 `.github/workflows/verify.yml` 和 `release.yml` 放在仓库最外层。在这两个文件里，都要在 `plugin-id` 下面写上插件文件夹：

```yaml
    with:
      plugin-id: hello_world
      plugin-directory: plugins/hello_world
```

然后自己推送标签，比如 `git tag v0.1.0` 和 `git push origin v0.1.0`。Release 准备好后，用它的 URL 运行 `publish market`。

`.github`、`.vscode` 和 `.gitignore` 可以放在仓库最外层，GitHub 在那里能找到。本地的 `precheck` 仍然会说插件文件夹里缺少它们。

还有一个可选的输入项 `package-name`，用来给安装包换个文件名。把它紧接着写在 `plugin-id`、`plugin-directory` 下面，直接写值，不要加引号、注释或 `${{ }}` 表达式。插件有自己的仓库时也能用：`publish` 会从 `release.yml` 里读出这个名字。
