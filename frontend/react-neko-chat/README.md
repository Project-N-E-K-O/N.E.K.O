# React Neko Chat

Both `templates/index.html` and `templates/chat.html` mount the same
`neko-chat-window.iife.js` bundle into `#react-chat-window-root`.
Change chat UI in this package. The host adapter in
`frontend/app-shell/src/chat/app-chat-adapter.ts` forwards legacy
`appendMessage()` calls to the React host. Keep the old DOM chat container
out of the rendering path.

## Three host contexts (any change must be verified in all three)

The same React bundle is mounted into three host contexts, and they behave
differently. Any change here must be checked in **all three** before shipping —
"works in the browser dev server" is **not** sufficient.

1. **`index.html` — desktop browser (wide viewport)**
   - Chat is a collapsible floating panel on top of the main page.
   - Vite dev server (`npm run dev`) approximates this path.
2. **`index.html` — mobile (narrow viewport)**
   - Same route, but the mobile-detection branch kicks in: collapsed bubble,
     drag handle, keyboard-aware scroll, touch-only behaviors.
   - Reproduce by resizing the browser window or via mobile emulation.
3. **`chat.html` — Electron standalone window**
   - The desktop distribution opens chat in its own BrowserWindow. Full-screen
     layout, **no Live2D / side panels**, and **mobile detection is bypassed**
     even if the window is dragged narrow.
   - Electron's Chromium fork is **not** equivalent to a regular browser.
     Known divergence: `scrollTo({ behavior: 'smooth' })` is a silent no-op in
     Electron 41 — so anything depending on smooth scroll must fall back to
     instant assignment (`scrollTop = scrollHeight`).

When editing scroll, sizing, animation, ResizeObserver, keyboard, or touch
logic, mentally walk all three paths first, then smoke-test all three before
declaring the change done.

## UI direction

The target interaction model is a QQ-style chat window, not a full QQ-like application system.

Expected layout direction:

- Main chat area: QQ-style message timeline
- Bottom area: richer composer and action row
- Top area: clearer title, session status, and lightweight actions
- Optional side sections are allowed only if they directly serve the single chat window

Visual goals:

- clearer information hierarchy
- stronger QQ-like desktop chat feel
- denser but more organized message layout
- more room for avatars, timestamps, status, attachments, and system notices

This refactor is expected to be a major chat-window UI redesign, not a rebuild into a full IM system.

## Integration direction

The preferred integration mode is:

- React chat is built as an embeddable module
- existing static pages provide the host container
- host-side bridge adapts websocket, IPC, and legacy page capabilities

The React layer should avoid directly depending on scattered `window.*` globals where possible.

## Source layout

`src/export.ts` exposes the public API. `src/mount.tsx` owns the React roots.
`App.tsx` chooses the surface and contains the compact application.
`FullChatSurface.tsx` owns the full application. Each keeps its own state and hooks.

| Path under `src/` | Responsibility |
| --- | --- |
| `compact/` | Compact composer and speech. The `layout`, `history`, `toolbar`, `fold` and `prompts` directories hold their own views, hooks and tests. |
| `full/` | Full history list and message bubbles. |
| `messages/` | Shared rendering, visibility, previews and reactions. Specialized renderers live in `blocks/` and invitation controls in `invitations/`. |
| `avatar-tools/` | Catalog, selection, runtime and desktop protocol. Local definitions and transport live in `local/`, the library and standalone entry in `manager/`, and the editor UI and model in `editor/`. |
| `composer/` | Recording, draft restoration and guide button locks. |
| `browser/` | Browser pairing and external navigation. |
| `ui/` | Icons, tooltips, focus glow and the error boundary. |
| `styles/` | CSS fragments in the order declared by `styles.css`. |
| `test/` | Test setup and host integration fixtures. Keep feature tests beside the code they exercise. |

Keep the mount API, store, schema, i18n and stylesheet entry paths stable for
hosts and source checks. A backend-only checkout checks the root layout in
`tests/unit/test_react_chat_window_static.py` at the repository root. The
Vitest suite checks the runtime import graph in `tests/module-boundaries.test.ts`.
A shared renderer can consume surface types through `import type`. Runtime
dependencies flow from each surface to its own views and the shared modules.

## Notes for future work

- Favor deliberate UI redesign over one-to-one porting.
- When unsure, prefer architecture that supports a QQ-style chat window rather than the current floating-card layout.
- Avoid expanding scope into contact lists, multi-pane social features, or a full desktop IM shell unless explicitly requested.
