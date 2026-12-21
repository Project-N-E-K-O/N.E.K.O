'use strict';

const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const PROJECT_ROOT = path.resolve(__dirname, '..', '..');
const {
  readMigratedPartSource,
  loadDomainSourcesManifest,
  transpileTsSource,
} = require(path.join(PROJECT_ROOT, 'static', 'app-part-test-utils.cjs'));

function normalizeRelPath(inputPath) {
  return String(inputPath || '').replace(/\\/g, '/').replace(/^\.\//, '').replace(/\/+$/, '');
}

const AVATAR_LEGACY_PREFIX = 'static/avatar/avatar-ui-buttons/';
const SHARED_SUPPORT_TS_PATHS = [
  'frontend/app-shell/src/runtime-registry.ts',
  'frontend/app-shell/src/avatar/floating-controls/constants.ts',
  'frontend/app-shell/src/avatar/floating-controls/state.ts',
];

const BASE_LEGACY_PART_NAMES = [
  'cat-resource-registry.js',
  'core.js',
  'idle-assets-and-question.js',
  'idle-playground.js',
  'idle-actions-and-audio.js',
  'idle-drag-and-subactions.js',
  'idle-journey-and-presentation.js',
  'idle-cat-mind-observations.js',
  'methods-setup.js',
  'methods-buttons.js',
  'methods-return.js',
  'methods-state-and-cleanup.js',
];

function toLegacyRelPath(partOrRelPath) {
  const normalized = normalizeRelPath(partOrRelPath);
  if (normalized.startsWith('static/') || normalized.startsWith('frontend/')) {
    return normalized;
  }
  return `${AVATAR_LEGACY_PREFIX}${normalized}`;
}

function stripModuleSyntax(source) {
  let text = String(source || '');
  // Remove multi-line or single-line ESM import statements.
  text = text.replace(
    /^[ \t]*import\s+(?:type\s+)?(?:[\s\S]*?\s+from\s+)?['"][^'"]+['"];?[ \t]*\r?$/gm,
    '',
  );
  // Remove re-export blocks: `export { ... };` or `export { ... } from '...';`
  text = text.replace(
    /^[ \t]*export\s+(?:type\s+)?\{[\s\S]*?\}(?:\s+from\s+['"][^'"]+['"])?;?[ \t]*\r?$/gm,
    '',
  );
  // Remove wildcard re-exports: `export * from '...';`
  text = text.replace(
    /^[ \t]*export\s+\*(?:\s+as\s+[A-Za-z0-9_$]+)?\s+from\s+['"][^'"]+['"];?[ \t]*\r?$/gm,
    '',
  );
  // Strip `export ` prefix from declarations so they execute cleanly in VM scope
  // while preserving original `const`/`let` declarations for slice-based tests.
  text = text.replace(
    /^([ \t]*)export\s+(?:default\s+)?(?=(?:async\s+)?function\b|const\b|let\b|var\b|class\b)/gm,
    '$1',
  );
  return text;
}

function transpileTsFile(tsRelPath, options = {}) {
  const repoRoot = options.repoRoot ? path.resolve(options.repoRoot) : PROJECT_ROOT;
  const fullPath = path.resolve(repoRoot, tsRelPath);
  if (!fs.existsSync(fullPath)) {
    throw new Error(`TS source not found: ${fullPath}`);
  }
  const manifest = loadDomainSourcesManifest({ repoRoot });
  const mappedLegacy = Object.entries(manifest.files || {}).find(
    ([, target]) => normalizeRelPath(target) === normalizeRelPath(tsRelPath),
  );
  if (mappedLegacy) {
    return readMigratedPartSource(mappedLegacy[0], {
      ...options,
      repoRoot,
      transpile: true,
      format: 'esm',
    });
  }
  const raw = fs.readFileSync(fullPath, 'utf8');
  return transpileTsSource(raw, fullPath, {
    ...options,
    repoRoot,
    format: 'esm',
  });
}

function readSingleAvatarSource(partOrRelPath, options = {}) {
  const repoRoot = options.repoRoot ? path.resolve(options.repoRoot) : PROJECT_ROOT;
  const rel = toLegacyRelPath(partOrRelPath);
  if (rel.startsWith('frontend/')) {
    const code = options.raw
      ? fs.readFileSync(path.resolve(repoRoot, rel), 'utf8')
      : transpileTsFile(rel, { ...options, repoRoot });
    return options.stripModule === false ? code : stripModuleSyntax(code);
  }
  if (options.raw) {
    return readMigratedPartSource(rel, { ...options, repoRoot, transpile: false });
  }
  const code = readMigratedPartSource(rel, {
    ...options,
    repoRoot,
    transpile: true,
    format: 'esm',
  });
  return options.stripModule === false ? code : stripModuleSyntax(code);
}

function readAvatarPartSource(partOrRelPath, options = {}) {
  const legacy = toLegacyRelPath(partOrRelPath);
  const manifest = loadDomainSourcesManifest(options);
  const entry = manifest.directories?.[AVATAR_LEGACY_PREFIX.slice(0, -1)];
  const extras = entry?.companions?.[path.posix.basename(legacy)] || [];
  // The VM models the old single-script scope. ESM consumers should load the
  // actual module and let the bundler resolve its imports.
  if (!legacy.startsWith(AVATAR_LEGACY_PREFIX) || !extras.length || options.stripModule === false) {
    return readSingleAvatarSource(legacy, options);
  }
  return [...extras, legacy].map(part => readSingleAvatarSource(part, options)).join('\n');
}

function bindAvatarCallbacks(context) {
  // VM tests replace individual functions after evaluating the source.
  const call = name => (...args) => context[name](...args);
  const handlers = {
    stepPhysics: call('_stepNekoIdleCat1PlaygroundPhysics'),
    onQuestionBlockClick: call('_handleNekoIdleCat1PlaygroundQuestionBlockCloneClick'),
  };
  const actions = {
    playYarn: call('_playNekoIdleCat1PlayAction'),
    stretch: call('_playNekoIdleCat1StretchAction'),
    syncPlayground: call('_syncNekoIdleCat1PlaygroundBasicPresentation'),
  };
  if (context.bindPlaygroundHandlers) context.bindPlaygroundHandlers(handlers);
  else context.playgroundHandlers = handlers;
  if (context.bindJourneyActions) context.bindJourneyActions(actions);
  else context.journeyActions = actions;
}

function extractAvatarFunctions(source, names) {
  return names.map(name => extractFunctionSource(source, name)).join('\n');
}

function readAvatarBaseCombinedSource(options = {}) {
  const parts = options.parts || BASE_LEGACY_PART_NAMES;
  const includeShared = options.includeShared !== false;
  const chunks = [];
  if (includeShared) {
    for (const sharedPath of SHARED_SUPPORT_TS_PATHS) {
      chunks.push(readAvatarPartSource(sharedPath, options));
    }
  }
  for (const part of parts) {
    chunks.push(readAvatarPartSource(part, options));
  }
  return chunks.join('\n');
}

/**
 * Extract a complete function declaration `function <name>(...) { ... }` using
 * comment- and string-aware brace matching so output is identical across both
 * esbuild (2-space) and Node stripTypeScriptTypes Tier 4 (4-space).
 */
function extractFunctionSource(source, funcName) {
  const escaped = funcName.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const pattern = new RegExp(
    `(?:^|\\n)[ \\t]*(?:export[ \\t]+)?(?:async[ \\t]+)?function[ \\t]+${escaped}[ \\t]*\\(`,
    'g',
  );
  const match = pattern.exec(source);
  if (!match) {
    throw new Error(`Function not found: ${funcName}`);
  }
  const start = match[0].startsWith('\n') ? match.index + 1 : match.index;
  let i = match.index + match[0].length;
  // Walk to matching ')' of parameter list.
  let parenDepth = 1;
  let mode = 'code';
  while (i < source.length && parenDepth > 0) {
    const ch = source[i];
    const next = source[i + 1];
    if (mode === 'code') {
      if (ch === '/' && next === '/') { mode = 'line-comment'; i += 2; continue; }
      if (ch === '/' && next === '*') { mode = 'block-comment'; i += 2; continue; }
      if (ch === "'") { mode = 'single'; i += 1; continue; }
      if (ch === '"') { mode = 'double'; i += 1; continue; }
      if (ch === '`') { mode = 'template'; i += 1; continue; }
      if (ch === '(') parenDepth += 1;
      else if (ch === ')') parenDepth -= 1;
    } else if (mode === 'line-comment') {
      if (ch === '\n') mode = 'code';
    } else if (mode === 'block-comment') {
      if (ch === '*' && next === '/') { mode = 'code'; i += 2; continue; }
    } else if (mode === 'single') {
      if (ch === '\\') { i += 2; continue; }
      if (ch === "'") mode = 'code';
    } else if (mode === 'double') {
      if (ch === '\\') { i += 2; continue; }
      if (ch === '"') mode = 'code';
    } else if (mode === 'template') {
      if (ch === '\\') { i += 2; continue; }
      if (ch === '`') mode = 'code';
    }
    i += 1;
  }
  // Find opening '{' of body.
  while (i < source.length && source[i] !== '{') {
    i += 1;
  }
  if (i >= source.length) {
    throw new Error(`Missing opening brace for function: ${funcName}`);
  }
  let braceDepth = 1;
  i += 1;
  mode = 'code';
  while (i < source.length && braceDepth > 0) {
    const ch = source[i];
    const next = source[i + 1];
    if (mode === 'code') {
      if (ch === '/' && next === '/') { mode = 'line-comment'; i += 2; continue; }
      if (ch === '/' && next === '*') { mode = 'block-comment'; i += 2; continue; }
      if (ch === "'") { mode = 'single'; i += 1; continue; }
      if (ch === '"') { mode = 'double'; i += 1; continue; }
      if (ch === '`') { mode = 'template'; i += 1; continue; }
      if (ch === '{') braceDepth += 1;
      else if (ch === '}') braceDepth -= 1;
    } else if (mode === 'line-comment') {
      if (ch === '\n') mode = 'code';
    } else if (mode === 'block-comment') {
      if (ch === '*' && next === '/') { mode = 'code'; i += 2; continue; }
    } else if (mode === 'single') {
      if (ch === '\\') { i += 2; continue; }
      if (ch === "'") mode = 'code';
    } else if (mode === 'double') {
      if (ch === '\\') { i += 2; continue; }
      if (ch === '"') mode = 'code';
    } else if (mode === 'template') {
      if (ch === '\\') { i += 2; continue; }
      if (ch === '`') mode = 'code';
    }
    i += 1;
  }
  if (braceDepth !== 0) {
    throw new Error(`Unterminated function body: ${funcName}`);
  }
  return source.slice(start, i).replace(/^[ \t]*export\s+/, '');
}

const INIT_FN_BY_LEGACY_PART = {
  'cat-resource-registry.js': (ctx) => {
    if (typeof ctx.createNekoCatResourceRegistry === 'function') {
      const win = ctx.window || ctx;
      win.NekoCatResourceRegistry = ctx.createNekoCatResourceRegistry(win);
    }
  },
  'core.js': (ctx) => { if (typeof ctx.initCore === 'function') ctx.initCore(); },
  'idle-assets-and-question.js': (ctx) => { if (typeof ctx.initIdleAssetsAndQuestion === 'function') ctx.initIdleAssetsAndQuestion(); },
  'idle-playground.js': (ctx) => { if (typeof ctx.initIdlePlayground === 'function') ctx.initIdlePlayground(); },
  'idle-actions-and-audio.js': (ctx) => { if (typeof ctx.initIdleActionsAndAudio === 'function') ctx.initIdleActionsAndAudio(); },
  'idle-drag-and-subactions.js': (ctx) => { if (typeof ctx.initIdleDragAndSubactions === 'function') ctx.initIdleDragAndSubactions(); },
  'idle-journey-and-presentation.js': (ctx) => { if (typeof ctx.initIdleJourneyAndPresentation === 'function') ctx.initIdleJourneyAndPresentation(); },
  'idle-cat-mind-observations.js': (ctx) => { if (typeof ctx.initIdleCatMindObservations === 'function') ctx.initIdleCatMindObservations(); },
  'methods-setup.js': (ctx) => { if (typeof ctx.initMethodsSetup === 'function') ctx.initMethodsSetup(); },
  'methods-buttons.js': (ctx) => { if (typeof ctx.initMethodsButtons === 'function') ctx.initMethodsButtons(); },
  'methods-return.js': (ctx) => { if (typeof ctx.initMethodsReturn === 'function') ctx.initMethodsReturn(); },
  'methods-state-and-cleanup.js': (ctx) => { if (typeof ctx.initMethodsStateAndCleanup === 'function') ctx.initMethodsStateAndCleanup(); },
};

function installLegacyStateAliases(context) {
  if (!context || !context.avatarBaseState) return;
  const aliasMap = {
    _nekoIdleCat1PlaygroundViewportBottomPx: 'playgroundViewportBottomPx',
    _nekoIdleCat1PlaygroundViewportTopPx: 'playgroundViewportTopPx',
    _nekoIdleCat1PlaygroundViewportLeftPx: 'playgroundViewportLeftPx',
    _nekoIdleCat1PlaygroundViewportRightPx: 'playgroundViewportRightPx',
    _nekoIdleCat1PlaygroundViewportBottomRefreshSeq: 'playgroundViewportBottomRefreshSeq',
    _nekoCatMindActionRunSequence: 'catMindActionRunSequence',
    _nekoIdleThoughtBubblePopPreloadImage: 'thoughtBubblePopPreloadImage',
    _nekoCatMindRestChanged: 'catMindRestChanged',
    _nekoIdleDesktopChatMinimizedState: 'desktopChatMinimizedState',
    _nekoIdleDesktopCompactSurfaceState: 'desktopCompactSurfaceState',
    _nekoIdleDesktopChatPairMoveLastDispatchAt: 'desktopChatPairMoveLastDispatchAt',
    _nekoIdleDesktopChatPairMoveLastDispatchSignature: 'desktopChatPairMoveLastDispatchSignature',
    _nekoIdleCompactSurfaceDragging: 'compactSurfaceDragging',
    _nekoIdleCompactSurfaceSettleTimer: 'compactSurfaceSettleTimer',
    _NEKO_IDLE_CAT1_RAPID_DRAG_ASSET_URL: 'rapidDragAssetUrl',
    _NEKO_IDLE_RETURN_DRAG_ASSET_URLS_BY_TIER: 'returnDragAssetUrlsByTier',
    _NEKO_IDLE_CAT1_PLAYGROUND_AIR_ASSET_URL: 'playgroundAirAssetUrl',
    _NEKO_IDLE_CAT1_PLAY_ASSET_URL: 'playAssetUrl',
    _NEKO_IDLE_SLEEP_SOUND_BY_TIER: 'sleepSoundByTier',
    _NEKO_IDLE_RETURN_ASSET_VERSION: 'returnAssetVersion',
  };
  for (const [legacyName, prop] of Object.entries(aliasMap)) {
    if (!Object.prototype.hasOwnProperty.call(context, legacyName)) {
      Object.defineProperty(context, legacyName, {
        enumerable: true,
        configurable: true,
        get() {
          return context.avatarBaseState[prop];
        },
        set(val) {
          context.avatarBaseState[prop] = val;
        },
      });
    }
  }
}

function loadAvatarBasePartsIntoContext(context, partNames = BASE_LEGACY_PART_NAMES, options = {}) {
  if (!vm.isContext(context)) {
    vm.createContext(context);
  }
  const includeShared = options.includeShared !== false;
  if (includeShared && !context.__avatarBaseSharedLoaded) {
    for (const sharedPath of SHARED_SUPPORT_TS_PATHS) {
      const code = readAvatarPartSource(sharedPath, options);
      vm.runInContext(code, context, { filename: sharedPath });
    }
    vm.runInContext(
      "if (typeof avatarBaseState !== 'undefined') { this.avatarBaseState = avatarBaseState; }",
      context,
      { filename: 'avatar-base-state-bind.js' },
    );
    installLegacyStateAliases(context);
    context.__avatarBaseSharedLoaded = true;
  }
  const loadedParts = [];
  for (const part of partNames) {
    const rel = toLegacyRelPath(part);
    const code = readAvatarPartSource(rel, options);
    vm.runInContext(code, context, { filename: rel });
    loadedParts.push(path.posix.basename(rel));
  }
  if (options.init !== false) {
    bindAvatarCallbacks(context);
    const skipSet = new Set(Array.isArray(options.skipInit) ? options.skipInit : []);
    for (const baseName of loadedParts) {
      if (skipSet.has(baseName)) continue;
      const initFn = INIT_FN_BY_LEGACY_PART[baseName];
      if (initFn) initFn(context);
    }
  }
  return context;
}

module.exports = {
  PROJECT_ROOT,
  BASE_LEGACY_PART_NAMES,
  SHARED_SUPPORT_TS_PATHS,
  stripModuleSyntax,
  readAvatarPartSource,
  bindAvatarCallbacks,
  readAvatarBaseCombinedSource,
  extractFunctionSource,
  extractAvatarFunctions,
  installLegacyStateAliases,
  loadAvatarBasePartsIntoContext,
};
