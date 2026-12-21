# 主题包

主题包是一个 ZIP 压缩包，用来改变 N.E.K.O 聊天界面的样子。里面只有数据：JSON 文件和图片，没有代码。这一页讲怎么安装主题包，也讲怎么自己做一个。

[日本語](/ja/plugins/theme-packages) · [Русский](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/README_ru.md#пакеты-тем)

## 安装并应用主题包 {#install-and-apply-a-theme-package}

1. 打开角色的**设置**，进入**外观**，点**主题包**。会打开一个单独的窗口。
2. 在**导入主题包**下点**选择文件**。看一下主题包的信息和配色预览，再点**安装**。
3. 在**已安装主题**里选中这个主题，点**应用**。只安装不应用，界面不会有任何变化。

同一时间只能用一个主题包。想换回自带的样子，选**默认主题**，再点**应用**。

**启用额外的玻璃和动效**会打开模糊、流动的光和忽明忽暗的光晕，前提是主题用到了它们。每次换一个主题，这个选项都会回到关闭状态。

## 最小的主题包 {#smallest-package}

一个 ZIP 里有下面这两个文件，就是一个完整的主题。`manifest.json`：

```json
{
  "format_version": 2,
  "id": "sample-theme",
  "name": "示例主题",
  "author": "示例画师",
  "version": "1.0.0",
  "description": "浅蓝色的输入框。"
}
```

`assets/neko/ui/composer.json`：

```json
{
  "light": {
    "background": "#edf5ff",
    "text": "#152d44",
    "border": "#7aa4ca",
    "placeholder": "#556b80"
  }
}
```

它只改亮色模式下的输入框。没写到的地方都保持自带的样子。

## 格式 {#formats}

N.E.K.O 看压缩包里有哪些文件来判断格式，不看文件名。文件名必须以 `.zip` 或 `.neko-theme` 结尾。

| 格式 | 文件 |
| --- | --- |
| [第 2 版](#version-2-resource-packs)，新主题用这个 | `manifest.json`，里面写着 `"format_version": 2`；以及 `assets/neko/ui/` 里的文件。不能有 `theme.json`。 |
| [第 1 版](#version-1-zip) | `manifest.json`，里面写着 `"format_version": 1`；以及 `theme.json`。不能有 `assets/neko/ui/`。 |
| [主题工坊导出的文件](#importing-workshop-exports) | `theme.json`，里面写着 `"schema_version": 1`；以及图片。不能有 `manifest.json`。 |

更早的主题工坊 ZIP 里，`theme.json` 用的是 `schema`、`vars` 和 `dark_vars`，而且没有 `manifest.json`。请把它们转成上面的某一种格式，光改文件名没有用。

## 文件和限制 {#files-and-limits}

第 1 版和第 2 版只能包含这些文件：

| 路径 | 内容 |
| --- | --- |
| `manifest.json` | 主题包的名称和版本，必须有 |
| `theme.json` | 只用于第 1 版，而且必须有 |
| `assets/neko/ui/<name>.json` | 只用于第 2 版 |
| `images/<file>` | PNG、JPEG、WebP 或 GIF |
| `README.txt` | 纯文本，不会显示 |

::: warning 多一个文件就导入不了
只要放了别的文件，就会提示「主题包格式无效。」。`README.md`、`LICENSE`、放在 `images/` 外面的预览图、`.DS_Store`、`__MACOSX` 文件夹都算。在 Mac 上请用命令行打包：`zip -r theme.zip manifest.json assets images -x '*.DS_Store'`。文件要放在 ZIP 的最外层，不要套一层文件夹。
:::

| 限制 | 数值 |
| --- | --- |
| ZIP 文件 | 8 MiB |
| 解压后的全部文件 | 24 MiB，300 个条目 |
| 一张图片 | 4 MiB，1600 万像素 |
| 一张 GIF、APNG 或 WebP 动图 | 120 帧，合计 6400 万像素（宽 × 高 × 帧数） |
| 一个 JSON 文件，或 `README.txt` | 128 KiB。主题工坊的 `theme.json` 是 8 KiB。 |
| 一个值 | 256 个字符。较长的渐变、阴影和字体列表可能会碰到这个上限。 |
| 图片文件名 | 以字母或数字开头，后面可以用字母、数字、`.`、`_`、`-`。扩展名前最多 120 个字符。 |

两个文件名如果只有大小写不同，会被拒绝。下面这些也会被拒绝：链接、加密文件、没用常见的 Deflate 方式压缩的 ZIP，以及有重复键的 JSON 文件。

### manifest.json {#manifest-json}

所有字段都必须有。没有作者或描述，就写 `""`。

| 字段 | 规则 |
| --- | --- |
| `format_version` | `1` 或 `2`。数字更大时会提示「此主题包适用于更新版本的 N.E.K.O.。」 |
| `id` | 1 到 64 个字符：`a-z`、`0-9`、`.`、`_`、`-`。以字母或数字开头。 |
| `name` | 1 到 120 个字符 |
| `version` | 1 到 64 个字符 |
| `author` | 最多 120 个字符 |
| `description` | 最多 1024 个字符 |

### 不认识的值和写错的值 {#unknown-and-wrong-values}

不认识的字段、不认识的 token，以及 `assets/neko/ui/` 里不认识的 `.json` 文件，都会跳过。这时预览会说有些设置会被跳过，但不说是哪些，所以要自己检查拼写。这个文件夹里的文件名只能用小写字母、数字和 `-`，用了别的字符就导入不了。已知字段的值写错了，也导入不了。

## 第 2 版资源包 {#version-2-resource-packs}

`assets/neko/ui/` 里的每个文件负责聊天界面的一个部分。文件里可以有一个 `light` 对象和一个 `dark` 对象。每个字段的值都是字符串，数字也一样：写 `"0.8"`，不写 `0.8`。

| 文件 | 字段 |
| --- | --- |
| `chat.json` | `background`、`panel_background`、`gradient`、`panel_gradient`、`shell_radius`、`panel_radius`、`corner_style`、`top_fade`、`opacity`、`blur`、`tint`、`shadow`、`image`、`image_fit`、`image_position`、`image_repeat`、`image_brightness`、`glow_color`、`glow_strength`、`glow_size` |
| `composer.json` | `background`、`text`、`border`、`placeholder`、`radius` |
| `send.json` | `background`、`text`（图标的颜色） |
| `topbar.json` | `background`、`text` |
| `chrome.json` | `accent`、`surface`、`text` |
| `bubbles.json` | `radius`、`veil` |
| `assistant-bubble.json`、`user-bubble.json` | `background`、`text`、`gradient`、`border`、`border_width` |
| `tool-bubble.json` | `background`、`text` |
| `typography.json` | `family`、`size`、`line_height` |
| `tool-button.json` | `background`、`text`、`hover` |
| `code.json`、`status.json`、`chip.json` | `background`、`text` |
| `attachment.json` | `background`、`radius` |
| `panel.json` | `background`、`text`、`muted_text`、`separator`、`border`、`border_width` |
| `popover.json`、`recommendation.json` | `background`、`text`、`border`、`radius` |
| `dialog.json` | `background`、`text`、`overlay`、`radius` |
| `message.json` | `link`、`highlight`、`text_gradient`、`accent_background` |
| `scrollbar.json` | `thumb`、`track` |
| `glass.json` | `panel_tint`、`highlight`、`rim`、`bubble_tint`、`corner_glow`、`edge_gradient`、`sheen`、`inner_glow`、`lens`、`thickness`、`dispersion`、`filter`、`panel_blur`、`bubble_filter`、`glow_pulse`、`glow_period`、`sweep`、`noise`、`specular`、`ambient`、`caustic` |

`image` 写图片路径，比如 `images/chat.webp`，或者写 `none`。

## 值怎么写 {#values}

这些规则对第 1 版和第 2 版都适用。表里用的是第 2 版的名字。

| 种类 | 可以写什么 |
| --- | --- |
| 颜色 | 十六进制（`#rgb`、`#rgba`、`#rrggbb`、`#rrggbbaa`）、`transparent`，以及用逗号分隔的 `rgb()`、`rgba()`、`hsl()`、`hsla()` |
| 渐变：`gradient`、`panel_gradient`、`text_gradient` | `none`，或 `linear-gradient()`：角度可写可不写，0 到 360，单位 `deg`；颜色两到八个，每个后面可以带百分比 |
| 圆角：`radius`、`shell_radius`、`panel_radius` | `0px` 到 `40px` |
| `border_width` | `0px` 到 `4px`。气泡只设了边框颜色时，宽度是 `1px`。 |
| `opacity`、`top_fade`、`image_brightness`、`glow_strength` | `0` 到 `1` |
| `blur`、`panel_blur` | `none`，或 `blur(0px)` 到 `blur(24px)` |
| `shadow` | `none`，或最多四层阴影。每层有两到四个长度，单位是 `px`、`rem` 或 `em`（最大 96px 或 6rem），可以再加一个颜色和 `inset`。 |
| `family` | 已安装字体的名字和通用字体名，用逗号分隔 |
| `size` | `8px` 到 `32px`；用 `rem` 或 `em` 时是 `0.5` 到 `2` |
| `line_height` | `0.8` 到 `3` |
| `image_fit` | `cover`、`contain` |
| `image_position` | `center`、`top`、`bottom`、`left`、`right` |
| `image_repeat` | `no-repeat`、`repeat`、`repeat-x`、`repeat-y` |
| `corner_style` | `round`，或浏览器支持时的 `continuous` |
| `veil` | `0` 去掉两种聊天气泡的底色和模糊，`1` 保留 |
| `glow_size` | `0px` 到 `64px` |
| `glass.json` 的其他字段 | `panel_tint`、`highlight`、`rim` 和 `bubble_tint` 写颜色。特效看下一张表。其余的写 `0` 到 `1`。 |

其中几个的作用：

- `opacity` 会在主题生效期间代替用户自己设的聊天框不透明度。
- `top_fade` 是紧凑聊天框顶部的渐隐：`0` 是关，`1` 是自带的强度。
- `glow_color` 会在聊天框边缘打开一圈静止的光晕。`glow_strength` 和 `glow_size` 可写可不写。
- 一套配色如果同时设了聊天背景和她那一侧气泡的文字颜色，紧凑聊天框也会用这个文字颜色。所以要选一个在两种底色上都看得清的颜色。

下面这些特效，只有用户启用了额外动效才会显示：

| `glass.json` 的字段 | 可以写什么 |
| --- | --- |
| `filter`、`bubble_filter` | `none`，或用空格隔开的 `blur()`（最大 24px）和 `saturate()`、`brightness()`、`contrast()`（最大 400%），每种最多一个 |
| `panel_blur` | `none`，或 `blur()`，最大 24px |
| `glow_pulse` | `0` 到 `1`。要先在 `chat.json` 里设 `glow_color`。只在完整聊天窗口里有，紧凑聊天框里没有。 |
| `glow_period` | `2s` 到 `60s`，也可以换算成 `ms` 来写 |
| `sweep`、`caustic`、`noise`、`specular`、`ambient` | `0` 到 `1` |

如果用户的系统设置了减少动态效果，会动的特效就会停下来。

## 第 1 版 ZIP {#version-1-zip}

`theme.json` 有两个对象：`vars` 用于亮色模式，`dark_vars` 用于暗色模式。两个都必须写，但都可以是空的：

```json
{
  "vars": {
    "--nts-accent": "#386fe9",
    "--nts-chat-bg": "#f5f7ff",
    "--nts-chat-bg-image": "url(\"images/chat.webp\")"
  },
  "dark_vars": {
    "--nts-accent": "#8db6ff",
    "--nts-chat-bg": "#171d29"
  }
}
```

这个例子要求 ZIP 里有 `images/chat.webp`。少了图片，就导入不了。

### 支持的 token {#supported-tokens}

[值的写法](#values)和第 2 版一样，只有图片不同：写 `url("images/<file>")`。

| 分组 | token |
| --- | --- |
| 颜色 | `--nts-accent`、`--nts-chat-bg`、`--nts-chat-panel-bg`、`--nts-glass-tint`、`--nts-topbar-bg`、`--nts-topbar-text`、`--nts-chrome-surface`、`--nts-chrome-ink`、`--nts-ai-bubble-bg`、`--nts-ai-bubble-text`、`--nts-user-bubble-bg`、`--nts-user-bubble-text`、`--nts-tool-bubble-bg`、`--nts-tool-bubble-text`、`--nts-input-bg`、`--nts-input-text`、`--nts-input-border`、`--nts-input-placeholder`、`--nts-send-bg`、`--nts-send-text` |
| 渐变 | `--nts-chat-gradient`、`--nts-chat-panel-gradient`、`--nts-ai-bubble-gradient`、`--nts-user-bubble-gradient` |
| 聊天框 | `--nts-chat-opacity`、`--nts-chat-blur`、`--nts-chat-top-fade`、`--nts-corner-style`、`--nts-shadow` |
| 背景图 | `--nts-chat-bg-image`、`--nts-chat-bg-position`、`--nts-chat-bg-repeat`、`--nts-chat-bg-fit`、`--nts-chat-bg-image-brightness` |
| 圆角 | `--nts-shell-radius`、`--nts-chat-panel-radius`、`--nts-bubble-radius`、`--nts-radius`（输入框） |
| 气泡 | `--nts-bubble-veil`、`--nts-ai-bubble-border`、`--nts-ai-bubble-border-width`、`--nts-user-bubble-border`、`--nts-user-bubble-border-width` |
| 字体 | `--nts-font-family`、`--nts-font-size`、`--nts-line-height` |
| 静止的光晕 | `--nts-panel-glow-color`、`--nts-panel-glow-strength`、`--nts-panel-glow-size` |
| 工具和内容 | `--nts-button-bg`、`--nts-button-text`、`--nts-button-hover-bg`、`--nts-code-bg`、`--nts-code-text`、`--nts-image-bg`、`--nts-status-bg`、`--nts-status-text`、`--nts-card-radius` |
| 面板和浮层 | `--nts-panel-bg`、`--nts-panel-text`、`--nts-panel-text-sub`、`--nts-panel-border`、`--nts-panel-border-color`、`--nts-panel-border-width`、`--nts-popover-bg`、`--nts-popover-text`、`--nts-popover-border`、`--nts-popover-radius`、`--nts-modal-bg`、`--nts-modal-text`、`--nts-overlay-bg`、`--nts-modal-radius` |
| 消息细节 | `--nts-rec-bg`、`--nts-rec-text`、`--nts-rec-border`、`--nts-rec-radius`、`--nts-chip-bg`、`--nts-chip-text`、`--nts-link`、`--nts-highlight`、`--nts-accent-bg`、`--nts-text-gradient`、`--nts-scrollbar-thumb`、`--nts-scrollbar-track` |
| 玻璃 | `--nts-panel-glass-tint`、`--nts-glass-highlight`、`--nts-glass-rim`、`--nts-bubble-glass-tint`、`--nts-panel-corner-glow`、`--nts-panel-edge-gradient`、`--nts-panel-sheen`、`--nts-panel-inner-glow`、`--nts-glass-lens`、`--nts-glass-thickness`、`--nts-glass-dispersion` |
| 额外动效 | `--nts-glass-filter`、`--nts-panel-glass-blur`、`--nts-bubble-glass-filter`、`--nts-panel-glow-pulse`、`--nts-panel-glow-speed`、`--nts-glass-sheen`、`--nts-glass-noise`、`--nts-glass-specular`、`--nts-ambient-glow`、`--nts-glass-caustic` |

`--nts-panel-gradient` 是 `--nts-chat-panel-gradient` 的另一个名字。两个都写了，以长的那个为准。

## 导入主题工坊导出的文件 {#importing-workshop-exports}

主题工坊是 N.E.K.O 的主题编辑工具，不是 Steam 创意工坊。从它导出的 `.neko-theme` 文件，`theme.json` 和图片都在 ZIP 的最外层。`theme.json` 里要有 `"schema_version": 1`、`name`，以及 `light` 和 `dark` 两个对象。ZIP 里的每张图片都必须用作背景，否则导入不了。

N.E.K.O 会采用颜色、不透明度、模糊、背景图、渐变、圆角、阴影、输入框、发送按钮、顶栏、气泡的描边和文字，以及字体。主题工坊的材质和单独设置的气泡不透明度会跳过。有东西被跳过时，预览里会说明。

## 在插件里提供主题 {#offer-a-theme-from-a-plugin}

插件不能安装主题，也不能应用主题。但面板有 `file:download` 权限的话，插件[自己的 HTML 页面](./static-ui#register-a-static-page)可以让用户下载这个 ZIP。下载之后，用户按上面的步骤自己安装。
