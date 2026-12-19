#!/usr/bin/env bash
# Build frontend projects shipped with production distributions.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if ! command -v npm &> /dev/null; then
  echo "[build_frontend] npm not found, please install Node.js" >&2
  exit 1
fi

if ! command -v uv &> /dev/null; then
  echo "[build_frontend] uv not found, please install uv" >&2
  exit 1
fi

# --- 0. Built-in PNGTuber models ---
uv run --no-sync python "$SCRIPT_DIR/scripts/unpack_builtin_pngtuber.py"

# --- 1. Built-in Live2D models (unpack from assets/) ---
# 每个模型都是 assets/<name>.tar.gz，解到 static/<name>/，marker 是 <name>.moc3。
unpack_live2d_model() {
  local model="$1"
  local archive="$SCRIPT_DIR/assets/$model.tar.gz"
  local dir="$SCRIPT_DIR/static/$model"
  local marker="$dir/$model.moc3"

  if [ ! -f "$archive" ]; then
    echo "[build_frontend] $model archive missing: $archive" >&2
    exit 1
  fi

  if [ ! -f "$marker" ] || [ "$archive" -nt "$marker" ]; then
    echo "[build_frontend] unpacking $model..."
    rm -rf "$dir"
    uv run --no-sync python -I -X utf8 "$SCRIPT_DIR/scripts/unpack_builtin_live2d.py" "$archive" "$dir"
    if [ ! -f "$marker" ]; then
      echo "[build_frontend] $model marker missing after unpack: $marker" >&2
      exit 1
    fi
    echo "[build_frontend] $model done: $dir"
  else
    echo "[build_frontend] $model up to date, skip"
  fi
}

unpack_live2d_model yui-origin
unpack_live2d_model yui-lolita
unpack_live2d_model yui-sister

# Direct builds install the workspace once. The dev launcher passes this
# flag only after verifying or preparing dependencies for the same checkout.
cd "$SCRIPT_DIR"
if [ "${1:-}" != "--deps-ready" ]; then
  npm ci
fi

# --- 2. Plugin Manager (Vue) ---
PM_DIR="$SCRIPT_DIR/frontend/plugin-manager"
PM_DIST="$PM_DIR/dist"

if [ ! -d "$PM_DIR" ]; then
  echo "[build_frontend] plugin-manager dir not found: $PM_DIR" >&2
  exit 1
fi

echo "[build_frontend] building plugin-manager..."
npm run build-only --workspace=frontend/plugin-manager

if [ ! -f "$PM_DIST/index.html" ] || [ ! -s "$PM_DIST/index.html" ]; then
  echo "[build_frontend] plugin-manager build output missing: $PM_DIST/index.html" >&2
  exit 1
fi
echo "[build_frontend] plugin-manager done: $PM_DIST"

# --- 3. React Neko Chat ---
RC_DIR="$SCRIPT_DIR/frontend/react-neko-chat"
RC_DIST="$SCRIPT_DIR/static/react/neko-chat"

if [ ! -d "$RC_DIR" ]; then
  echo "[build_frontend] react-neko-chat dir not found: $RC_DIR" >&2
  exit 1
fi

echo "[build_frontend] building react-neko-chat..."
npm run build --workspace=frontend/react-neko-chat

for chat_file in neko-chat-window.iife.js neko-chat-window.css; do
  if [ ! -f "$RC_DIST/$chat_file" ] || [ ! -s "$RC_DIST/$chat_file" ]; then
    echo "[build_frontend] react-neko-chat build output missing or empty: $RC_DIST/$chat_file" >&2
    exit 1
  fi
done
echo "[build_frontend] react-neko-chat done: $RC_DIST"

# --- 4. App Shell ---
AS_DIR="$SCRIPT_DIR/frontend/app-shell"
AS_DIST="$SCRIPT_DIR/static/dist/app-shell"

if [ ! -d "$AS_DIR" ]; then
  echo "[build_frontend] app-shell dir not found: $AS_DIR" >&2
  exit 1
fi

echo "[build_frontend] building app-shell..."
npm run build --workspace=frontend/app-shell

for app_shell_file in \
  neko-pet-shell.iife.js \
  neko-chat-shell.iife.js \
  neko-avatar-buttons-base.iife.js \
  neko-minimized-preview.iife.js \
  neko-guide-core.iife.js \
  neko-chat-sync.iife.js \
  neko-drawing-guess.iife.js \
  neko-visit-persona.iife.js \
  neko-terminal-boot.iife.js \
  neko-prompt-shared.iife.js \
  neko-agent-hud.iife.js \
  neko-crop-overlay.iife.js \
  neko-screen-inspection.js \
  neko-settings-window.iife.js \
  neko-storage-location.iife.js \
  init.js; do
  if [ ! -f "$AS_DIST/$app_shell_file" ] || [ ! -s "$AS_DIST/$app_shell_file" ]; then
    echo "[build_frontend] app-shell build output missing or empty: $AS_DIST/$app_shell_file" >&2
    exit 1
  fi
done
echo "[build_frontend] app-shell done: $AS_DIST"

echo ""
echo "[build_frontend] all production frontend projects built successfully."
