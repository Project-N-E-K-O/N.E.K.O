# 角色工作台与本地作品

角色运行时默认关闭。开启 `NEKO_ROLE_RUNTIME=1` 后，每个角色独立维护工作、休闲和游戏状态。启动时依次调用 `expression.install(owner)`、`install_work.install(owner)`、`install_life.install(owner)`。工作台沿用现有聊天输入框、状态提醒和作品卡片。

## 从聊天进入

| 想做的事 | 普通文字或命令 | 结果 |
| --- | --- | --- |
| 各自工作 | 一起工作吧、`/neko work` | 默认安静，允许自主开稿或继续未完稿。不会自动启动番茄钟 |
| 切换场景 | `/neko leisure`、`/neko game` | 结算已工作时间并停止原计时 |
| 专注或休息 | `/neko focus`、`/neko rest` | 在本地核对设置后分别开始 25 分钟专注、5 分钟休息 |
| 查计时、停表 | `/neko timer`、`/neko timer stop` | 停表后可继续各自工作。离开工作模式才停止创作 |
| 点名选稿 | `/neko journal`、`/neko cover` | 选短篇或封面，有对应草稿就继续。工作模式内才累计进度 |
| 看进度、原稿 | `/neko desk`、`/neko show` | 分别读取进度、展示当前稿 |
| 看兴趣册或成品 | `/neko show book`、`/neko show journal`、`/neko show cover` | 在本地聊天卡展示兴趣册或该类最近完成的原件 |
| 设置偏好 | `/neko prefer palette orange`、`/neko prefer title playful` | 将橙色、俏皮标题分别保存为常用选项 |
| 查看、更正 | `/neko preferences`、`/neko prefer palette clear`、`/neko prefer next clear` | 查看当前选择，分别清除常用配色或下一次配色 |

用 `/neko show cover` 请求最近完成的封面。服务端成功发出单张封面卡后，在同一会话紧接着输入“这次标题很好下次用蓝色”。如果原件仍匹配且没有其他封面草稿，下一件封面就会采用蓝色，完稿后恢复常用配色。已经完成的作品保留原件。

聊天窗口不会回传卡片是否显示。因此，即使窗口没能显示图片，只要卡片已成功发出，紧接着的明确配色要求仍可生效。发送失败时不会建立这次反馈的关联。仅发送卡片、表扬或不回应都不会改变配色偏好。未回应也不会降低熟练度。

## 运行与回退

- 自动创作仅保证在从源码首次启动、配置目录为空且没有旧档或预置配置时生效。需开启角色运行时并允许创作。带预置配置的桌面包不保证自动启用，可显式设置 `NEKO_HOBBIES=1`，已保存的关闭选择优先。
- 满足首装条件并成功复制默认角色后，系统会在本地配置目录独占创建空标记 `.companion-hobbies-default`。它不写入个人偏好，不改变空档判断，也不依赖硬链接。首次进入工作模式时角色自行选择本地素材开始创作，不启动番茄钟。
- 没有全局设置记录时，工作台读取本地标记。单独保存模型外观不影响它。界面语言、普通开关和对话设置共用首次建档规则。只要角色运行时和创作均未关闭，首次有效保存就沿用新装默认值，用户明确指定的创作选项优先。已有记录不自动补键。新装默认值生效时，空提交、无效提交或单纯清除选项不会提前建档。无标记或关闭时沿用主线保存规则。
- 旧档缺少 `companionHobbies` 时保留原档，默认不创作。需要创作可显式设置 `NEKO_HOBBIES=1`。已保存的关闭选择优先。进程级 `NEKO_HOBBIES=0`、`NEKO_FOCUS_TIMER=0` 可分别关闭创作和计时。计时仍沿用独立的 `companionFocus` 设置。读取设置失败时跳过对应动作。
- 主聊只取有界状态。普通文字修改本地工作台，独立语音转写不执行创作指令。计时到点使用当前角色的普通状态提示，作品用系统卡展示。用户情绪仅读取已就绪的三个数值。角色倾向接受明确的本地观察，有效期 90 秒，缺少来源时沿用原自主选择。
- 作品、熟练度与偏好保存在应用文档目录下的 `companion/hobbies`。角色标识决定账本，进度按 90 秒定期保存，离开、暂停和退役按实际边界结算。作品在 15、30、45 分钟更新阶段，完成只增加一次熟练度。新一天优先接续未完稿，不计算关闭期间的离线时长。
- 生成使用内置 Markdown 和 SVG 模板。选择、累计、展示和到点提醒均不调用模型。正常聊天本身沿用主聊服务。结束服务后撤下角色运行时开关可回到原行为，已有作品留在磁盘。

阶段变更通过 `await life.update_stage(expected, update)` 提交。`expected` 是确认时已读取的原稿。用户切稿、撤回目标或预算版本已改变时返回 `False`。只有同一阶段的正常计时先完成时，才把最新秒数交给同步回调 `update(ledger, current_work)`。回调应调用账本现有的比较写入方法，返回真实的布尔结果。

## 定向验证

```powershell
uv run --offline --no-sync python -m pytest tests/unit/test_work_session.py tests/unit/test_desk_intent.py tests/unit/test_installed_work.py tests/unit/test_hobby_ledger.py tests/unit/test_installed_life.py
```

上述用例采用合成角色、本地数据库和可控时钟。展示断言截至业务交给聊天组件的卡片，独立于实际浏览器渲染和线上模型回复质量。
