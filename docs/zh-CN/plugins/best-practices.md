# 最佳实践

这一页有十条每个插件都必须遵守的规则，还有一份发布当天用的检查清单。违反规则的插件在你的电脑上也许能用，到了别人那里却可能出错、泄露隐私，或者直接被拒绝。

`neko-plugin init` 会把同样的规则写进插件的 `AGENTS.md`，所以你用的 AI 编程工具也知道它们。

## 十条必须遵守的规则 {#the-ten-hard-rules}

### 1. 不要改 N.E.K.O 本体 {#_1-do-not-change-n-e-k-o-itself}

只改插件目录里的文件。对 N.E.K.O 本体的改动不会打进你的安装包，用户永远拿不到。

### 2. 只导入公开的 SDK {#_2-import-only-the-public-sdk}

用 `plugin.sdk.plugin`，写适配器时再加上 `plugin.sdk.adapter`。`utils`、`config`、`main_logic`、`memory`、`plugin.core`、`plugin.sdk.shared` 这些模块虽然也能导入，但随时会变，不会另行通知。而且这样一来，用户就看不出你的插件读了什么。

### 3. 不要从 Python 访问 N.E.K.O 的本地服务器 {#_3-do-not-call-n-e-k-o-s-local-servers-from-python}

每台电脑上的端口不一样，地址随时会变，这种调用还绕过了[权限](./permissions)。请改用 `self.plugins`、`self.bus` 和 `self.push_message`，它们都列在 [SDK 参考](./sdk-reference)里。插件自带的网页是另一回事，见[自己的 HTML 页面](./static-ui)。

### 4. 不要用 `print` {#_4-do-not-use-print}

`print` 的输出不会出现在插件日志里。用 `self.logger`。

### 5. 不要把对话、密钥或令牌写进日志 {#_5-do-not-log-conversations-secrets-or-tokens}

用户报告问题时会把日志文件发给别人。只记长度、ID 和错误类型：

```python
self.logger.info(f"回复已生成：{len(text)} 个字符")
self.logger.warning(f"请求失败：{type(error).__name__}")
```

如果必须有一段文字才能查出问题，就自己编一段。

### 6. 不要写死路径 {#_6-do-not-hard-code-paths}

每台电脑上的目录都不一样。要写文件，用 `self.data_path()` 或 `self.cache_path()`。读取插件自带的文件，用 `self.plugin_dir`，但不要往里面写东西：更新插件时整个目录都会换掉。见[文件](./storage#files)。

### 7. 不要阻塞事件循环 {#_7-do-not-block-the-event-loop}

`async def` 里只要有一个慢调用，你这个插件的所有入口都会停住。其他插件往往也会跟着停住，因为几个插件可能共用一个进程。请用异步库，或者 `await asyncio.to_thread(...)`。见[事件循环和阻塞调用](./runtime-model#event-loops-and-blocking-calls)。

### 8. 不要用 `requirements.txt` {#_8-do-not-use-requirements-txt}

依赖包写在 `pyproject.toml` 里。只要有 `requirements.txt`，`check` 和 `build` 就会报错。见 [Python 包](./project-python-packages)。

### 9. 不要提交 `vendor/`、编译好的程序和特别大的文件 {#_9-do-not-commit-vendor-programs-or-very-large-files}

每次发布都会重新生成 `vendor/`。编译好的程序和库只能在一种系统上用。市场对[大小和文件](./cli#limits)也有限制。

### 10. 不要用 `eval`、`exec`、`pickle`、`shell=True` 或 `verify=False` {#_10-do-not-use-eval-exec-pickle-shell-true-or-verify-false}

你的插件和用户拥有同样的系统权限。前四个可能会执行混在数据里的代码，`verify=False` 则让别人能偷看、篡改网络连接。请用 `json`，把命令参数写成列表传入，并且保留 TLS 校验。

### `check` 能查出什么 {#what-check-finds}

| 规则 | `neko-plugin check` |
| --- | --- |
| 2、4、7、10 | 打印一行[建议](./cli-reference#advisory-and-runtime-hints)，但不算失败。只认得出最直白的写法，比如直接写在 `async def` 里的 `time.sleep(1)`。 |
| 8 | 检查失败 |
| 1、3、5、6、9 | 什么都查不出来，要靠你自己看。 |

## 发布之前 {#before-you-publish}

- [ ] `neko-plugin precheck` 通过，而且 `check` 的每条警告你都看过。见[检查级别](./cli-reference#check-levels)。
- [ ] `plugin.toml` 里的 `description` 和 `short_description` 写清楚了插件做什么、什么时候该用它。Agent（N.E.K.O 里负责办事的部分）就靠它们挑插件。见 [plugin.toml](./plugin-toml)。
- [ ] 每个入口都有 `description`，并且返回 `Ok(...)`、`Err(...)` 或它声明的模型。见[入口](./entries#output-contract)。
- [ ] 入口设置了 `llm_result_fields`。没有它，角色通常只知道这次调用已经完成。见[控制 AI 看到什么](./entries#controlling-what-the-ai-sees)。
- [ ] 对输入有要求的入口，在 `params=` 里用了 Pydantic 模型。`input_schema` 只是给调用方看的，不会用来校验。见[使用 Pydantic 模型](./entries#many-parameters-use-a-pydantic-model)。
- [ ] 每项权限都[声明了，并且写了理由](./permissions#declare-what-you-use)。用户拒绝时，插件也[能妥善应对](./permissions#handle-a-refusal)。
- [ ] 慢的入口设置了 `timeout=`。见[超时](./runtime-model#timeouts)。
- [ ] `startup` 很快就返回，也没有重要数据只在 `shutdown` 里保存。见[启动、停止和崩溃](./runtime-model#starting-stopping-and-crashes)。
- [ ] 丢了会让用户心疼的数据，都放在键值存储、数据库或 `self.data_path()` 里。`self` 上的属性每次重载都会丢。见[存储](./storage)。
- [ ] 调用其他插件时处理了 `Err`。见[调用其他插件](./sdk-reference#call-another-plugin)。
- [ ] 依赖包都是纯 Python 的，否则插件要自带 `uv.lock`。见[带编译代码的包](./project-python-packages#packages-with-compiled-code)。
- [ ] Git 仓库里没有密钥、令牌或个人数据。在自己电脑上打的包，会把 Git 忽略的文件也装进去，见[安装包里有什么](./cli-reference#what-goes-into-a-package)。

接下来看[发布和更新插件](./cli)。
