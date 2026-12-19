# プラグインの公開と更新

完成したプラグインを [N.E.K.O Plugin Market](https://market.project-neko.cn)（マーケット）に載せ、あとから新しいバージョンを出すためのページです。一人の相手に渡すだけなら、ここにある手順は要りません。**プラグイン工房**でプロジェクトの**概要**タブを開いて**パッケージをダウンロード**を押すか、`neko-plugin build` を実行します。できた `.neko-plugin` ファイルを送ってください。

方法は二つあります。どちらでもすることは同じです。

- **公開タブ。** **プラグイン工房**を開き、プロジェクトを選んで**公開**を開きます。インストール版のアプリでも、ソース版の N.E.K.O でも使えます。それぞれの手順、足りないもの、押すボタンが表示されます。
- **コマンドライン。** ソース版の N.E.K.O が必要です（[クイックスタート](./quick-start)）。例では `hello_world` というプラグインを使い、N.E.K.O のルートで実行します。

| 手順 | 公開タブ | コマンドライン |
| --- | --- | --- |
| 0. ツール | **ツールの準備** | `git`、`uv`、必要なら `gh` |
| 1. 公開リポジトリ | **公開リポジトリ** | `create-repo`、`git push` |
| 2. チェック | **検証ワークフロー** | `precheck`、そのあと GitHub の Verify |
| 3. 審査（初回だけ） | **Market への投稿** | マーケットの Web サイト |
| 4. GitHub のバージョン | **GitHub Release** | `publish` |
| 5. マーケットのバージョン | **Market のバージョン** | `publish` が行います |

## 始める前に {#before-you-start}

GitHub アカウント、メールアドレスを確認済みのマーケットのアカウント、名前とメールアドレスを設定した [Git](https://git-scm.com/downloads)、そして [uv](https://docs.astral.sh/uv/) が必要です。インストール版のアプリには、専用の `uv` を用意する機能があります。一度だけ**プラグインツールを準備**を押してください。

[GitHub CLI](https://cli.github.com/)（`gh`）は、なくてもかまいませんが、あると便利です。`gh auth login` でサインインするか、環境変数 `GH_TOKEN` を設定します。どちらもしないと、GitHub から読み取れるのは一時間に 60 回までです。`publish` に時間がかかると、この制限で止まることがあります。

### 公開に必要なファイル {#files-that-publishing-needs}

`neko-plugin init` か**新規プラグイン**を使うと、次のファイルがすべて作られます。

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

古いプラグインや、一部のファイルがなくなったプラグインでは、次を実行します。すでにあるファイルはそのまま残ります。

```bash
uv run neko-plugin setup-repo hello_world --git --github-actions
```

プラグインフォルダーは、それ自体が一つの Git リポジトリである必要があります。N.E.K.O のリポジトリで管理しているだけのプラグインは公開できません。

### ID とバージョン {#id-and-version}

- ID はあとから変えられません。ユーザーのデータも、マーケットの掲載も、この ID にひも付いています。`^[a-z][a-z0-9_]*$` に合う、100 文字以内のものにしてください。
- バージョンは `X.Y.Z` で始まり、[PEP 440](https://peps.python.org/pep-0440/) に沿った、50 文字以内のものにします。
- 同じバージョン番号は一度しか使えません。取り下げたあとでも、安定版とベータ版の間でも、使い回しはできません。

### 制限 {#limits}

| 対象 | 上限 |
| --- | --- |
| ファイル一つ | 2 MiB。一般的な画像、音声、動画、フォント、モデルのファイルは対象外です |
| パッケージ | 32 MiB |
| 展開後のパッケージ | 128 MiB |
| ファイルとフォルダーの合計 | 5000 |
| プログラム、コンパイル済みライブラリ、アーカイブ、wheel | 入れられません |

いまのところ、マーケットはこの制限を適用しておらず、`precheck` も調べません。それでも、いずれまた適用される可能性があるので、範囲内に収めてください。パッケージが制限に収まるか調べるには、環境変数 `NEKO_PLUGIN_MARKET_SECURITY_CHECKS` を `1` にして `precheck` を実行します。

## 1. プラグインを公開リポジトリに置く {#_1-put-the-plugin-in-a-public-repository}

**公開タブ：** **公開リポジトリ**で **GitHub リポジトリを作成**を押します。`gh` がない場合は、手作業の手順がページに出ます。そのあと、ページに表示されたコマンドで、コミットと push をします。

**コマンドライン：**

```bash
uv run neko-plugin create-repo hello_world
```

自分のアカウントに公開リポジトリ `n.e.k.o_plugin_hello_world` を作り、`origin` に設定します。push はしません。コミットと push は自分で行います。

```bash
cd plugin/plugins/hello_world
git add -A
git commit -m "Initial commit"
git push -u origin main
cd ../../..
```

`gh` がない場合は、README のない空の公開リポジトリを GitHub で作ります。push する前に、プラグインフォルダーで `git remote add origin <its URL>` を実行します。このリポジトリ名は慣例にすぎず、マーケットはどんな名前でも受け付けます。

::: warning プラグインフォルダーでコミットする
Git は `plugin/plugins/hello_world/` の中で実行してください。N.E.K.O のリポジトリを自分のプラグインとして push しないでください。
:::

## 2. チェックに通す {#_2-pass-the-checks}

push するたびに、GitHub は **Verify N.E.K.O Plugin** というワークフローを実行します。先に自分のパソコンで同じチェックを済ませておきます。

**公開タブ：** **検証ワークフロー**で**チェックを実行**を押します。

**コマンドライン：**

```bash
uv run neko-plugin precheck hello_world
```

`check` だけでは足りません。lint、テスト、ビルドを行わないからです。[チェックのレベル](./cli-reference#check-levels)を参照してください。

そのあと push し、リポジトリの **Actions** ページを開いて、ワークフローが成功して緑になるまで待ちます。

## 3. プラグインを審査に出す {#_3-submit-the-plugin-for-review}

この手順は、プラグインごとに一度だけ行います。審査担当者がリポジトリを読みます。この時点では、パッケージは送られません。

**公開タブ：** **Market への投稿**でサインインし、ゾーンを一つと、タグを一つから五つまで選びます。**下書きを作成**、**審査に提出**の順に押します。

**コマンドライン：** コマンドはありません。[投稿ページ](https://market.project-neko.cn/#/upload)を開き、サインインして、リポジトリの URL を入力します。

マーケットが審査するのは、提出した時点のコミットだけです。待っている間は、プラグインを変えず、バージョンも上げないでください。最初のバージョンを別のコミットからビルドすると、もう一度審査に回ります。

| 状態 | すること |
| --- | --- |
| 提出済み、審査中 | 待ちます |
| 対応が必要 | コメントを読み、コードを直してコミットし、`precheck` を実行してから push します。そのあと**新しい版を送る**を押し、変えた点を書いて**送信**を押します。Web サイトでは、提出した申請に新しいコミット（`git rev-parse HEAD`）を入力します |
| 承認済み | 最初のバージョンを公開します |
| 却下、取り下げ、置き換え済み、クローズ | コードを直して push し、同じリポジトリで新しく申請します |

新しい版を送ると、審査中のコミットが置き換わります。プラグインの新しいバージョンにはなりません。

承認されると、マーケットにプラグインが表示されます。ただし、まだ誰もインストールできません。それには手順 4 が必要です。

## 4. バージョンを公開する {#_4-publish-the-version}

**公開タブ：** **GitHub Release** で **GitHub と Market に公開**を押します。

**コマンドライン：**

```bash
uv run neko-plugin publish hello_world
```

このコマンドは次のことを順に行い、問題があればそこで止まります。

1. 変更がすべてコミット済みか、`release.yml` が最新か、`origin` が一つの GitHub リポジトリかを調べます。
2. パッケージを同期し、リリースチェックを行います。テストとパッケージのビルドも含みます。
3. コミットが push 済みかを調べ、`lint` を実行し、リポジトリが公開されているかを調べます。
4. `plugin.toml` のバージョンを使って、タグ `v<version>` を push します。
5. GitHub が Release を作り終えるまで待ちます。Release には `hello_world.neko-plugin`、`hello_world.market-release-check.txt`、`market-evidence.json` の三つのファイルが入ります。
6. その Release を安定版として公開するよう、マーケットに頼みます。

push するのはタグだけで、コードは push しません。待つ時間は、GitHub が最大 15 分（`--timeout`）、マーケットが最大 30 分（`--market-wait`）です。どちらのオプションも秒で指定します。

最後に、マーケットからの応答を表示します。応答が `published` か `already_published` なら、ユーザーはそのバージョンをインストールできます。

| `[MARKET] status=` | 意味 | すること |
| --- | --- | --- |
| `published`、`already_published` | 公開されました | 何もする必要はありません |
| `accepted`、`waiting_build`、`verifying`、`retry_wait` | マーケットがまだ処理しています | あとでマーケットのバージョン一覧を見ます |
| `pending_review` | 審査担当者の確認が必要です。多くの場合、承認されたコミットとは別のコミットからビルドされています | 待ちます |
| `approved` | このリリースはすでに承認されています | マーケットのバージョン一覧に載っているか確かめます |
| `rejected` | マーケットがこのリリースを却下しました | 直して、新しいバージョンを公開します |
| `superseded` | 同じバージョンの新しいリリースに置き換わりました | マーケットのバージョン一覧を見ます |
| `platform_attention` | マーケットの運営側の対応が必要です | N.E.K.O チームに連絡します |

最後の三つでは、コマンドが失敗します。ほかは終了コード `0` で終わります。

## 5. 更新を公開する {#_5-publish-an-update}

更新のために申請し直す必要はありません。

1. コードを変えます。
2. `plugin.toml` か、プロジェクトの**概要**タブで `version` を上げます。今の安定版より大きくしてください。
3. コミットしてから `precheck` を実行します。`plugin/plugins/` の外にあるプラグインでは、コミットしていないファイルがあると止まります。問題が見つかったら、直してもう一度コミットします。
4. push して、手順 4 と同じように公開します。

```bash
git -C plugin/plugins/hello_world add -A
git -C plugin/plugins/hello_world commit -m "Improve the greeting"

uv run neko-plugin precheck hello_world

git -C plugin/plugins/hello_world push
uv run neko-plugin publish hello_world
```

## ベータ版とリリースノート {#beta-versions-and-release-notes}

`publish` は必ず安定版として公開し、リリースノートは付けません。ベータ版を出すときや、ノートを書きたいときは、GitHub Release だけを作ります。

```bash
uv run neko-plugin publish github hello_world
```

公開タブでは **GitHub Release のみ**がこれに当たります。そのあとマーケットにサインインし、プラグインのバージョンページを開いて Release を選び、安定版かベータ版かを決めて、ノートを書きます。

ベータ版を、同じ番号のまま安定版にすることはできません。バージョンを上げて、新しい Release を公開してください。

## 公開が止まったとき {#when-publishing-stops}

最後の `[FAIL]` の行を読みます。直したら、同じコマンドをもう一度実行してください。チェックをやり直したあと、すでにあるタグや Release の続きから進みます。

| メッセージ | すること |
| --- | --- |
| `does not have its own git repository` | [公開に必要なファイル](#files-that-publishing-needs)のとおり、`--git` を付けて `setup-repo` を実行します |
| `uncommitted changes` | ファイルをコミットするか、`.gitignore` に加えます |
| `git remote 'origin' must ...` | [手順 1](#_1-put-the-plugin-in-a-public-repository) のとおり、GitHub リポジトリを一つつなぎます |
| `dependency sync did not pass`、`release checks did not pass` | 理由はその上の行にあります。`precheck` でも表示されます |
| `standard release workflow is not current` | [ワークフローを更新する](#update-the-workflows)を参照 |
| `has no upstream`、`HEAD is not pushed` | 表示された `git push` コマンドを実行します |
| `is private`、`is not visible` | GitHub でリポジトリを公開にします |
| `Ruff check failed` | `uv run neko-plugin lint hello_world` を実行し、表示された行を直します |
| `remote tag v0.1.0 points to ..., not HEAD` | このバージョンは、別のコードですでに存在します。バージョンを上げてください |
| `local tag v0.1.0 points to ..., not HEAD` | バージョンを上げるか、表示されたコマンドでタグを削除します |
| `release workflow for v0.1.0 concluded failure` | リンクを開きます。ネットワークの問題なら、GitHub でワークフローを再実行し、もう一度 `publish` します。コードを変える必要があるなら、バージョンを上げます |
| `GitHub API rate limit reached` | `gh auth login` を実行するか、`GH_TOKEN` を設定します |
| `timed out waiting for ...` | **Actions** ページを見てから、もう一度 `publish` を実行します |
| `still not accepted after ... s` | 時間をおいて、下の方法でもう一度マーケットに知らせます |
| `release_version_not_newer` | バージョンを上げます。マーケットのリンクが表示されたら、サインインした状態で開き、そこで一度だけ Release を公開します |

最後の手順だけをやり直すには、Release の URL を渡します。公開タブでは **Market に通知**がこれに当たります。

```bash
uv run neko-plugin publish market https://github.com/your-name/n.e.k.o_plugin_hello_world/releases/tag/v0.1.0
```

プラグインがまだ承認されていない場合や、別のリポジトリで申請した場合は、マーケットに拒否されます。

### ワークフローを更新する {#update-the-workflows}

**公開タブ：** **公開リポジトリ**で**ワークフロー更新をプレビュー**、**ワークフロー更新を適用**の順に押します。

**コマンドライン：**

```bash
uv run neko-plugin setup-repo hello_world --upgrade-github-actions --dry-run
uv run neko-plugin setup-repo hello_world --upgrade-github-actions
```

そのあと、コミットと push をします。変わるのは `verify.yml`、`release.yml`、`ruff.toml` だけです。どれかを自分で編集していた場合は、その名前とともに `[CONFLICT]` と表示され、何も変わりません。そのときは、自分で足した手順を別のワークフローファイルに移し、表示されたファイルを削除して、もう一度コマンドを実行してください。

## バージョンを取り下げる {#withdraw-a-version}

マーケットでプラグインのバージョンページを開き、理由を書いて、バージョンを取り下げます。この操作は取り消せず、その番号も二度と使えません。プラグインを直して、番号を上げたバージョンを公開してください。

## リポジトリのサブフォルダーにあるプラグイン {#plugin-in-a-subfolder-of-its-repository}

`publish` は、プラグインフォルダーの直下に `.git` があることを前提にしています。そのため、リポジトリのサブフォルダーにあるプラグインでは使えません。代わりに次のようにします。

`.github/workflows/verify.yml` と `release.yml` を、リポジトリのいちばん上の階層に置きます。どちらのファイルでも、`plugin-id` の下にプラグインフォルダーを書きます。

```yaml
    with:
      plugin-id: hello_world
      plugin-directory: plugins/hello_world
```

そのあと、自分でタグを push します。たとえば `git tag v0.1.0` と `git push origin v0.1.0` です。Release ができたら、その URL を渡して `publish market` を実行します。

`.github`、`.vscode`、`.gitignore` は、リポジトリのいちばん上の階層に置いてかまいません。GitHub はそこから読み取ります。ただし、手元の `precheck` では、プラグインフォルダーに足りないという報告が出続けます。

省略できる入力がもう一つあります。`package-name` は、パッケージのファイル名を変えるものです。`plugin-id` と `plugin-directory` のすぐ下に、引用符、コメント、`${{ }}` の式を使わず、値をそのまま書いてください。専用のリポジトリがあるプラグインでも使えます。`publish` は `release.yml` からこの名前を読み取ります。
