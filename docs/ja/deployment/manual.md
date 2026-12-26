# ソースからの手動セットアップ

```bash
git clone https://github.com/Project-N-E-K-O/N.E.K.O.git
cd N.E.K.O
uv sync
```

Python 3.11 を使い、モジュール、スクリプト、テスト、一時的なコマンドもすべて `uv run` で実行します。フロントエンドのビルドに必要な Node.js のバージョンは、ルートの `package.json` にある `^22.12.0 || >=24.0.0` です。

リポジトリのルートで `.\build_frontend.bat` または `./build_frontend.sh` を実行します。スクリプトは同梱の PNGTuber と Live2D モデルを展開し、ルートで `npm ci` を一度実行してから、アプリシェル（`static/dist/app-shell/`）、プラグインマネージャー（`frontend/plugin-manager/dist/index.html`）、共有の React チャット（`static/react/neko-chat/neko-chat-window.iife.js`）をビルドします。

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

Split mode で 3 つのプロセスを手動起動する場合は、3 つの端末すべてで同じ `NEKO_INSTANCE_ID`（または `NEKO_AUTOSTART_CSRF_TOKEN`）を export してください。`NEKO_AUTOSTART_CSRF_TOKEN` が優先されるため、3 つの端末すべてで同じ値にするか、どこにも設定しないでください。設定しない場合、各プロセスが個別の `AUTOSTART_CSRF_TOKEN` を生成するため、`agent_server` や plugin の `console_proxy` から `main_server` への内部転送リクエストが `403` / `502` で失敗します。どのプロセスにも設定していない場合、`agent_server` はトークンを確認しないため、メインページの Agent スイッチは通常どおり切り替えられます。ただし、コンソールページのスイッチは失敗します。また、タスクが確認を求めても、チャットウィンドウには質問が表示されず回答もできないため、コンソールで回答してください。`agent_server` に設定した値と `main_server` の値が異なる場合は、メインページのスイッチも失敗します。

Steam RemoteStorage path は Steam/desktop launcher で確認します。Shutdown は runtime changes を自動 stage しないため、Cloud Save Manager で upload 用 snapshot を準備します。

Main URL の `/api_key` で current Provider と credentials を設定し、connectivity check を実行します。Source mode は Docker API initialization variables を読みません。
