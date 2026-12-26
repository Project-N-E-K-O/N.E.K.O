# Manual Source Setup

## Install

```bash
git clone https://github.com/Project-N-E-K-O/N.E.K.O.git
cd N.E.K.O
uv sync
```

Python is pinned to 3.11. Run every Python module, script, test, and temporary command through `uv run`. Rebuilding the frontends needs Node.js `^22.12.0 || >=24.0.0` as specified by the root `package.json`.

## Build frontend assets

From the repository root:

```powershell
.\build_frontend.bat
```

```bash
./build_frontend.sh
```

Both scripts unpack the built-in PNGTuber packs and Live2D models, run `npm ci` once at the repository root, and build the app shell (`static/dist/app-shell/`), plugin manager (`frontend/plugin-manager/dist/index.html`) and shared React chat (`static/react/neko-chat/neko-chat-window.iife.js`).

## Run normally

```bash
uv run python launcher.py
```

The launcher plans ports, starts memory/main/agent services, coordinates shutdown, and follows the desktop startup path more closely than split mode. It also applies any staged cloud-save snapshot before server startup. Open the URL it reports; 48911 is only the preferred main port.

## Diagnostic split mode

Use separate terminals only to isolate services:

```bash
uv run python -m app.memory_server
uv run python -m app.main_server
uv run python -m app.agent_server
```

When run from source, the standalone main server warns about missing or empty frontend entry files and continues. Run the indicated build script in the repository root. Set `NEKO_SKIP_FRONTEND_BUNDLE_CHECK=1` to suppress the warning.

The main UI can load with memory and main, but Agent, hosted-plugin, browser/computer-use, and related capabilities require agent/tool. Split mode does not reproduce launcher fallback ports or coordinated lifecycle behavior.

When launching services manually in split mode, export the same `NEKO_INSTANCE_ID` across all three terminals (or set `NEKO_AUTOSTART_CSRF_TOKEN`, which takes precedence: give all three the same value, or none of them any). Otherwise each process derives its own random `AUTOSTART_CSRF_TOKEN`, causing internal forwarding from `agent_server` and plugin `console_proxy` to `main_server` to fail with `403` / `502`. When no process is given a value, the Agent switches on the main page keep working, because `agent_server` then does not ask for a token. The switches on the console page still fail, though, and when a task needs your confirmation, the chat window can neither show the question nor take your answer: answer it in the console. When `agent_server` is given a value and `main_server` holds another, the switches on the main page fail as well.

## Cloud-save notes

- Validate the Steam RemoteStorage path through Steam or the desktop launcher.
- Main-server split mode can perform the fallback staged-snapshot import and notify memory to reload.
- Shutdown does not automatically stage runtime changes. Use Cloud Save Manager to prepare/replace the per-character snapshot intended for upload.
- On macOS source runs, only if Gatekeeper blocks the local unnotarized Steamworks libraries, launch from the repository root and apply the documented quarantine/signing workaround to the two `steamworks/*.dylib` files; do not run that workaround preemptively.

## Configure and verify

Open `/api_key` on the reported main URL, select current Core/Assist providers, enter their credentials, and run the connectivity checks. Source mode does not consume Docker's API-initialization variables.

Use `/health` for startup diagnosis and [Local Embedding Model Assets](./embedding-models) when preparing optional vectors.
