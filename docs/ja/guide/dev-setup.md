# 開発環境の構築

```bash
git clone https://github.com/Project-N-E-K-O/N.E.K.O.git
cd N.E.K.O
uv sync
```

`uv` が Python 3.11 を選択します。Python のモジュール、スクリプト、pytest、一時的なコマンドもすべて `uv run` で実行します。フロントエンドのビルドに必要な Node.js のバージョンは、ルートの `package.json` にある `^22.12.0 || >=24.0.0` です。

```powershell
.\build_frontend.bat
```

```bash
./build_frontend.sh
```

どちらのスクリプトも同梱の PNGTuber と Live2D モデル（Yui Lolita、Yui Origin、Yui Sister）を展開し、リポジトリのルートで `npm ci` を一度実行してから 3 つのアプリをビルドします。出力先はアプリシェルが `static/dist/app-shell/`、React チャットが `static/react/neko-chat/`、Vue プラグインマネージャーが `frontend/plugin-manager/dist/` です。

## アプリごとの開発

3 つのアプリと 2 つの共有パッケージは、ルートの `package-lock.json` を共有します。ロックファイルを更新したら、リポジトリのルートで `npm ci` を実行します。続いて同じ場所で対象のアプリのコマンドを選んでください。複数のサーバーを同時に使う場合は別々のターミナルで起動します。

```bash
npm run dev --workspace=frontend/plugin-manager
npm run dev --workspace=frontend/react-neko-chat
npm run watch --workspace=frontend/app-shell
```

プラグインマネージャーはポート 5173 を使用し、`VITE_BACKEND_URL`（既定値は `http://localhost:48916`）へ転送します。React チャットのポートは 5174 です。`templates/index.html` と `templates/chat.html` が同じ本番用バンドルを読み込みます。アプリシェルの監視コマンドはバックエンドが配信する静的ファイルを自動的に再ビルドします。

ルートでは `npm run build`、`npm test`、`npm run typecheck` で 3 つのアプリのビルド、テスト、型チェックを実行できます。各アプリのディレクトリでは `--workspace` を省略できます。

npm 11.6.2 の `npm ls --all` で KaTeX 0.19.1 が無効と表示された場合は、npm 11.21.0 で再確認してください。同じロックファイルを使った検証では npm 10.9.2 と 11.21.0 の両方で依存関係のチェックに合格しました。ルートの `overrides` でレンダラーと 2 つの数式プラグインが同じ KaTeX を使うようにしています。

## 起動と確認

```bash
uv run python launcher.py
```

Launcher URL を開き、`/api_key` で設定、`/health` で診断します。

```bash
uv run pytest
uv run ruff check .
```

CI parity を主張する前に repository-specific checks を含む `.github/workflows/analyze.yml` を確認してください。
