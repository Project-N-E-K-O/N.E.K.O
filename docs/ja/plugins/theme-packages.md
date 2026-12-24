# テーマパック

テーマパックは、N.E.K.O のチャット画面の見た目を変える ZIP ファイルです。中身は JSON ファイルと画像のデータだけで、コードは入りません。このページでは、テーマパックのインストール方法と作り方を説明します。

[Русский](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/README_ru.md#пакеты-тем)

## テーマパックをインストールして適用する {#install-and-apply-a-theme-package}

1. キャラクターの**設定**で**外観**を開き、**テーマパック**を押します。別のウィンドウが開きます。
2. **テーマパックをインポート**の**ファイルを選択**を押します。情報と配色のプレビューを確かめて、**インストール**を押します。
3. **インストール済みのテーマ**でテーマを選び、**適用**を押します。インストールしただけでは何も変わりません。

同時に使えるテーマパックは一つだけです。元の見た目に戻すには、**既定のテーマ**を選んで**適用**を押します。

**追加のガラス効果とアニメーションを有効にする**をオンにすると、テーマがそうした効果を使っている場合に、ぼかし、動く光、脈打つように明滅する光が付きます。テーマを新しく選ぶたびに、オフに戻ります。

## 最小のテーマパック {#smallest-package}

次の二つのファイルを ZIP に入れるだけで、テーマとして使えます。まず `manifest.json` です。

```json
{
  "format_version": 2,
  "id": "sample-theme",
  "name": "サンプルテーマ",
  "author": "サンプル作者",
  "version": "1.0.0",
  "description": "入力欄を淡い青にします。"
}
```

次に `assets/neko/ui/composer.json` です。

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

変わるのは、ライトモードの入力欄だけです。書かなかった部分は、元の見た目のままです。

## 形式 {#formats}

N.E.K.O は、ファイル名ではなく中に入っているファイルを見て形式を判断します。ファイル名は `.zip` か `.neko-theme` で終わる必要があります。

| 形式 | ファイル |
| --- | --- |
| [バージョン 2](#version-2-resource-packs)。新しいテーマにはこれを使ってください | `"format_version": 2` を書いた `manifest.json` と、`assets/neko/ui/` の中のファイル。`theme.json` は入れません |
| [バージョン 1](#version-1-zip) | `"format_version": 1` を書いた `manifest.json` と `theme.json`。`assets/neko/ui/` は入れません |
| [ワークショップのエクスポート](#importing-workshop-exports) | `"schema_version": 1` を書いた `theme.json` と画像。`manifest.json` は入れません |

ワークショップの古い ZIP には、`schema`、`vars`、`dark_vars` を書いた `theme.json` があり、`manifest.json` がありません。上のどれかの形式に変換してください。ファイル名を変えても使えるようにはなりません。

## ファイルと制限 {#files-and-limits}

バージョン 1 と 2 に入れられるファイルは、次のものだけです。

| パス | 内容 |
| --- | --- |
| `manifest.json` | パックの名前とバージョン。必須 |
| `theme.json` | バージョン 1 だけで使います。バージョン 1 では必須です |
| `assets/neko/ui/<name>.json` | バージョン 2 だけで使います |
| `images/<file>` | PNG、JPEG、WebP、GIF |
| `README.txt` | ただのテキスト。画面には出ません |

::: warning 余計なファイルが一つでもあるとインポートに失敗します
表にないファイルがあると「テーマパックの形式が無効です。」と表示されます。たとえば `README.md`、`LICENSE`、`images/` の外にあるプレビュー画像、`.DS_Store`、`__MACOSX` フォルダーです。Mac では、コマンドラインから `zip -r theme.zip manifest.json assets images -x '*.DS_Store'` で圧縮してください。ファイルはフォルダーに入れず、ZIP のいちばん上の階層に置きます。
:::

| 制限 | 値 |
| --- | --- |
| ZIP ファイル | 8 MiB |
| 展開後の合計 | 24 MiB、300 項目 |
| 画像一枚 | 4 MiB、1600 万ピクセル |
| アニメーション付きの GIF、APNG、WebP 一枚 | 120 フレーム、合計 6400 万ピクセル（幅 × 高さ × フレーム数） |
| JSON ファイル一つ、または `README.txt` | 128 KiB。ワークショップの `theme.json` は 8 KiB |
| 値一つ | 256 文字。長いグラデーション、影、フォントの並びは、この長さに届くことがあります |
| 画像のファイル名 | 英字か数字で始め、残りは英字、数字、`.`、`_`、`-`。拡張子の前は最大 120 文字 |

大文字と小文字だけが違うファイル名が二つあると拒否されます。リンク、暗号化されたファイル、一般的な Deflate 以外の方式で圧縮した ZIP、同じキーが二度出てくる JSON ファイルも拒否されます。

### manifest.json {#manifest-json}

フィールドはすべて必須です。作者や説明がなければ `""` と書きます。

| フィールド | ルール |
| --- | --- |
| `format_version` | `1` か `2`。それより大きい数字だと「このパックは新しいバージョンの N.E.K.O. 向けです。」と表示されます |
| `id` | 1〜64 文字。使えるのは `a-z`、`0-9`、`.`、`_`、`-` です。英字か数字で始めます |
| `name` | 1〜120 文字 |
| `version` | 1〜64 文字 |
| `author` | 最大 120 文字 |
| `description` | 最大 1024 文字 |

### 知らない値と間違った値 {#unknown-and-wrong-values}

N.E.K.O が知らないフィールド、トークン、`assets/neko/ui/` の中の `.json` ファイルは飛ばされます。そのときプレビューには、一部の設定がスキップされると表示されますが、どれなのかは出ません。つづりをよく確かめてください。このフォルダーのファイル名に使えるのは、小文字の英字、数字、`-` だけです。ほかの文字が入った名前だと、インポートに失敗します。正しいフィールドでも、値が間違っていれば失敗します。

## バージョン 2 のリソースパック {#version-2-resource-packs}

`assets/neko/ui/` のファイルは、それぞれチャットの一部分の見た目を決めます。どのファイルにも `light` と `dark` のオブジェクトを書けます。値は、数字も含めてすべて文字列で書きます。`0.8` ではなく `"0.8"` です。

| ファイル | フィールド |
| --- | --- |
| `chat.json` | `background`、`panel_background`、`gradient`、`panel_gradient`、`shell_radius`、`panel_radius`、`corner_style`、`top_fade`、`opacity`、`blur`、`tint`、`shadow`、`image`、`image_fit`、`image_position`、`image_repeat`、`image_brightness`、`glow_color`、`glow_strength`、`glow_size` |
| `composer.json` | `background`、`text`、`border`、`placeholder`、`radius` |
| `send.json` | `background`、`text`（アイコンの色） |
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

`image` には `images/chat.webp` のようなパスか `none` を書きます。

## 値 {#values}

ここのルールは、バージョン 1 と 2 の両方に当てはまります。名前はバージョン 2 のものです。

| 種類 | 書ける値 |
| --- | --- |
| 色 | 16 進数（`#rgb`、`#rgba`、`#rrggbb`、`#rrggbbaa`）、`transparent`、コンマ区切りの `rgb()`、`rgba()`、`hsl()`、`hsla()` |
| グラデーション：`gradient`、`panel_gradient`、`text_gradient` | `none` か `linear-gradient()`。角度は `deg` で 0 から 360 まで、省略可。色は二つから八つまでで、それぞれに位置を % で付けられます |
| 角丸：`radius`、`shell_radius`、`panel_radius` | `0px` から `40px` |
| `border_width` | `0px` から `4px`。枠線の色だけを指定した吹き出しでは `1px` になります |
| `opacity`、`top_fade`、`image_brightness`、`glow_strength` | `0` から `1` |
| `blur`、`panel_blur` | `none`、または `blur(0px)` から `blur(24px)` |
| `shadow` | `none`、または四つまでの影。それぞれに `px`、`rem`、`em` の長さを二つから四つ（最大 96px か 6rem）。色と `inset` は省略可 |
| `family` | インストール済みのフォント名と総称名を、コンマで区切って書きます |
| `size` | `8px` から `32px`。`rem` か `em` なら `0.5` から `2` |
| `line_height` | `0.8` から `3` |
| `image_fit` | `cover`、`contain` |
| `image_position` | `center`、`top`、`bottom`、`left`、`right` |
| `image_repeat` | `no-repeat`、`repeat`、`repeat-x`、`repeat-y` |
| `corner_style` | `round`、または `continuous`（ブラウザーが対応している場合） |
| `veil` | `0` は両方の吹き出しの塗りとぼかしをなくし、`1` は残します |
| `glow_size` | `0px` から `64px` |
| `glass.json` のその他のフィールド | `panel_tint`、`highlight`、`rim`、`bubble_tint` は色。効果のフィールドは次の表にあります。残りは `0` から `1` です |

いくつかのフィールドの働きは次のとおりです。

- `opacity` は、テーマを使っている間、ユーザーが自分で決めたチャットの不透明度に代わって使われます。
- `top_fade` は、コンパクトチャットの上端のフェードです。`0` でなし、`1` で元と同じ強さになります。
- `glow_color` を書くと、チャットの縁に動かない光が付きます。`glow_strength` と `glow_size` は省略できます。
- 配色でチャットの背景とアシスタントの吹き出しの文字色を両方指定すると、コンパクトチャットの文字もその色になります。どちらの上でも読める色を選んでください。

次の効果は、ユーザーが追加の効果をオンにしたときだけ表示されます。

| `glass.json` のフィールド | 書ける値 |
| --- | --- |
| `filter`、`bubble_filter` | `none`、または 24px までの `blur()` と、400% までの `saturate()`、`brightness()`、`contrast()`。それぞれ一つまで書けます。空白で区切ります |
| `panel_blur` | `none`、または 24px までの `blur()` |
| `glow_pulse` | `0` から `1`。`chat.json` の `glow_color` が必要です。フルのチャットだけで表示され、コンパクトチャットには出ません |
| `glow_period` | `2s` から `60s`。同じ範囲を `ms` でも書けます |
| `sweep`、`caustic`、`noise`、`specular`、`ambient` | `0` から `1` |

ユーザーのシステムで動きを減らす設定になっていると、動く効果は止まります。

## バージョン 1 の ZIP {#version-1-zip}

`theme.json` には、ライトモード用の `vars` とダークモード用の `dark_vars` という二つのオブジェクトがあります。どちらも必要ですが、空でもかまいません。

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

この例では、ZIP の中に `images/chat.webp` が必要です。画像が足りないとインポートに失敗します。

### 使えるトークン {#supported-tokens}

[値](#values)のルールはバージョン 2 と同じです。違うのは画像だけで、`url("images/<file>")` と書きます。

| 分類 | トークン |
| --- | --- |
| 色 | `--nts-accent`、`--nts-chat-bg`、`--nts-chat-panel-bg`、`--nts-glass-tint`、`--nts-topbar-bg`、`--nts-topbar-text`、`--nts-chrome-surface`、`--nts-chrome-ink`、`--nts-ai-bubble-bg`、`--nts-ai-bubble-text`、`--nts-user-bubble-bg`、`--nts-user-bubble-text`、`--nts-tool-bubble-bg`、`--nts-tool-bubble-text`、`--nts-input-bg`、`--nts-input-text`、`--nts-input-border`、`--nts-input-placeholder`、`--nts-send-bg`、`--nts-send-text` |
| グラデーション | `--nts-chat-gradient`、`--nts-chat-panel-gradient`、`--nts-ai-bubble-gradient`、`--nts-user-bubble-gradient` |
| チャット | `--nts-chat-opacity`、`--nts-chat-blur`、`--nts-chat-top-fade`、`--nts-corner-style`、`--nts-shadow` |
| 背景画像 | `--nts-chat-bg-image`、`--nts-chat-bg-position`、`--nts-chat-bg-repeat`、`--nts-chat-bg-fit`、`--nts-chat-bg-image-brightness` |
| 角丸 | `--nts-shell-radius`、`--nts-chat-panel-radius`、`--nts-bubble-radius`、`--nts-radius`（入力欄） |
| 吹き出し | `--nts-bubble-veil`、`--nts-ai-bubble-border`、`--nts-ai-bubble-border-width`、`--nts-user-bubble-border`、`--nts-user-bubble-border-width` |
| フォント | `--nts-font-family`、`--nts-font-size`、`--nts-line-height` |
| 動かない光 | `--nts-panel-glow-color`、`--nts-panel-glow-strength`、`--nts-panel-glow-size` |
| ツールと内容 | `--nts-button-bg`、`--nts-button-text`、`--nts-button-hover-bg`、`--nts-code-bg`、`--nts-code-text`、`--nts-image-bg`、`--nts-status-bg`、`--nts-status-text`、`--nts-card-radius` |
| パネルと重ねて出る画面 | `--nts-panel-bg`、`--nts-panel-text`、`--nts-panel-text-sub`、`--nts-panel-border`、`--nts-panel-border-color`、`--nts-panel-border-width`、`--nts-popover-bg`、`--nts-popover-text`、`--nts-popover-border`、`--nts-popover-radius`、`--nts-modal-bg`、`--nts-modal-text`、`--nts-overlay-bg`、`--nts-modal-radius` |
| メッセージの細部 | `--nts-rec-bg`、`--nts-rec-text`、`--nts-rec-border`、`--nts-rec-radius`、`--nts-chip-bg`、`--nts-chip-text`、`--nts-link`、`--nts-highlight`、`--nts-accent-bg`、`--nts-text-gradient`、`--nts-scrollbar-thumb`、`--nts-scrollbar-track` |
| ガラス | `--nts-panel-glass-tint`、`--nts-glass-highlight`、`--nts-glass-rim`、`--nts-bubble-glass-tint`、`--nts-panel-corner-glow`、`--nts-panel-edge-gradient`、`--nts-panel-sheen`、`--nts-panel-inner-glow`、`--nts-glass-lens`、`--nts-glass-thickness`、`--nts-glass-dispersion` |
| 追加の効果 | `--nts-glass-filter`、`--nts-panel-glass-blur`、`--nts-bubble-glass-filter`、`--nts-panel-glow-pulse`、`--nts-panel-glow-speed`、`--nts-glass-sheen`、`--nts-glass-noise`、`--nts-glass-specular`、`--nts-ambient-glow`、`--nts-glass-caustic` |

`--nts-panel-gradient` は `--nts-chat-panel-gradient` の別名です。両方あるときは、長い名前のほうが使われます。

## ワークショップのエクスポートをインポートする {#importing-workshop-exports}

ここでいうワークショップは N.E.K.O のテーマ編集ツールで、Steam ワークショップではありません。そこから書き出した `.neko-theme` ファイルでは、`theme.json` と画像が ZIP のいちばん上の階層にあります。`theme.json` には、`"schema_version": 1`、`name`、それに `light` と `dark` のオブジェクトが必要です。ZIP の中の画像は、すべて背景として使われていなければなりません。使われていない画像があると、インポートに失敗します。

N.E.K.O が取り込むのは、色、不透明度、ぼかし、背景画像、グラデーション、角丸、影、入力欄、送信ボタン、上部バー、吹き出しの枠線と文字、フォントです。ワークショップのマテリアルと、吹き出しだけの不透明度は飛ばします。飛ばしたものがあれば、プレビューにそう表示されます。

## プラグインからテーマを配る {#offer-a-theme-from-a-plugin}

プラグインからテーマをインストールしたり適用したりすることはできません。ただし、[自前の HTML ページ](./static-ui#register-a-static-page)から ZIP をダウンロードしてもらうことはできます。それには、パネルに `file:download` の権限が必要です。ダウンロードしたファイルは、ユーザーが上の手順でインストールします。
