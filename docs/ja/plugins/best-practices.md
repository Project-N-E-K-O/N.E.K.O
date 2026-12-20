# ベストプラクティス

どのプラグインでも必ず守る 10 のルールと、公開する日に使うチェックリストです。ルールを破ったプラグインは、自分のパソコンでは動いても、ほかの環境で失敗したり、個人的な情報を漏らしたり、公開を断られたりすることがあります。

`neko-plugin init` は、同じルールをプラグインの `AGENTS.md` にも書き込みます。Coding Agent も最初からこのルールを知っています。

## 必ず守る 10 のルール {#the-ten-hard-rules}

### 1. N.E.K.O 本体を変更しない {#_1-do-not-change-n-e-k-o-itself}

編集するのは、プラグインのフォルダーの中だけです。N.E.K.O 本体への変更はパッケージに入らないので、ユーザーには届きません。

### 2. 公開 SDK だけをインポートする {#_2-import-only-the-public-sdk}

使うのは `plugin.sdk.plugin` です。アダプターでは `plugin.sdk.adapter` も使えます。`utils`、`config`、`main_logic`、`memory`、`plugin.core`、`plugin.sdk.shared` などもインポートできてしまいますが、予告なく変わります。それに、プラグインが何を読んでいるのかがユーザーから見えなくなります。

### 3. Python から N.E.K.O のローカルサーバーを呼ばない {#_3-do-not-call-n-e-k-o-s-local-servers-from-python}

ポートはパソコンごとに違い、アドレスは予告なく変わります。しかも、その呼び出しは[権限](./permissions)のしくみを通りません。代わりに `self.plugins`、`self.bus`、`self.push_message` を使ってください。一覧は [SDK リファレンス](./sdk-reference)にあります。プラグインに同梱する Web ページは別の話です。[自分の HTML ページ](./static-ui)を参照してください。

### 4. `print` を使わない {#_4-do-not-use-print}

`print` の出力はプラグインのログに残りません。`self.logger` を使ってください。

### 5. 会話、秘密情報、トークンをログに書かない {#_5-do-not-log-conversations-secrets-or-tokens}

ログファイルは、不具合の報告と一緒に人の手に渡ります。書くのは長さ、ID、エラーの型だけにします。

```python
self.logger.info(f"返信の準備ができました: {len(text)} 文字")
self.logger.warning(f"リクエストに失敗しました: {type(error).__name__}")
```

不具合を探すのに本文が必要なら、自分で作ったダミーの文章を使ってください。

### 6. パスを直接書かない {#_6-do-not-hard-code-paths}

フォルダーの場所はパソコンごとに違います。書き込み先には `self.data_path()` か `self.cache_path()` を使います。同梱したファイルは `self.plugin_dir` から読みます。更新のたびにフォルダーごと入れ替わるので、ここには書き込まないでください。[ファイル](./storage#files)も参照してください。

### 7. イベントループを止めない {#_7-do-not-block-the-event-loop}

`async def` の中に遅い呼び出しが一つあるだけで、そのプラグインのエントリーが全部止まります。プロセスを共有していることがあるので、ほかのプラグインまで止まることも少なくありません。非同期のライブラリか `await asyncio.to_thread(...)` を使ってください。詳しくは[イベントループとブロッキング呼び出し](./runtime-model#event-loops-and-blocking-calls)にあります。

### 8. `requirements.txt` を使わない {#_8-do-not-use-requirements-txt}

パッケージは `pyproject.toml` に宣言します。`requirements.txt` があると、`check` も `build` もエラーになります。[Python パッケージ](./project-python-packages)を参照してください。

### 9. `vendor/`、プログラム、とても大きなファイルをコミットしない {#_9-do-not-commit-vendor-programs-or-very-large-files}

`vendor/` はリリースのたびに作り直されます。コンパイル済みのプログラムやライブラリは、一種類の OS でしか動きません。マーケットには[サイズとファイルの制限](./cli#limits)があります。

### 10. `eval`、`exec`、`pickle`、`shell=True`、`verify=False` を使わない {#_10-do-not-use-eval-exec-pickle-shell-true-or-verify-false}

プラグインは、ユーザーと同じ権限で動きます。最初の四つは、データに紛れ込んだコードを実行してしまうことがあります。`verify=False` にすると、通信の中身を他人に読まれたり、書き換えられたりします。`json` を使い、コマンドの引数はリストで渡し、TLS の検証は有効のままにしてください。

### `check` で見つかるもの {#what-check-finds}

| ルール | `neko-plugin check` |
| --- | --- |
| 2、4、7、10 | [アドバイスの行](./cli-reference#advisory-and-runtime-hints)を出しますが、失敗にはなりません。見つかるのは、`async def` の中に直接書いた `time.sleep(1)` のような、わかりやすい書き方だけです。 |
| 8 | 失敗します |
| 1、3、5、6、9 | 検出しません。自分で確認してください。 |

## 公開する前に {#before-you-publish}

- [ ] `neko-plugin precheck` が通り、`check` の警告にもすべて目を通した。[チェックのレベル](./cli-reference#check-levels)を参照。
- [ ] `plugin.toml` の `description` と `short_description` に、何をするプラグインで、いつ使うのかを書いた。Agent（タスクを実行する N.E.K.O の機能）は、これを見てプラグインを選びます。[plugin.toml](./plugin-toml) を参照。
- [ ] すべてのエントリーに `description` があり、`Ok(...)`、`Err(...)`、または宣言したモデルを返す。[エントリー](./entries#output-contract)を参照。
- [ ] エントリーに `llm_result_fields` を設定した。これがないと、キャラクターにはたいてい「呼び出しが終わった」ことしか伝わりません。[AI に見せる内容を選ぶ](./entries#controlling-what-the-ai-sees)を参照。
- [ ] 正しい入力が必要なエントリーは、`params=` で Pydantic モデルを使う。`input_schema` は呼び出し側に見せるだけで、検証はされません。[Pydantic モデルを使う](./entries#many-parameters-use-a-pydantic-model)を参照。
- [ ] すべての権限を[理由を付けて宣言し](./permissions#declare-what-you-use)、[拒否されても困らない](./permissions#handle-a-refusal)ようにした。
- [ ] 時間のかかるエントリーに `timeout=` を設定した。[タイムアウト](./runtime-model#timeouts)を参照。
- [ ] `startup` はすぐに終わり、大事なデータの保存を `shutdown` だけに頼っていない。[起動、停止、クラッシュ](./runtime-model#starting-stopping-and-crashes)を参照。
- [ ] なくなるとユーザーが困るデータは、キーバリューストア、データベース、`self.data_path()` のどれかに置いた。`self` の属性はリロードのたびに消えます。[設定・データ・ファイル](./storage)を参照。
- [ ] ほかのプラグインを呼ぶときは `Err` も処理する。[ほかのプラグインを呼ぶ](./sdk-reference#call-another-plugin)を参照。
- [ ] パッケージは Python だけで書かれたものか、そうでなければ `uv.lock` を同梱した。[コンパイル済みコードを含むパッケージ](./project-python-packages#packages-with-compiled-code)を参照。
- [ ] Git リポジトリにキー、トークン、個人情報が入っていない。自分のパソコンで作ったパッケージには、Git が無視しているファイルも入ります。[パッケージに入るもの](./cli-reference#what-goes-into-a-package)を参照。

終わったら、[プラグインの公開と更新](./cli)に進んでください。
