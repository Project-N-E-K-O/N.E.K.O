# 课程结束后的三轮破冰

在课程中点「完成」，回到原来的聊天窗。每轮都应显示两个原生选项。紧凑窗的台词出现在输入条内或上沿，完整窗的台词出现在助手消息里。选项上方不重复台词，不出现额外的「灵感」或关闭按钮。选完第三轮，只显示该支线的收尾台词。中途可以按 Escape 退出。两种情况下都应能继续普通聊天。手动重看不触发破冰。

## 运行

先按 [Electron 联测](README.md) 配好 `QA_ELECTRON`、`NEKO_DESKTOP_SOURCE` 和 Python 环境，并构建聊天和应用壳。用本机回环地址、一次性资料目录和合成角色。宿主保留原课程的本地静态资源和第 11 天的合成记忆。三轮破冰的 `/speak` 只核对已发布的本地台词并返回 `audio_sent: false`，不生成配音，也不应请求预录 MP3。

在仓库根目录执行。每次运行使用新的输出目录。下方命令先走原版课程，再在同一组窗口中测试破冰。

```powershell
$t = 'tests/frontend/yui15_electron'
$runner = "$t/run.cjs"
$peer = @('--host', "$t/story_host.py", '--after', "$t/after.cjs")

node $runner @peer --same-window --day 2 --scenario "$t/day2.cjs" --locale en --story ABA
node $runner @peer --desktop --day 11 --scenario "$t/day11-13.cjs" --locale zh-CN --story BAA
node $runner @peer --same-window --day 13 --choice both --scenario "$t/day11-13.cjs" --locale ja --story ABB
node $runner @peer --desktop --day 13 --choice count --scenario "$t/day11-13.cjs" --locale pt --story BBB
```

- `--story` 接受三位 A 或 B，分别选择当前问题的第一项或第二项。也可设置 `YUI_STORY_PATH`，命令行优先，默认 `ABA`。第 13 天原课的 `--choice` 只控制原剧情结局，两者可以组合。
- `--locale` 支持 `zh-CN`、`zh-TW`、`en`、`ja`、`ko`、`ru`、`es`、`pt`。首句和首轮选项来自 `static/tutorial/yui15/after/NN.json`，后续从 `static/tutorial/icebreaker/episodes/NN.json` 按当天实际分支和语言逐项核对。
- `--same-window` 核对桌宠窗内真实聊天视图的命中区域和父窗。`--desktop` 核对独立紧凑窗的透明空白区和可点击控件。示例使用默认的展开式紧凑输入条。若课程脚本支持完整窗，可加 `--surface full`，此时从完整窗可见的助手消息核对台词。

| 天数 | 原课程脚本 | 特殊条件 |
| --- | --- | --- |
| 2、4、5 | `day2.cjs`、`day4.cjs`、`day5.cjs` | 第 2、4 天只走自然入口 |
| 3、6 | `game.cjs` | 沿用原脚本的入口和活动检查 |
| 7、8 | `profile.cjs` | 设 `YUI15_PHOTO_QA=1` 使用合成头像。第 7 天走合照成功分支 |
| 9 | `day9.cjs` | 沿用原脚本的贴边环境 |
| 10 | `profile.cjs` | 与第 7、8 天共用脚本 |
| 11–13 | `day11-13.cjs` | 第 13 天 `both` 和 `count` 分别检查 `both` 和 `one` |
| 14 | `day14.cjs` | 只走自然入口 |

第 7、8、10 天可在专用 PowerShell 会话中设置 `$env:YUI15_PHOTO_QA='1'`。首次合照使用测试档案头像，验收只检查预览分支。第 1 天走单独的沙发流程，第 15 天由剧场交接。

## 中途退出和重看

```powershell
node $runner @peer --desktop --day 2 --scenario "$t/day2.cjs" --locale ru --story close:B
node $runner @peer --same-window --day 13 --choice count --scenario "$t/day11-13.cjs" --locale ko --story close:AB
node $runner @peer --desktop --manual --day 12 --scenario "$t/day11-13.cjs"
```

`close:B` 在第一轮选 B，第二问显示后按 Escape。`close:AB` 依次选 A、B，第三问显示后按 Escape。两条路径都应停在已选的前缀，不能自动补完。重看用例要求原课程结束后至少 3.5 秒内没有接话面板、没有破冰预约，也没有新增当天完成记录。

## 报告核对

- `report.json` 的 `pass` 应为真。`after.layouts` 每轮记录一个原生选项区及其实际矩形，`count` 都应为 2。两条文案必须与当前语言和分支匹配。点击前会检查原生命中，`after.presses` 与 `after.visual.hits` 必须一致，`0` 和 `1` 对应第一项和第二项，`escape` 对应可信的键盘退出事件。
- `after.visual.seen` 记录通过可见性检查的台词编号，`positions` 记录紧凑窗的台词位置或完整窗的 `history`。`oldControls` 和 `leafPanel` 都应为假。前者检查旧标题和多余的控制按钮，后者检查收尾是否仍有选项区。报告不包含台词原文、普通消息、身份或草稿。
- 宿主核对同源、合成身份、当前控制窗口、专用会话编号和每次增加一位的路径。确认 `begin` 与 `finish` 后状态保持 `pending`。三轮完成的 `story.reason` 为 `icebreaker_handoff`，中途关闭为 `icebreaker_story_dismissed`。两者都只开启和关闭各一次，结束后 `active` 为假。
- 第 13 天沿用刚说过的那一句，不能再次请求开场语音。静默流程可以没有 `/speak` 请求。 `story.speeches` 只记录收到的节点路径。宿主不接外部服务，不会验证合成音质或模型回复。
- 选项不能把玩家的回答留在普通输入框。接手后用原生输入接口写入一个省略号，再用退格删除，等待后确认仍可继续输入、没有复开剧情。 `start_session`、`stream_data`、`external` 都应为零。失败时可查 `after-*.png` 和报告内的窗口与宿主状态。
