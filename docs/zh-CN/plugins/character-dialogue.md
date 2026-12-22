# 写给角色看的文字

插件写的文字会通过三种途径到角色那里：工具的描述、调用的结果，还有推送。她把这些当便条来读，再用自己的话说出来。这一页讲便条怎么写。

好的便条用一两句大白话说清发生了什么：

```python
self.push_message(
    parts=[{"type": "text", "text": "{MASTER_NAME} 的录屏结束了，一共 2 段。"}],
    metadata={"speech_only": True},
    target_lanlan=self.character,
)
```

`self.character` 是她的名字，在之前某次调用时存下来的。见[谁会收到](./push-message#who-receives-it)。

- 写事实、场景、感受，或者一句她可以说的话。这句话她可能照说，也可能改一改；一轮里只有标了 `speech_only` 的推送、没有任务结果时（实时语音、随用户下一条消息一起送到的推送除外），提示词会引导她用自己的口吻来说。
- 写短一点。ID、日志、JSON，还有讲插件该怎么用的话，都别放进去。
- 她用不上的隐私数据，不要发给她。
- 称呼用[文字里的名字](#names-in-your-text)里的写法。

## 调用工具之前 {#before-a-tool-call}

工具运行的时候，用户可能正等着。这时可以在工具的 `@llm_tool(description=...)` 里请她先应一声：

> 按用户说的分钟数启动专注计时器。用户在等你时，先简单应一声，再调用工具。调用之后，按实际结果回复。

什么时候说、怎么说，由模型决定。如果只是查点东西，或者悄悄把事办了，描述里写清工具做什么、什么时候用就够了。

## 调用工具之后 {#after-a-tool-call}

实际发生了什么，就返回什么。任务只是接下了，就说「接下了」，别说「办好了」。失败了就返回错误，附上一句她用得上的简短说明：

```python
return {
    "output": {"message": "计时器没有启动。"},
    "is_error": True,
    "error": "timer_start_failed",
}
```

这种写法只用于 `@llm_tool`。`@plugin_entry` 要返回 `Err(SdkError("计时器没有启动。"))`，见[返回成功和失败](./entries#returning-success-and-failure)。

工具结果的更多写法，见[返回什么](./tool-calling#what-to-return)。

## 给她一个场景或一句台词 {#sharing-a-scene-or-a-line}

用 `push_message()`：

- `ai_behavior="read"` 给她背景，她不会因此开口。
- `ai_behavior="respond"` 让她就这件事说点什么。

场景可以这样写：「你忙了一下午，有点累了。合适的话，可以说『我想歇一小会儿』。」

用 `"respond"` 发场景或台词时，她通常用不着工具。这时加上 `metadata={"speech_only": True}`，见[只开口说话](./push-message#speech-only-speech-only)。转述别人写的话时，一定要加。

## 该让用户自己看的内容 {#what-the-user-should-see}

别让她念表格、链接或者长文。这些由你直接显示给用户，只把重点告诉她：

```python
# 给用户：全部细节
self.push_message(
    visibility=["chat"],
    ai_behavior="blind",
    parts=[{"type": "text", "text": report}],
    target_lanlan=self.character,
)
# 给她：一句话
self.push_message(
    parts=[{"type": "text", "text": "周报发在聊天里了，5 个目标完成了 3 个。"}],
    metadata={"speech_only": True},
    target_lanlan=self.character,
)
```

要放按钮或者自己排版，用[卡片](./chat-cards)。

## 链接、路径和代码 {#links-paths-and-code}

如果她的回复会念出声（语音聊天，或者开着声音的文字聊天），N.E.K.O 会先把推送或入口结果里的文字改得顺口一些，再给她读：

- 带路径、超过 48 个字符的网址，只剩域名。
- 包含两层以上文件夹的文件路径，只剩文件名。
- 超过 4 行或 240 个字符的代码块，截成一小段预览。
- 代码块里是日志，而且文字里还有正常的句子时，整块去掉。
- `**加粗**` 和行内代码的标记会去掉。

所以长链接她没法复述。链接、路径和代码放进聊天气泡，那里不会缩短。

## 文字里的名字 {#names-in-your-text}

给她看的文字里，不要写「用户」「master」，也不要写死某个名字。用下面两个占位符，N.E.K.O 会按收到文字的角色来填。

| 占位符 | 会变成 |
|---|---|
| `{MASTER_NAME}` | 用户给自己取的名字 |
| `{LANLAN_NAME}` | 角色的名字 |

- 写法要一模一样：全大写，一层花括号。
- 在 f-string 里写两层花括号：`f"{{MASTER_NAME}} 有 {count} 条新消息。"`
- 不要自己填名字。你的插件不知道文字会给哪个角色。
- 文字里的其他花括号没关系，带 `{` 的 JSON 或代码不会出错。
- 名字还没设置时，占位符原样留在文字里。名字设置之后，就没有办法让占位符按字面显示了。

| 位置 | 会不会填 |
|---|---|
| `push_message()` 里她读的文字 | 会 |
| `push_message()` 里用户看到的文字（`visibility`） | 会 |
| Agent 直接调用的入口，结果由她来读时 | 会 |
| 同一个结果显示在喵能力的任务窗口里，或者由使魔（N.E.K.O 里专门干活的 Agent）来读时 | 不会 |
| `@llm_tool` 的结果 | 不会 |
| 卡片和视图（`create_card()`、`create_view()`） | 不会 |
| `plugin.toml` 和装饰器里的名称、描述 | 不会 |

标着「不会」的地方，就直接写「用户」。
