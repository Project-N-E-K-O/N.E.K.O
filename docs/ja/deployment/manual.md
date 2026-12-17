# ソースからの手動セットアップ

```bash
git clone https://github.com/Project-N-E-K-O/N.E.K.O.git
cd N.E.K.O
uv sync
```

Python は 3.11 固定です。すべての Python module/script/test/temporary command は `uv run` 経由です。Frontend の再 build には Node.js `^22.12.0 || >=24.0.0` が必要です（両 frontend の `engines` の共通範囲。CI は Node 22）。

Frontend は repository root で `.\build_frontend.bat` または `./build_frontend.sh`。内蔵 PNGTuber pack を展開し、内蔵 Live2D asset（Yui Lolita / Yui Origin）を確認し、`npm ci` で plugin manager と shared React chat bundle を生成します。

通常の起動:

```bash
uv run python launcher.py
```

launcher は ports、memory/main/agent、shutdown を調整し、service 起動前に staged cloud-save snapshot を適用します。報告 URL を使い、48911 を固定しないでください。

診断の split mode:

```bash
uv run python -m app.memory_server
uv run python -m app.main_server
uv run python -m app.agent_server
```

ソースからメインサーバーを単独で起動すると、フロントエンドの必須ファイルがない場合や空の場合に警告を表示し、起動を続けます。リポジトリのルートで表示されたビルドスクリプトを実行してください。`NEKO_SKIP_FRONTEND_BUNDLE_CHECK=1` でこの警告を非表示にできます。

Agent、hosted plugin、browser/computer-use は agent/tool が必要です。Split mode は launcher fallback/lifecycle を再現しません。

Split mode で 3 つのプロセスを手動起動する場合は、3 つの端末すべてで同じ `NEKO_INSTANCE_ID`（または `NEKO_AUTOSTART_CSRF_TOKEN`）を export してください。設定しない場合、各プロセスが個別の `AUTOSTART_CSRF_TOKEN` を生成するため、`agent_server` や plugin の `console_proxy` から `main_server` への内部転送リクエストが `403` / `502` で失敗します。

Steam RemoteStorage path は Steam/desktop launcher で確認します。Shutdown は runtime changes を自動 stage しないため、Cloud Save Manager で upload 用 snapshot を準備します。

Main URL の `/api_key` で current Provider と credentials を設定し、connectivity check を実行します。Source mode は Docker API initialization variables を読みません。
