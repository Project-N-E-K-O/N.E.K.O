#!/usr/bin/env bash
# Verify frontend build outputs that are required by packaged desktop builds.
set -euo pipefail

for model in yui-lolita yui-origin yui-sister; do
  required_model_file="static/$model/$model.model3.json"
  if [ ! -s "$required_model_file" ]; then
    echo "ERROR: missing or empty $required_model_file after build_frontend.sh" >&2
    exit 1
  fi
done

for model in yui-lolita yui-origin yui-sister; do
  required_pngtuber_file="static/pngtuber/$model/model.json"
  if [ ! -s "$required_pngtuber_file" ]; then
    echo "ERROR: missing or empty $required_pngtuber_file after build_frontend.sh" >&2
    exit 1
  fi
done

# The catalog and UI ship with the application; optional image packs do not.
for file in static/pngtuber-catalog.json static/js/model_manager/pngtuber-downloads.js; do
  if [ ! -s "$file" ]; then
    echo "ERROR: missing optional PNGTuber download support: $file" >&2
    exit 1
  fi
done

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
  required_app_shell_file="static/dist/app-shell/$app_shell_file"
  if [ ! -s "$required_app_shell_file" ]; then
    echo "ERROR: missing or empty $required_app_shell_file after build_frontend.sh" >&2
    exit 1
  fi
done

for file in \
  static/react/neko-chat/neko-chat-window.iife.js \
  static/react/neko-chat/neko-chat-window.css \
  frontend/plugin-manager/dist/index.html; do
  if [ ! -s "$file" ]; then
    echo "ERROR: missing or empty $file after build_frontend.sh" >&2
    exit 1
  fi
done
