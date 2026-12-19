import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { build } from 'vite';

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
export const PACKAGE_ROOT = path.resolve(SCRIPT_DIR, '..');
export const REPO_ROOT = path.resolve(PACKAGE_ROOT, '../..');
export const OUT_DIR = path.resolve(REPO_ROOT, 'static/dist/app-shell');
const SHARED_CONTRACTS_DIR = path.resolve(PACKAGE_ROOT, '../shared-contracts');

/**
 * Host and initializer bundles, plus the lazy screen-inspection ES module.
 *
 * Rollup/Vite does not support multiple entries in a single `format: 'iife'`
 * build (it errors on code-splitting). We invoke Vite's programmatic `build()`
 * once per entry in sequence. The inspection entry keeps its named export
 * and is only loaded when a WebSocket request needs it.
 */
export const APP_SHELL_ENTRIES = Object.freeze([
  Object.freeze({
    id: 'pet-shell',
    entry: 'src/entries/pet-shell.ts',
    globalName: '__NEKO_APP_SHELL_PET_BUNDLE__',
    fileName: 'neko-pet-shell.iife.js',
  }),
  Object.freeze({
    id: 'chat-shell',
    entry: 'src/entries/chat-shell.ts',
    globalName: '__NEKO_APP_SHELL_CHAT_BUNDLE__',
    fileName: 'neko-chat-shell.iife.js',
  }),
  Object.freeze({
    id: 'avatar-buttons-base',
    entry: 'src/entries/avatar-buttons-base.ts',
    globalName: '__NEKO_APP_SHELL_AVATAR_BUTTONS_BASE_BUNDLE__',
    fileName: 'neko-avatar-buttons-base.iife.js',
  }),
  Object.freeze({
    id: 'minimized-preview',
    entry: 'src/entries/minimized-preview.ts',
    globalName: '__NEKO_APP_SHELL_MINIMIZED_PREVIEW_BUNDLE__',
    fileName: 'neko-minimized-preview.iife.js',
  }),
  Object.freeze({
    id: 'guide-core',
    entry: 'src/entries/guide-core.ts',
    globalName: 'NekoGuideCore',
    fileName: 'neko-guide-core.iife.js',
  }),
  Object.freeze({
    id: 'chat-sync',
    entry: 'src/entries/chat-sync.ts',
    globalName: '__NEKO_APP_SHELL_CHAT_SYNC_BUNDLE__',
    fileName: 'neko-chat-sync.iife.js',
  }),
  Object.freeze({
    id: 'drawing-guess',
    entry: 'src/entries/drawing-guess.ts',
    globalName: '__NEKO_APP_SHELL_DRAWING_GUESS_BUNDLE__',
    fileName: 'neko-drawing-guess.iife.js',
  }),
  Object.freeze({
    id: 'visit-persona',
    entry: 'src/entries/visit-persona.ts',
    globalName: '__NEKO_APP_SHELL_VISIT_PERSONA_BUNDLE__',
    fileName: 'neko-visit-persona.iife.js',
  }),
  Object.freeze({
    id: 'terminal-boot',
    entry: 'src/entries/terminal-boot.ts',
    globalName: '__NEKO_APP_SHELL_TERMINAL_BOOT_BUNDLE__',
    fileName: 'neko-terminal-boot.iife.js',
  }),
  Object.freeze({
    id: 'prompt-shared',
    entry: 'src/entries/prompt-shared.ts',
    globalName: '__NEKO_APP_SHELL_PROMPT_SHARED_BUNDLE__',
    fileName: 'neko-prompt-shared.iife.js',
  }),
  Object.freeze({
    id: 'agent-hud',
    entry: 'src/entries/agent-hud.ts',
    globalName: '__NEKO_APP_SHELL_AGENT_HUD_BUNDLE__',
    fileName: 'neko-agent-hud.iife.js',
  }),
  Object.freeze({
    id: 'crop-overlay',
    entry: 'src/entries/crop-overlay.ts',
    globalName: '__NEKO_APP_SHELL_CROP_OVERLAY_BUNDLE__',
    fileName: 'neko-crop-overlay.iife.js',
  }),
  Object.freeze({
    id: 'screen-inspection',
    entry: 'src/media/app-screen-inspection.ts',
    format: 'es',
    fileName: 'neko-screen-inspection.js',
  }),
  Object.freeze({
    id: 'settings-window',
    entry: 'src/entries/settings-window.ts',
    globalName: '__NEKO_APP_SHELL_SETTINGS_WINDOW_BUNDLE__',
    fileName: 'neko-settings-window.iife.js',
  }),
  Object.freeze({
    id: 'storage-location',
    entry: 'src/entries/storage-location.ts',
    globalName: '__NEKO_APP_SHELL_STORAGE_LOCATION_BUNDLE__',
    fileName: 'neko-storage-location.iife.js',
  }),
  Object.freeze({
    id: 'init',
    entry: 'src/entries/init.ts',
    globalName: '__NEKO_APP_SHELL_INIT_BUNDLE__',
    fileName: 'init.js',
  }),
]);

export function createEntryViteConfig(
  spec,
  { emptyOutDir = false, watch = false, outDir = OUT_DIR, logLevel = 'info' } = {},
) {
  return {
    configFile: false,
    root: PACKAGE_ROOT,
    publicDir: false,
    logLevel,
    resolve: {
      alias: {
        '@neko/shared-contracts': SHARED_CONTRACTS_DIR,
      },
    },
    build: {
      outDir,
      emptyOutDir,
      sourcemap: false,
      minify: 'esbuild',
      target: 'es2020',
      watch: watch ? {} : null,
      lib: {
        entry: path.resolve(PACKAGE_ROOT, spec.entry),
        formats: [spec.format ?? 'iife'],
        name: spec.globalName,
        fileName: () => spec.fileName,
      },
      rollupOptions: {
        output: {
          extend: false,
          inlineDynamicImports: true,
        },
      },
    },
  };
}

export async function buildAllEntries({ watch = false, outDir = OUT_DIR, logLevel = 'info' } = {}) {
  if (watch) {
    // Clean once before spawning per-entry watchers so an incremental rebuild
    // of entry 0 never deletes the sibling bundles in static/dist/app-shell/.
    fs.rmSync(outDir, { recursive: true, force: true });
    fs.mkdirSync(outDir, { recursive: true });

    const watchers = [];
    for (const spec of APP_SHELL_ENTRIES) {
      const watcher = await build(
        createEntryViteConfig(spec, { emptyOutDir: false, watch: true, outDir, logLevel }),
      );
      watchers.push(watcher);
    }

    const closeAll = async () => {
      await Promise.all(
        watchers.map((watcher) =>
          watcher && typeof watcher.close === 'function' ? watcher.close() : Promise.resolve(),
        ),
      );
      process.exit(0);
    };
    process.once('SIGINT', () => {
      void closeAll();
    });
    process.once('SIGTERM', () => {
      void closeAll();
    });
    return watchers;
  }

  try {
    for (let index = 0; index < APP_SHELL_ENTRIES.length; index += 1) {
      const spec = APP_SHELL_ENTRIES[index];
      await build(
        createEntryViteConfig(spec, { emptyOutDir: index === 0, watch: false, outDir, logLevel }),
      );
    }

    const missing = [];
    for (const spec of APP_SHELL_ENTRIES) {
      const outPath = path.join(outDir, spec.fileName);
      if (!fs.existsSync(outPath) || fs.statSync(outPath).size === 0) {
        missing.push(outPath);
      }
    }
    if (missing.length > 0) {
      throw new Error(
        `[app-shell] Build completed with missing or empty output(s): ${missing.join(', ')}`,
      );
    }
  } catch (error) {
    // Never leave a half-populated static/dist/app-shell directory behind so
    // directory-level readiness checks cannot mistake partial output for a full build.
    fs.rmSync(outDir, { recursive: true, force: true });
    throw error;
  }
  return APP_SHELL_ENTRIES.map((spec) => path.join(outDir, spec.fileName));
}

const isDirectExecution =
  typeof process.argv[1] === 'string' &&
  import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href;

if (isDirectExecution) {
  const watch = process.argv.includes('--watch');
  buildAllEntries({ watch }).catch((error) => {
    console.error('[app-shell] build failed:', error);
    process.exit(1);
  });
}
