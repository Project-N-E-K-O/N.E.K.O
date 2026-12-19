# Development Setup

## Clone and synchronize

```bash
git clone https://github.com/Project-N-E-K-O/N.E.K.O.git
cd N.E.K.O
uv sync
```

`uv` selects the Python 3.11 environment pinned by `pyproject.toml`. Run modules, scripts, pytest, and temporary Python commands through `uv run`. Rebuilding the frontends needs Node.js `^22.12.0 || >=24.0.0` as specified by the root `package.json`.

## Build frontend assets

```powershell
.\build_frontend.bat
```

```bash
./build_frontend.sh
```

Both scripts unpack the bundled PNGTuber packs and Live2D models (Yui Lolita, Yui Origin and Yui Sister), run `npm ci` once at the repository root and build the three applications. The app shell writes to `static/dist/app-shell/`, the React chat to `static/react/neko-chat/` and the Vue plugin manager to `frontend/plugin-manager/dist/`.

## Work on one frontend

The three applications and the two shared packages use a single root `package-lock.json`. After a lockfile update, run `npm ci` at the repository root. From that directory, choose the command for the application you are changing. Use separate terminals for concurrent servers.

```bash
npm run dev --workspace=frontend/plugin-manager
npm run dev --workspace=frontend/react-neko-chat
npm run watch --workspace=frontend/app-shell
```

The plugin manager uses port 5173 and proxies to `VITE_BACKEND_URL` or `http://localhost:48916`. React chat uses port 5174. Both `templates/index.html` and `templates/chat.html` mount its production bundle. The app shell watcher rebuilds assets for the backend to serve.

Run `npm run build`, `npm test` or `npm run typecheck` at the root for all three applications. Inside an application directory, you can omit its `--workspace` option.

If `npm ls --all` reports KaTeX 0.19.1 as invalid with npm 11.6.2, repeat the check with npm 11.21.0. With the same root lock, both npm 10.9.2 and 11.21.0 verified the tree. The root override keeps the renderer and both math plugins on one KaTeX version.

## Start and verify

```bash
uv run python launcher.py
```

Open the URL reported by the launcher, normally `http://127.0.0.1:48911`. Configure providers at `/api_key`; use `/health` for startup diagnosis.

## Basic checks

```bash
uv run pytest
uv run ruff check .
```

CI also runs repository-specific checks for async blocking, banned logging imports, prompt/i18n rules, LLM budgets, API trailing slashes, module layering, docs paths, and core contracts. Read `.github/workflows/analyze.yml` before claiming local CI parity.
