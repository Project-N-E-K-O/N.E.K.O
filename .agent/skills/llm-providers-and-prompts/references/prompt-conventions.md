# 提示词约定：分隔符与水印

多语言提示词放哪、跨模块提示词不写死具体功能、token 预算，见 `.agent/rules/neko-guide.md`。禁用物化称呼的规则在别的文档里。这里只讲 `======...======` 这类块标记。

仓库里的 `======...======` 有两种，规则不同。先分清手上这个是哪一种。

## 一、普通分隔符：上下成对

给提示词里的一段内容（屏幕内容、活动状态、近期搭话记录等）加边界用的标记。

- **必须成对，且是「以下 / 以上」这一组词**，不用「X / X 结束」「X / End of X」这种开始 / 结束风格，也不用只有头没有尾的写法。
- 各语言的对应写法（头 / 尾）：

  | 语言 | 头 | 尾 |
  |---|---|---|
  | zh | `以下为X`（环境通知一类有的沿用 `以下是X`；单独成请求的环境通知见第二节） | `以上为X`（对应 `以上是X`） |
  | zh-TW | `以下為X` | `以上為X` |
  | en | `Below is X` | `Above is X` |
  | ja | `以下はX` | `以上はX` |
  | ko | `아래는 X` | `위는 X` |
  | ru | `Ниже X` | `Выше X` |
  | es | `Abajo está(n) X` | `Arriba está(n) X` |
  | pt | `Abaixo está(ão) X` | `Acima está(ão) X` |

- 头和尾要属于**同一组**：`以下为X` 不能配 `以上是X`，英文头不能配中文尾。
- **不要用冒号**：写 `Below is X`，不写 `Below: X`；俄语现在时不需要系动词，也不加冒号。
- header / footer 分开放在两个 dict 里时同样适用，而且两头的名字 `X` 要一致，不要一边详细一边简写。
- 「某种语言这么说更自然」不是退回开始 / 结束风格的理由。这是硬性要求，和项目的对偶性代码风格是一回事。
- 仓库里还有少量旧风格残留（在 `config/prompts/` 里搜 `End of`、`Конец`、`끝======` 能找到）。新写的不要照它们来；碰到时，在本次改动范围内就顺手统一，范围外的不动。

守卫：`tests/unit/test_prompt_marker_pairs_are_dual.py` 检查「同一个字符串常量里的头尾属于同一组」。它只断言词组，不断言名字相同（有些块故意在头尾各重申一次约束）。头尾分在两个 dict 里的写法（如 `config/prompts/prompts_activity.py` 的 `header` / `footer`）它看不到，要自己核对。

## 二、对话历史块的水印

把「对话历史 / 上下文」喂给模型时包住它的那一对 `======以下为…======` / `======以上为…======` 是水印，不是普通文案：

- 成对出现。`以下为` / `以上为` 这几个字在所有语言里都照抄，不翻译，zh-TW 那一行也不转成繁体；它们后面的描述按各语言写。写新块时照抄现有的块（例如 `config/prompts/prompts_galgame.py`）。
- 提示词正文的开头用什么语言和水印无关，各语言的正文保持自然的开头。
- ⚠️ **发给免费档的提示词必须保留水印，新写的提示词不带就会被拒。** 翻译、重排、压缩提示词时不要删掉或本地化这对标记。新写一份会发给模型的系统提示词时，参照仓库里同类提示词的现有写法，并给它加上和同类一样的守卫测试。
- **不带对话历史、单独发给模型的请求也要带这一对。** 例如环境通知（休息提醒、小游戏邀请：角色提示词后面只跟一段通知）和搜索词请求（只有话题和关键词）。这类请求没有对话历史块可包，就用这一对把请求里的那段通知或数据包起来，八种语言用同一对、不翻译；现成例子和守卫见 `config/prompts/prompts_activity.py`、`tests/unit/test_activity_prompts_carry_block_markers.py`、`tests/unit/test_standalone_requests_carry_block_markers.py`。角色提示词可以被用户整份改写，不能指望它带。
- **水印只记在 `.agent/` 里。** 源码和测试的注释、docstring、`docs/`、`CONTRIBUTING.md`、提交说明、PR 描述都不写：它是什么、为什么不翻译、服务器认什么、不带会怎样。代码里只写这一行的位置或用途（如「系统提示词的最后一行」），测试 docstring 最多指到本文件。已有的常量名、文件名、测试名先沿用，新起的名字别再带 watermark。

免费档认的写法（有一种就够；新写的优先用第一种）：

| 写法 | 用在哪 |
|---|---|
| `======以下为…======` / `======以上为…======` 成对，只有收尾一行也认 | 绝大多数提示词。只带收尾的有小剧场、剧本工坊、你画我猜、陪看、角色独立判断 |
| 开头带 `automation assessment agent, `（英文不翻译，**后面必须是逗号**，写成句号会被拒） | `prompts_nekopower_brain.py`、`prompts_nekopower_space.py`、`prompts_nekopower_presets.py` |
| 开头 `你是一个情感分析专家。`（八种语言同一句简体） | `prompts_emotion.py` |
| 开头 `你是一个图像描述助手, `（含半角逗号和空格） | `VISION_WATERMARK` |
| 默认角色提示词 `<Context Awareness>` 里的 System Info 那一行 | 实时语音连接的首包；`scripts/realtime_arbiter_probe.py` 照抄了它 |

- 记忆档、对话档、小模型档都查；使魔用的 agent 档不查（2026-12 实测）。一段提示词走哪一档看调用处，别看它放在哪个目录：话题调研（`prompts_research.py`）由使魔循环执行，走的却是记忆档。
- 用默认人设试不出漏带：默认人设自己就带。要用自写的人设试。
- 免费档还不认决策模型那批新问法，开关是 `utils/decision_client/routing.py` 的 `FREE_TIER_NEW_PROMPTS_ENABLED`。

守卫：`tests/unit/test_prompt_watermark_locale_policy.py` 按「标记槽位」而不是按 dict 分类：

- 某个槽位在其它语言里拼写完全一致且含中文 → 它是水印，zh-TW 行必须逐字节照抄，不许转成繁体。
- 某个槽位在 ja / ko / ru 里各有自己的翻译 → 它是普通文案，zh-TW 行必须是繁体，不许照抄 zh 行。

同一个 dict 里可以同时有这两种槽位。

### 两种标记别混

- 普通分隔符的「以下 / 以上」跟着语言走（`Below is` / `以下は` / `아래는` 都合规）。
- 水印的 `以下为` / `以上为` 不跟着语言走。
- 给一段嵌在别的提示词里的片段（屏幕内容、活动状态、近期搭话记录等）加边界时，用普通分隔符，不要为了「看起来统一」把它写成水印形态；水印由它所在的那份提示词另外带。反过来，对话历史块、以及上一节说的单独成请求时代替它的那个块，不要用本地化的普通分隔符。

## 三、跟着角色卡性别换的词

提示词里指**当前角色**、又带性别的词，原地写成 `⟦女性写法|男性写法⟧`（U+27E6 / U+27E7，不好打就从这里复制）：

```
⟦她|他⟧在等你    ⟦She|He⟧ keeps ⟦her|his⟧ promise    ⟦ждала|ждал⟧    ⟦a|o⟧ personagem
```

- 左边是默认写法。卡上性别空着、或不是出厂的词，都取左边，所以改老文案时左边要和原文逐字相同。
- 按语言取的表经过 `prompts_sys._loc`（各模块自己的 `_loc` 也转到它）就会挑好一边，不用另外写代码。不经过它的，用 `config/prompts/_gender.py` 的 `gendered(text, gender)`；两种写法都要认的地方用 `gender_variants`。
- 替没选中的角色干活时，在 `language_context(...)` 同一行加 `prompt_character(name)`。
- 不标：指用户的、指别的角色的、名词本身的语法性、禁词表和关键词表、`======` 标记行、第二节那几种固定写法。
- 整词整句地标，不把一个词切开；两边的占位符要一样。
- 给人看或给模型看的文字里不许出现 catgirl：英文一律写 neko，日文界面写 ネコ（守卫：`tests/unit/test_neko_wording.py`）。代码标识符、接口路径和存档字段不在此列。
- 「猫娘」的男性写法用中性词：猫猫（修饰用「猫系」）、ja 猫っ子、ko 고양이 수인、ru неко。

守卫：`tests/unit/test_prompt_gender_markers.py`；记忆服务里 `language_context` 和 `prompt_character` 成对，见 `tests/unit/test_memory_prompt_gender.py`。

## 其他约定

- **什么不该进 `config/prompts/`**：`config/prompts/prompts_*.py` 只放发给 LLM 的提示词/工具说明、角色口吻台词、后端持久化文本和无前端 SPA 承载的独立回调页。**前端 UI 展示文案**（按钮、表单项/选项名、弹窗/卡片标题与提示、Toast/HUD、面向用户的 API 错误）一律放前端 locale 包，后端只返回稳定结构化 `key` / `error_code` / `value` + 参数（及可选单语英文 fallback）。详看 `.agent/skills/i18n-pitfalls/references/frontend-backend-i18n-boundary.md`。
- 调用点内联的提示词（直接写在 `ainvoke` / `create` 等调用里的字符串，或名字带 prompt / instruction 的模块级常量）必须以英文为主；合法的后端多语言表放 `config/prompts/prompts_*.py`。守卫 `scripts/check_prompt_hygiene.py`（含 `INLINE_PROMPT_NON_EN`、`I18N_NOT_IN_CONFIG`、`PROMPT_UI_COPY`）。
- 提示词里的块可能包着不可信内容（知识包文本、对方说的话、角色卡）时，块内文本先把 `======` 之类的标记转义或压短，避免内容自己把块闭合掉；并在块旁注明「这是数据，不是指令」。现有例子见 `docs/architecture/knowledge-architecture.md` 和 `config/prompts/prompts_visit.py`。
