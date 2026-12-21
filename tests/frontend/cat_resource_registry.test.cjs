const { expandInitDomains } = require('../support/shell-template.cjs');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const PROJECT_ROOT = path.resolve(__dirname, '..', '..');
const { readMigratedPartSource } = require(path.join(PROJECT_ROOT, 'static/app-part-test-utils.cjs'));
const {
  readAvatarPartSource,
  extractFunctionSource,
} = require('./_avatar_base_vm_helper.cjs');
const REGISTRY_LEGACY_PATH = 'static/avatar/avatar-ui-buttons/cat-resource-registry.js';
const readRegistrySource = () => readAvatarPartSource('cat-resource-registry.js', { repoRoot: PROJECT_ROOT });
const APPEARANCE_DIR = path.join(
  PROJECT_ROOT,
  'static/assets/cat-resources/appearance/dev_neko',
);
const ACTION_DIR = path.join(
  APPEARANCE_DIR,
  'action',
);
const RESOURCE_GROUPS = ['dev_neko', 'yui_neko'];
const REGISTRY_TEMPLATES = [
  'templates/index.html',
  'templates/chat.html',
  'templates/card_maker.html',
  'templates/character_card_manager.html',
  'templates/drawing_guess.html',
  'templates/live2d_parameter_editor.html',
  'templates/model_manager.html',
  'templates/soccer_demo.html',
];

const VISUAL_ACTION_ASSETS = Object.freeze([
  { actionId: 'cat1_happy', slot: 'action.cat1.happy', file: 'cat-idle-cat1-happy.webp', durationMs: 4040, bounds: [256, 256, 41, 23, 204, 247], metadata: {} },
  { actionId: 'cat1_touch', slot: 'action.cat1.touch', file: 'cat-idle-cat1-touch.webp', durationMs: 6040, bounds: [256, 256, 29, 0, 219, 256], metadata: {} },
  { actionId: 'cat1_cosplay_1', slot: 'action.cat1.cosplay_1', file: 'cat-idle-cat1-cos-1.webp', durationMs: 4040, bounds: [256, 256, 0, 1, 248, 256], metadata: {} },
  { actionId: 'cat1_change', slot: 'action.cat1.change', file: 'cat-idle-cat1-change.webp', durationMs: 6040, bounds: [256, 256, 16, 11, 251, 256], metadata: {} },
  { actionId: 'cat1_cosplay_2', slot: 'action.cat1.cosplay_2', file: 'cat-idle-cat1-cos-2.webp', durationMs: 6040, bounds: [256, 256, 41, 20, 205, 250], metadata: {} },
  { actionId: 'cat1_eat_2', slot: 'action.cat1.eat_2', file: 'cat-idle-cat1-eat-2.webp', durationMs: 5040, bounds: [256, 256, 13, 0, 201, 256], metadata: {} },
  { actionId: 'cat1_eat_3', slot: 'action.cat1.eat_3', file: 'cat-idle-cat1-eat-3.webp', durationMs: 4040, bounds: [256, 256, 26, 22, 232, 247], metadata: {} },
  { actionId: 'cat1_laugh', slot: 'action.cat1.laugh', file: 'cat-idle-cat1-laugh.webp', durationMs: 4040, bounds: [256, 256, 44, 22, 205, 251], metadata: {} },
  { actionId: 'cat1_lion_dance', slot: 'action.cat1.lion_dance', file: 'cat-idle-cat1-lion_dance.webp', durationMs: 4040, bounds: [256, 352, 37, 1, 219, 344], metadata: { artLayout: 'tall-bottom' } },
  { actionId: 'cat1_love_1', slot: 'action.cat1.love_1', file: 'cat-idle-cat1-love-1.webp', durationMs: 4040, bounds: [256, 256, 26, 24, 199, 249], metadata: {} },
  { actionId: 'cat1_mouse', slot: 'action.cat1.mouse', file: 'cat-idle-cat1-mouse.webp', durationMs: 5040, bounds: [448, 256, 2, 20, 426, 255], metadata: { wideArt: true, artLayout: 'wide-centered' } },
  { actionId: 'cat1_wave', slot: 'action.cat1.wave', file: 'cat-idle-cat1-wave.webp', durationMs: 4040, bounds: [256, 256, 39, 23, 200, 256], metadata: {} },
  { actionId: 'cat1_sad', slot: 'action.cat1.sad', file: 'cat-idle-cat1-sad-1.webp', durationMs: 4040, bounds: [256, 256, 42, 26, 218, 247], metadata: {} },
  { actionId: 'cat1_sad_2', slot: 'action.cat1.sad_2', file: 'cat-idle-cat1-sad-2.webp', durationMs: 6040, bounds: [256, 256, 45, 25, 211, 252], metadata: {} },
  { actionId: 'cat1_scared', slot: 'action.cat1.scared', file: 'cat-idle-cat1-scared.webp', durationMs: 4040, bounds: [256, 256, 13, 0, 218, 256], metadata: {} },
  { actionId: 'cat1_stroke', slot: 'action.cat1.stroke', file: 'cat-idle-cat1-stroke.webp', durationMs: 7980, bounds: [256, 256, 42, 6, 218, 247], metadata: {} },
  { actionId: 'cat1_wagging', slot: 'action.cat1.wagging', file: 'cat-idle-cat1-wagging.webp', durationMs: 4040, bounds: [256, 256, 0, 21, 201, 256], metadata: {} },
  { actionId: 'cat1_banana', slot: 'action.cat1.banana', file: 'cat-idle-cat1-banana.webp', durationMs: 5040, bounds: [448, 256, 86, 11, 369, 256], metadata: { wideArt: true, artLayout: 'wide-centered' } },
  { actionId: 'cat1_catnip_1', slot: 'action.cat1.catnip_1', file: 'cat-idle-cat1-catnip-1.webp', durationMs: 6040, bounds: [256, 256, 6, 16, 213, 247], metadata: {} },
  { actionId: 'cat1_catnip_2', slot: 'action.cat1.catnip_2', file: 'cat-idle-cat1-catnip-2.webp', durationMs: 6040, bounds: [256, 256, 33, 21, 200, 247], metadata: {} },
  { actionId: 'cat1_cry', slot: 'action.cat1.cry', file: 'cat-idle-cat1-sad-3.webp', durationMs: 5040, bounds: [256, 256, 28, 22, 228, 256], metadata: {} },
  { actionId: 'cat1_ninjutsu', slot: 'action.cat1.ninjutsu', file: 'cat-idle-cat1-ninjutsu.webp', durationMs: 6040, bounds: [448, 256, 0, 0, 447, 253], metadata: { wideArt: true, artLayout: 'wide-centered' } },
  { actionId: 'cat1_wag_1', slot: 'action.cat1.wag_1', file: 'cat-idle-cat1-wag-1.webp', durationMs: 5040, bounds: [256, 256, 31, 21, 197, 256], metadata: {} },
  { actionId: 'cat1_wag_2', slot: 'action.cat1.wag_2', file: 'cat-idle-cat1-wag-2.webp', durationMs: 5040, bounds: [256, 256, 11, 22, 197, 256], metadata: {} },
  { actionId: 'cat2_back1_1', slot: 'action.cat2.back1_1', file: 'cat-idle-cat2-back1-1.webp', durationMs: 4040, bounds: [320, 256, 20, 7, 319, 248], metadata: { wideArt: true, artLayout: 'wide-125-centered' } },
  { actionId: 'cat2_turn_1', slot: 'action.cat2.turn_1', file: 'cat-idle-cat2-turn-1.webp', durationMs: 5040, bounds: [448, 256, 100, 53, 354, 225], metadata: { wideArt: true, artLayout: 'wide-centered' } },
  { actionId: 'cat3_turn_2', slot: 'action.cat3.turn_2', file: 'cat-idle-cat3-turn-2.webp', durationMs: 5930, bounds: [256, 256, 6, 49, 251, 234], metadata: {} },
  { actionId: 'cat3_back1_1', slot: 'action.cat3.back1_1', file: 'cat-idle-cat3-back1-1.webp', durationMs: 5040, bounds: [256, 256, 29, 2, 251, 250], metadata: {} },
  { actionId: 'cat3_back1_2', slot: 'action.cat3.back1_2', file: 'cat-idle-cat3-back1-2.webp', durationMs: 5390, bounds: [256, 256, 28, 22, 243, 250], metadata: {} },
]);

function loadRegistry(source = readRegistrySource(), overrides = {}, group = 'dev_neko') {
  const window = { __nekoCatResourceGroup: group };
  const ctx = { window, ...overrides };
  vm.runInNewContext(source, ctx, {
    filename: REGISTRY_LEGACY_PATH,
  });
  if (!window.NekoCatResourceRegistry && typeof ctx.createNekoCatResourceRegistry === 'function') {
    window.NekoCatResourceRegistry = ctx.createNekoCatResourceRegistry(window);
  }
  return window.NekoCatResourceRegistry;
}

test('happy is the default for every tier and missing variants keep the selected asset', () => {
  const source = readRegistrySource();
  const registry = loadRegistry(source);
  assert.equal(registry.defaultCatState, 'happy');
  assert.deepEqual(Object.keys(registry.stateAppearances), ['happy', 'angry', 'sad']);
  const overrides = {
    'sad.cat1.idle': 'idle.cat1.sad',
    'sad.cat1.hover': 'click.cat1.sad',
    'angry.cat1.idle': 'idle.cat1.angry',
    'angry.cat1.hover': 'click.cat1.angry',
  };
  for (const group of RESOURCE_GROUPS) {
    const current = loadRegistry(source, {}, group);
    for (const state of Object.keys(current.stateAppearances)) {
      for (const tier of ['cat1', 'cat2', 'cat3']) {
        for (const pose of ['idle', 'hover']) {
          const slot = overrides[[state, tier, pose].join('.')];
          const resolve = reg => reg.resolveStateAppearanceUrl(state, tier, pose, () => '/selected');
          if (!slot) {
            assert.equal(resolve(current), '/selected');
            continue;
          }
          const url = current.getAppearance(slot).url;
          assert.equal(resolve(current), url);
          const base = current.getAppearance(pose === 'idle' ? 'idle.cat1' : 'click.cat1').url;
          assert.equal(current.getStatePoseBaseUrl(url + '?v=123'), base);
          const missing = registryWithEmptySlot(slot, group);
          assert.equal(missing.getAppearance(slot).groupId, group);
          assert.equal(missing.getAppearance(slot).available, false);
          assert.equal(resolve(missing), '/selected');
        }
      }
    }
    assert.match(current.getAppearance('click.cat1.angry').url, /click\/cat-idle-cat1-click-angry\.webp$/);
    const hiss = current.getAppearance('action.cat1.hiss').url;
    assert.match(hiss, /action\/cat-idle-cat1-hiss\.webp$/);
    assert.equal(current.getAppearanceDurationMs(hiss), 6750);
    assert.deepEqual({ ...current.getAppearanceVisibleInsets(hiss) }, expectedInsets([256, 256, 2, 16, 222, 247]));
    const idle = current.getAppearance('idle.cat1').url;
    assert.equal(current.getAppearanceFrameBottom(hiss + '?v=1'), 1 - current.getAppearanceVisibleInsets(idle).bottom);
    assert.equal(current.getAppearanceFrameBottom(current.getAppearance('click.cat1.angry').url), null);
    assert.match(current.getAppearance('movement.cat1.stretch').url, /movement\/cat-idle-cat4-2\.gif$/);
  }
});

function parseAnimatedWebpDurationMs(buffer) {
  assert.equal(buffer.subarray(0, 4).toString('ascii'), 'RIFF');
  assert.equal(buffer.subarray(8, 12).toString('ascii'), 'WEBP');
  let offset = 12;
  let durationMs = 0;
  let frameCount = 0;
  while (offset + 8 <= buffer.length) {
    const tag = buffer.subarray(offset, offset + 4).toString('ascii');
    const size = buffer.readUInt32LE(offset + 4);
    const payload = offset + 8;
    if (tag === 'ANMF') {
      durationMs += buffer.readUIntLE(payload + 12, 3);
      frameCount += 1;
    }
    offset = payload + size + (size & 1);
  }
  assert.ok(frameCount > 0, 'animated WebP must contain ANMF frames');
  return durationMs;
}

function expectedInsets(bounds, layout = 'normal') {
  const [width, height, left, top, right, bottom] = bounds;
  const boxWidth = layout === 'wide-centered' ? 1.75 : (layout === 'wide-125-centered' ? 1.25 : 1);
  const boxHeight = layout === 'tall-bottom' ? 1.375 : 1;
  const scale = Math.min(boxWidth / width, boxHeight / height);
  const x = (1 - width * scale) / 2;
  const y = layout === 'tall-bottom' ? 1 - height * scale : (1 - height * scale) / 2;
  return {
    left: x + left * scale,
    top: y + top * scale,
    right: 1 - (x + right * scale),
    bottom: 1 - (y + bottom * scale),
  };
}

function textFilesUnder(directory) {
  const extensions = new Set(['.css', '.html', '.js', '.json', '.md']);
  return fs.readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const target = path.join(directory, entry.name);
    if (entry.isDirectory()) return textFilesUnder(target);
    return entry.isFile() && extensions.has(path.extname(entry.name)) ? [target] : [];
  });
}

// Slot ids the registry source declares for one group block, so extra registry
// slots that the manifest does not describe are caught too.
function registrySlotIds(blockStart, blockEnd, groupId) {
  const source = readMigratedPartSource(REGISTRY_LEGACY_PATH, { repoRoot: PROJECT_ROOT });
  const start = source.indexOf(blockStart);
  const end = source.indexOf(blockEnd, start);
  assert.ok(start >= 0 && end > start, `registry block ${blockStart}`);
  const groupStart = source.indexOf(`        ${groupId}: {`, start);
  assert.ok(groupStart >= start && groupStart < end, `registry group ${groupId}`);
  const groupEnd = Math.min(
    ...['\n        },', '\n        }\n'].map((marker) => {
      const index = source.indexOf(marker, groupStart);
      return index >= 0 && index <= end ? index : Number.POSITIVE_INFINITY;
    }),
  );
  assert.ok(groupEnd > groupStart && groupEnd <= end, `registry group end ${groupId}`);
  return [...source.slice(groupStart, groupEnd).matchAll(/^\s*'([a-z0-9_.]+)':/gm)].map((match) => match[1]).sort();
}

function assertManifestMatchesRegistry(manifest, readSlot, registrySlots, groupId) {
  assert.equal(manifest.group_id, groupId);
  assert.deepEqual(Object.keys(manifest.slots).sort(), registrySlots, `${manifest.kind} slot sets differ`);
  for (const [slot, entry] of Object.entries(manifest.slots)) {
    const expectedUrls = entry.resources.map((resource) => resource.path);
    const actual = readSlot(slot, { random: false });
    assert.equal(actual.available, true, `${manifest.kind}:${slot} should be available`);
    assert.equal(actual.groupId, groupId, `${manifest.kind}:${slot} group`);
    assert.deepEqual(Array.from(actual.urls), expectedUrls, `${manifest.kind}:${slot} paths`);
    assert.deepEqual({ ...actual.metadata }, entry.metadata || {}, `${manifest.kind}:${slot} metadata`);
    for (const resource of entry.resources) {
      assert.equal(
        fs.existsSync(path.join(PROJECT_ROOT, resource.path.slice(1))),
        true,
        `${manifest.kind}:${slot} missing ${resource.path}`,
      );
      assert.equal(
        fs.existsSync(path.join(PROJECT_ROOT, 'static/assets/neko-idle', path.basename(resource.path))),
        false,
        `${manifest.kind}:${slot} still ships a copy in the retired media location`,
      );
    }
  }
}

test('static cat manifests and registry stay slot-compatible', () => {
  for (const groupId of RESOURCE_GROUPS) {
    const registry = loadRegistry(undefined, {}, groupId);
    const appearance = JSON.parse(fs.readFileSync(
      path.join(PROJECT_ROOT, `static/assets/cat-resources/appearance/${groupId}/manifest.json`),
      'utf8',
    ));
    const voice = JSON.parse(fs.readFileSync(
      path.join(PROJECT_ROOT, `static/assets/cat-resources/voice/${groupId}/manifest.json`),
      'utf8',
    ));

    assert.equal(registry.selectedAppearanceGroupId, groupId);
    assert.equal(registry.selectedVoiceGroupId, groupId);
    assertManifestMatchesRegistry(appearance, registry.getAppearance,
      registrySlotIds('const appearanceGroups', 'const voiceGroups', groupId), groupId);
    assertManifestMatchesRegistry(voice, registry.getVoice,
      registrySlotIds('const voiceGroups', 'const actionDependencies', groupId), groupId);
  }

  const registry = loadRegistry();

  assert.equal(registry.getAppearance('action.cat1.play_yarn', { random: false }).metadata.wideArt, true);
  for (const actionId of [
    'cat1_social_ping',
    'cat1_eat_snack',
    'cat1_small_move',
    'cat1_play_yarn',
    'cat1_idle_random',
    'cat2_idle_random',
    'cat3_idle_random',
    'cat1_hiss',
    'cat2_nap_feedback',
    'cat3_sleep_feedback',
    'cat1_hiss_stretch',
    ...VISUAL_ACTION_ASSETS.map((entry) => entry.actionId),
  ]) {
    assert.equal(registry.getActionCapabilities(actionId).available, true, actionId);
  }
  const unknownAction = registry.getActionCapabilities('missing-action');
  assert.equal(unknownAction.available, false);
  assert.equal(unknownAction.reason, 'unknown_action');
});

test('every animation in the action directory is registered exactly once', () => {
  const actionFiles = fs.readdirSync(ACTION_DIR)
    .filter((name) => name.endsWith('.gif') || name.endsWith('.webp'))
    .sort();
  const manifest = JSON.parse(fs.readFileSync(path.join(
    PROJECT_ROOT,
    'static/assets/cat-resources/appearance/dev_neko/manifest.json',
  ), 'utf8'));
  const registeredActionFiles = Object.values(manifest.slots)
    .flatMap((entry) => entry.resources)
    .map((resource) => resource.path)
    .filter((resourcePath) => resourcePath.includes('/appearance/dev_neko/action/'))
    .map((resourcePath) => path.basename(resourcePath))
    .sort();

  assert.equal(actionFiles.length, 33, 'audited action directory size');
  assert.deepEqual(registeredActionFiles, actionFiles, 'no action asset may remain outside the manifest');
  assert.equal(new Set(registeredActionFiles).size, registeredActionFiles.length,
    'one action file must not be assigned to multiple slots');
  assert.equal(fs.existsSync(path.join(ACTION_DIR, 'cat-idle-cat1-cos1.gif')), false,
    'retired cosplay filename is removed');
  assert.equal(fs.existsSync(path.join(ACTION_DIR, 'cat-idle-cat1-cos-1.webp')), true,
    'renamed cosplay filename exists');
  assert.equal(
    manifest.slots['action.cat1.cosplay_1'].resources[0].path.endsWith('/cat-idle-cat1-cos-1.webp'),
    true,
  );
  for (const root of [path.join(PROJECT_ROOT, 'static'), path.join(PROJECT_ROOT, 'docs/design')]) {
    for (const filename of textFilesUnder(root)) {
      assert.doesNotMatch(
        fs.readFileSync(filename, 'utf8'),
        /cat-idle-cat1-cos1\.gif/,
        `${path.relative(PROJECT_ROOT, filename)} has no retired cosplay filename`,
      );
    }
  }
});

test('preload resource group takes precedence over stale session storage', () => {
  const source = readRegistrySource();
  const window = {
    __nekoCatResourceGroup: 'yui_neko',
    sessionStorage: { getItem: () => 'dev_neko' },
  };
  const ctx = { window };
  vm.runInNewContext(source, ctx, { filename: REGISTRY_LEGACY_PATH });
  if (!window.NekoCatResourceRegistry && typeof ctx.createNekoCatResourceRegistry === 'function') {
    window.NekoCatResourceRegistry = ctx.createNekoCatResourceRegistry(window);
  }
  assert.equal(window.NekoCatResourceRegistry.selectedAppearanceGroupId, 'yui_neko');
  assert.equal(window.NekoCatResourceRegistry.selectedVoiceGroupId, 'yui_neko');
});

test('both resource groups provide stable mirrored collision bounds for every appearance asset', () => {
  for (const groupId of RESOURCE_GROUPS) {
    const registry = loadRegistry(undefined, {}, groupId);
    const manifest = JSON.parse(fs.readFileSync(
      path.join(PROJECT_ROOT, `static/assets/cat-resources/appearance/${groupId}/manifest.json`), 'utf8'));
    for (const entry of Object.values(manifest.slots)) {
      for (const { path: url } of entry.resources) {
        const hull = registry.getAppearanceVisibleInsets(url);
        assert.ok(hull, url);
        const mirrored = registry.getAppearanceVisibleInsets(url, { facingRight: true });
        assert.equal(mirrored.left, hull.right);
        assert.equal(mirrored.right, hull.left);
        assert.equal(mirrored.top, hull.top);
        assert.equal(mirrored.bottom, hull.bottom);
        assert.equal(registry.getAppearanceVisibleInsets(`https://localhost${url}?v=1`), hull);
      }
    }
    assert.equal(registry.getAppearanceVisibleInsets('blob:unknown'), null);
  }
});

test('every visual-only action keeps its audited one-cycle duration, layout and visible hull', () => {
  const registry = loadRegistry();
  for (const entry of VISUAL_ACTION_ASSETS) {
    const resource = registry.getAppearance(entry.slot, { random: false });
    assert.equal(resource.available, true, entry.slot);
    assert.equal(path.basename(resource.url.split('?')[0]), entry.file, entry.slot);
    assert.deepEqual({ ...resource.metadata }, entry.metadata, `${entry.slot} layout metadata`);
    assert.equal(registry.getAppearanceDurationMs(resource.url), entry.durationMs,
      `${entry.slot} registered one-cycle duration`);
    const layout = entry.metadata.artLayout || 'normal';
    const normal = expectedInsets(entry.bounds, layout);
    assert.deepEqual({ ...registry.getAppearanceVisibleInsets(resource.url) }, normal,
      `${entry.slot} audited visible hull`);
    assert.deepEqual({ ...registry.getAppearanceVisibleInsets(resource.url, { facingRight: true }) }, {
      ...normal,
      left: normal.right,
      right: normal.left,
    }, `${entry.slot} mirrored visible hull`);
  }
});

test('every animated WebP appearance has its exact one-cycle duration registered', () => {
  const registry = loadRegistry();
  const files = fs.readdirSync(APPEARANCE_DIR, { recursive: true, withFileTypes: true })
    .filter((entry) => entry.isFile() && entry.name.endsWith('.webp'))
    .map((entry) => path.join(entry.parentPath, entry.name));
  assert.equal(files.length, 48);
  for (const filename of files) {
    const relative = path.relative(APPEARANCE_DIR, filename).split(path.sep).join('/');
    const url = `/static/assets/cat-resources/appearance/dev_neko/${relative}`;
    assert.equal(
      registry.getAppearanceDurationMs(url),
      parseAnimatedWebpDurationMs(fs.readFileSync(filename)),
      `${relative} registered duration`,
    );
  }
});

test('compact mirror messages carry wide-art metadata from the active registry', () => {
  const coreSource = readAvatarPartSource('core.js', { repoRoot: PROJECT_ROOT });
  const dragSource = readAvatarPartSource('idle-drag-and-subactions.js', { repoRoot: PROJECT_ROOT });
  const mirrorSource = readMigratedPartSource(
    'static/app/app-react-chat-window/bootstrap-state-and-geometry.js',
    { repoRoot: PROJECT_ROOT },
  );
  assert.match(coreSource, /function _isNekoCatAppearanceWideArtUrl\(\s*slot\s*,\s*assetUrl\s*\)/);
  assert.match(dragSource, /const assetUrl = options\.assetUrl \|\| currentArtUrl \|\| _getNekoIdleReturnAssetUrl\(_NEKO_IDLE_TIER_CAT1\)/);
  assert.match(dragSource, /const artLayout = requestedArtLayout === ['"]wide-centered['"] \|\| requestedArtLayout === ['"]tall-bottom['"]/);
  assert.match(dragSource, /artLayout,/);
  assert.match(dragSource, /wideArt:\s*artLayout === ['"]wide-centered['"] \|\|/);
  assert.match(mirrorSource, /(?:detail && )?detail\.wideArt === true/);
  assert.match(mirrorSource, /data-neko-cat1-art-layout/);
});

function createCompactMirrorProducer(registry, idleUrl) {
  const coreSource = readAvatarPartSource('core.js', { repoRoot: PROJECT_ROOT });
  const wideArtHelperSource = extractFunctionSource(coreSource, '_isNekoCatAppearanceWideArtUrl');
  const source = readAvatarPartSource('idle-drag-and-subactions.js', { repoRoot: PROJECT_ROOT });
  const start = source.indexOf('function _getNekoIdleScreenRectFromCompactSurfaceRect(');
  const end = source.indexOf('function _deactivateNekoIdleCat1CompactMirrors(', start);
  assert.ok(start >= 0 && end > start, 'missing compact mirror producer');
  const events = [];
  const window = {
    dispatchEvent(event) {
      events.push(event.detail);
      return true;
    },
    appInterpage: null,
  };
  const context = vm.createContext({
    _NEKO_CAT_RESOURCE_REGISTRY: registry,
    getCatResourceRegistry: () => registry,
    _NEKO_IDLE_TIER_CAT1: 'cat1',
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_OVERLAP_PX: 28,
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_SIDE_PADDING_PX: 12,
    _getNekoIdleReturnAssetUrl: () => idleUrl,
    _normalizeNekoIdleScreenRect: (rect) => rect,
    _getNekoDesktopVirtualViewportOrigin: () => ({ x: 0, y: 0 }),
    _getNekoDesktopVirtualElementRect: () => ({ width: 80, height: 80 }),
    _getNekoIdleCurrentCharacterName: () => '',
    clearTimeout: () => {},
    setTimeout: () => 1,
    CustomEvent: function CustomEvent(type, init) {
      this.type = type;
      this.detail = init.detail;
    },
    Date,
    console,
    window,
  });
  vm.runInContext(
    `${wideArtHelperSource}\n${source.slice(start, end)}\nthis.producer = _setNekoIdleCat1CompactMirrorActive;`,
    context,
  );
  const producer = context.producer;
  const makeContainer = () => ({
    id: 'cat1',
    classList: { add() {}, remove() {} },
  });
  return {
    events,
    producer,
    makeContainer,
  };
}

test('compact mirror producer marks only the actual wide-art asset', () => {
  const playYarnUrl = '/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat-play-1.webp';
  const idleUrl = '/static/assets/cat-resources/appearance/dev_neko/idle/cat-idle-cat1.webp';
  const producer = createCompactMirrorProducer({
    getAppearance(slot) {
      if (slot === 'action.cat1.play_yarn') {
        return { available: true, urls: [playYarnUrl], metadata: { wideArt: true } };
      }
      return { available: true, urls: [idleUrl], metadata: {} };
    },
  }, idleUrl);

  assert.equal(producer.producer(null, producer.makeContainer(), true, {
    surfaceRect: { left: 0, top: 0, width: 100, height: 100 },
    assetUrl: playYarnUrl,
  }), true);
  assert.equal(producer.events.at(-1).wideArt, true);
  assert.equal(producer.events.at(-1).artLayout, '');

  assert.equal(producer.producer(null, producer.makeContainer(), true, {
    surfaceRect: { left: 0, top: 0, width: 100, height: 100 },
    assetUrl: '/cat-idle-cat1-mouse.webp',
    artLayout: 'wide-centered',
  }), true);
  assert.equal(producer.events.at(-1).wideArt, true);
  assert.equal(producer.events.at(-1).artLayout, 'wide-centered');

  assert.equal(producer.producer(null, producer.makeContainer(), true, {
    surfaceRect: { left: 0, top: 0, width: 100, height: 100 },
    assetUrl: '/cat-idle-cat1-lion_dance.webp',
    artLayout: 'tall-bottom',
  }), true);
  assert.equal(producer.events.at(-1).wideArt, false);
  assert.equal(producer.events.at(-1).artLayout, 'tall-bottom');

  assert.equal(producer.producer(null, producer.makeContainer(), true, {
    surfaceRect: { left: 0, top: 0, width: 100, height: 100 },
    assetUrl: idleUrl,
  }), true);
  assert.equal(producer.events.at(-1).wideArt, false);
  assert.equal(producer.events.at(-1).artLayout, '');
});


test('every registered action exposes the design dependency matrix', () => {
  const registry = loadRegistry();
  const expected = {
    cat1_social_ping: { appearance: [], voice: ['cat1.ambient'] },
    cat1_eat_snack: {
      appearance: ['action.cat1.eat', 'action.cat1.eat_2', 'action.cat1.eat_3'],
      voice: ['cat1.eat'],
    },
    cat1_small_move: { appearance: ['movement.cat1.walking'], voice: [] },
    cat1_play_yarn: { appearance: ['action.cat1.play_yarn'], voice: ['cat1.play_yarn'] },
    cat1_idle_random: {
      appearance: [
        'action.cat1.happy',
        'action.cat1.touch',
        'action.cat1.laugh',
        'action.cat1.love_1',
        'action.cat1.wagging',
        'action.cat1.banana',
        'action.cat1.ninjutsu',
        'action.cat1.oiia',
      ],
      voice: ['cat1.oiia'],
    },
    cat2_idle_random: { appearance: ['action.cat2.back1_1', 'action.cat2.turn_1'], voice: [] },
    cat3_idle_random: { appearance: ['action.cat3.turn_2', 'action.cat3.back1_1', 'action.cat3.back1_2'], voice: [] },
    cat2_nap_feedback: { appearance: ['idle.cat2'], voice: ['cat2.sleep'] },
    cat3_sleep_feedback: { appearance: ['idle.cat3'], voice: ['cat3.sleep'] },
    cat1_hiss: { appearance: ['action.cat1.hiss'], voice: ['cat1.hiss'] },
    cat1_hiss_stretch: { appearance: ['movement.cat1.stretch'], voice: ['cat1.hiss'] },
    cat1_oiia: { appearance: ['action.cat1.oiia'], voice: ['cat1.oiia'] },
  };
  for (const entry of VISUAL_ACTION_ASSETS) {
    expected[entry.actionId] = { appearance: [entry.slot], voice: [] };
  }

  for (const [actionId, dependencies] of Object.entries(expected)) {
    const capability = registry.getActionCapabilities(actionId);
    assert.equal(capability.available, true, actionId);
    assert.deepEqual(Array.from(capability.appearance, (entry) => entry.groupId), dependencies.appearance.map(() => 'dev_neko'), actionId);
    assert.deepEqual(Array.from(capability.voice, (entry) => entry.groupId), dependencies.voice.map(() => 'dev_neko'), actionId);
    assert.deepEqual(
      Array.from(capability.appearance, (entry) => Array.from(entry.urls)),
      dependencies.appearance.map((slot) => Array.from(registry.getAppearance(slot, { random: false }).urls)),
      actionId,
    );
    assert.deepEqual(
      Array.from(capability.voice, (entry) => Array.from(entry.urls)),
      dependencies.voice.map((slot) => Array.from(registry.getVoice(slot, { random: false }).urls)),
      actionId,
    );
  }
});

test('capability reads do not consume the random selection pool', () => {
  let randomCalls = 0;
  const registry = loadRegistry(undefined, {
    Math: {
      floor: Math.floor,
      min: Math.min,
      random() {
        randomCalls += 1;
        return 0;
      },
    },
  });

  registry.getActionCapabilities('cat1_play_yarn');
  assert.equal(randomCalls, 0);
  registry.getAppearance('drag.cat1');
  assert.equal(randomCalls, 1);
});

function registryWithEmptySlot(slot, group = 'dev_neko') {
  const source = readRegistrySource();
  const markerMatch = source.match(/const actionDependencies\s*=\s*\{/);
  assert.ok(markerMatch, 'missing actionDependencies block');
  // Clear only the requested group before the registry derives pose fallbacks.
  const updated = source.replace(markerMatch[0], `
    const target = [appearanceGroups, voiceGroups]
      .map(groups => groups[window.__nekoCatResourceGroup])
      .find(slots => Object.hasOwn(slots, ${JSON.stringify(slot)}));
    target[${JSON.stringify(slot)}] = [];
    ${markerMatch[0]}`);
  return loadRegistry(updated, {}, group);
}

test('missing action resources are rejected with a stable dependency reason', () => {
  const cases = [
    ['cat1_social_ping', 'cat1.ambient', 'voice_unavailable'],
    ['cat1_eat_snack', 'action.cat1.eat', 'appearance_unavailable'],
    ['cat1_eat_snack', 'action.cat1.eat_2', 'appearance_unavailable'],
    ['cat1_eat_snack', 'action.cat1.eat_3', 'appearance_unavailable'],
    ['cat1_small_move', 'movement.cat1.walking', 'appearance_unavailable'],
    ['cat1_play_yarn', 'action.cat1.play_yarn', 'appearance_unavailable'],
    ['cat1_idle_random', 'action.cat1.happy', 'appearance_unavailable'],
    ['cat1_idle_random', 'action.cat1.touch', 'appearance_unavailable'],
    ['cat1_idle_random', 'action.cat1.laugh', 'appearance_unavailable'],
    ['cat1_idle_random', 'action.cat1.love_1', 'appearance_unavailable'],
    ['cat1_idle_random', 'action.cat1.wagging', 'appearance_unavailable'],
    ['cat1_idle_random', 'action.cat1.banana', 'appearance_unavailable'],
    ['cat1_idle_random', 'action.cat1.ninjutsu', 'appearance_unavailable'],
    ['cat1_idle_random', 'action.cat1.oiia', 'appearance_unavailable'],
    ['cat1_idle_random', 'cat1.oiia', 'voice_unavailable'],
    ['cat2_idle_random', 'action.cat2.turn_1', 'appearance_unavailable'],
    ['cat2_idle_random', 'action.cat2.back1_1', 'appearance_unavailable'],
    ['cat3_idle_random', 'action.cat3.turn_2', 'appearance_unavailable'],
    ['cat3_idle_random', 'action.cat3.back1_1', 'appearance_unavailable'],
    ['cat3_idle_random', 'action.cat3.back1_2', 'appearance_unavailable'],
    ['cat2_nap_feedback', 'idle.cat2', 'appearance_unavailable'],
    ['cat3_sleep_feedback', 'cat3.sleep', 'voice_unavailable'],
    ['cat1_hiss', 'action.cat1.hiss', 'appearance_unavailable'],
    ['cat1_hiss', 'cat1.hiss', 'voice_unavailable'],
    ['cat1_hiss_stretch', 'cat1.hiss', 'voice_unavailable'],
    ['cat1_oiia', 'action.cat1.oiia', 'appearance_unavailable'],
    ['cat1_oiia', 'cat1.oiia', 'voice_unavailable'],
    ...VISUAL_ACTION_ASSETS.map((entry) => [entry.actionId, entry.slot, 'appearance_unavailable']),
  ];

  for (const [actionId, missingSlot, reason] of cases) {
    const decision = registryWithEmptySlot(missingSlot).getActionCapabilities(actionId);
    assert.equal(decision.available, false, actionId);
    assert.equal(decision.reason, reason, actionId);
  }
  assert.equal(
    registryWithEmptySlot('action.cat1.mouse').getActionCapabilities('cat1_idle_random').available,
    true,
    'the toy mouse asset is independent of the idle random pool',
  );
});

test('unknown slots return an explicit unavailable result without throwing', () => {
  const registry = loadRegistry();
  for (const readSlot of [registry.getAppearance, registry.getVoice]) {
    const result = readSlot('missing.slot', { random: false });
    assert.equal(result.available, false);
    assert.equal(result.url, null);
    assert.deepEqual(Array.from(result.urls), []);
    assert.equal(result.groupId, 'dev_neko');
    assert.deepEqual({ ...result.metadata }, {});
  }
});

test('missing optional hover art preserves the cat and does not pause or cancel movement', () => {
  const registry = registryWithEmptySlot('click.cat1');
  assert.equal(registry.getActionCapabilities('cat1_social_ping').available, true);
  const source = readAvatarPartSource('idle-journey-and-presentation.js', { repoRoot: PROJECT_ROOT });
  const start = source.indexOf('function _playNekoIdleHoverArt(');
  const end = source.indexOf('function _finishNekoIdleHoverArtAfterPlayback(', start);
  const profile = { walkingSubstate: 'walking', assets: { interactive: () => '' } };
  const state = { profile, substate: 'idle', targetKind: 'compact-top-edge' };
  const art = {
    src: 'idle.gif',
    getAttribute: (name) => name === 'src' ? art.src : '',
  };
  let effects = 0;
  const context = vm.createContext({
    _NEKO_IDLE_TIER_NONE: 'none',
    _normalizeNekoIdleReturnTier: (tier) => tier,
    _getNekoIdleReturnButtonFromArt: () => ({ __nekoIdleCat1Journey: state }),
    _isNekoIdleReturnDragActionActive: () => false,
    _isNekoIdleCat1IndependentActionActive: () => false,
    _getNekoIdleReturnSubactionProfile: () => profile,
    _getNekoIdleReturnClickAssetUrl: () => registry.getAppearance('click.cat1').url || '',
    _cleanupNekoIdleArtTransition: () => {},
    _cancelNekoIdleCat1PairMove: () => { effects += 1; },
    _pauseNekoIdleCat1Journey: () => { effects += 1; },
    _clearNekoIdleHoverPlayback: () => {},
    _clearNekoIdleGifPlaybackSource: () => {},
    _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForArt: () => {},
  });
  vm.runInContext(source.slice(start, end), context);
  context._playNekoIdleHoverArt(art, 'cat1');
  state.substate = 'walking';
  context._playNekoIdleHoverArt(art, 'cat1');
  assert.equal(art.src, 'idle.gif');
  assert.equal(art.__nekoIdleHoverSrc, undefined);
  assert.equal(effects, 0);
});

test('return transition restarts canonical cat animations and preserves their version', () => {
  const { readMigratedPartSource } = require(path.join(PROJECT_ROOT, 'static/app-part-test-utils.cjs'));
  const source = readMigratedPartSource('static/app/app-ui/return-transitions.js', {
    repoRoot: PROJECT_ROOT,
    transpile: true,
  });
  const start = source.indexOf('function buildNekoModelCatRevealPlaybackUrl(');
  const end = source.indexOf('rt.restartNekoModelCatRevealArt =', start);
  assert.ok(start >= 0 && end > start);
  const context = vm.createContext({ URL, window: { location: { href: 'http://localhost/' } } });
  vm.runInContext(source.slice(start, end), context);
  const registry = loadRegistry();
  for (const slot of ['idle.cat1', 'idle.cat2', 'idle.cat3']) {
    const src = registry.getAppearance(slot, { random: false }).url;
    const result = new URL(context.buildNekoModelCatRevealPlaybackUrl(`${src}?v=123`, 42));
    assert.equal(result.pathname, src);
    assert.equal(result.searchParams.get('v'), '123');
    assert.equal(result.searchParams.get('reveal'), '42');
  }
  assert.equal(context.buildNekoModelCatRevealPlaybackUrl('/user_pngtuber/custom.gif', 42),
    '/user_pngtuber/custom.gif');
});

test('return transition reuses a few reveal URLs and never one another return art shows', () => {
  const { readMigratedPartSource } = require(path.join(PROJECT_ROOT, 'static/app-part-test-utils.cjs'));
  const source = readMigratedPartSource('static/app/app-ui/return-transitions.js', {
    repoRoot: PROJECT_ROOT,
    transpile: true,
  });
  const start = source.indexOf('function buildNekoModelCatRevealPlaybackUrl(');
  const end = source.indexOf('rt.restartNekoModelCatRevealArt =', start);
  const arts = [];
  const makeArt = (src) => {
    const art = { attrs: { src }, getAttribute(name) { return this.attrs[name] ?? null; } };
    arts.push(art);
    return art;
  };
  const context = vm.createContext({
    URL,
    window: { location: { href: 'http://localhost/' } },
    document: { querySelectorAll: () => arts },
  });
  vm.runInContext(source.slice(start, end), context);
  const src = loadRegistry().getAppearance('idle.cat1', { random: false }).url;
  const tokenOf = (value) => new URL(value, 'http://localhost/').searchParams.get('reveal');

  // A single return button alternates between two cacheable URLs.
  const active = makeArt(`${src}?v=123`);
  const seen = new Set();
  for (let i = 0; i < 6; i += 1) {
    const current = active.attrs.src;
    const next = context.nextNekoModelCatRevealPlaybackUrl(current);
    assert.notEqual(next, current, 'each reveal must change the URL to restart playback');
    assert.equal(new URL(next).searchParams.get('v'), '123');
    seen.add(next);
    active.attrs.src = next;
  }
  assert.equal(seen.size, 2);

  // A hidden return button of another model still shows reveal=2 while the
  // active one shows reveal=1: neither may be reused, or the two images would
  // share one animation timeline.
  active.attrs.src = `${src}?v=123&reveal=1`;
  makeArt(`${src}?v=123&reveal=2`);
  assert.equal(tokenOf(context.nextNekoModelCatRevealPlaybackUrl(active.attrs.src)), '3');

  // Non cat-resource art is left as is (restarted in place).
  assert.equal(context.nextNekoModelCatRevealPlaybackUrl('/user_pngtuber/custom.gif'),
    '/user_pngtuber/custom.gif');
});

test('return button art retries a failed load of the same source, then gives up', () => {
  const source = readAvatarPartSource('methods-return.js', { repoRoot: PROJECT_ROOT });
  const start = source.indexOf('const _NEKO_IDLE_RETURN_ART_RETRY_DELAYS_MS');
  const end = source.indexOf('function initMethodsReturn(', start);
  assert.ok(start >= 0 && end > start);
  let timers = [];
  let nextTimerId = 0;
  const warnings = [];
  const context = vm.createContext({
    Object,
    console: { warn: (...args) => warnings.push(args) },
    setTimeout: (fn, ms) => { nextTimerId += 1; timers.push({ id: nextTimerId, fn, ms }); return nextTimerId; },
    clearTimeout: (id) => { timers = timers.filter((timer) => timer.id !== id); },
  });
  context.window = { NekoCatResourceRegistry: loadRegistry() };
  context._setNekoIdleHoverSource = (art, src) => { art.src = art.__nekoIdleHoverSrc = src; };
  context._getNekoIdleReturnAssetVersionSuffix = () => '?v=1';
  vm.runInContext(`${source.slice(start, end)};this.install = _installNekoIdleReturnArtLoadRetry;`, context);

  const listeners = {};
  const assigned = [];
  const art = {
    attrs: { src: 'cat.webp' },
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    getAttribute(name) { return this.attrs[name] ?? null; },
    removeAttribute(name) { delete this.attrs[name]; },
    set src(value) { this.attrs.src = value; assigned.push(value); },
  };
  const fire = (type) => listeners[type].forEach((fn) => fn());
  context.install(art);
  context.install(art);
  assert.equal(listeners.error.length, 1, 'installing twice must not double the listeners');

  for (let i = 0; i < 3; i += 1) {
    fire('error');
    timers.shift().fn();
  }
  assert.deepEqual(assigned, ['cat.webp', 'cat.webp', 'cat.webp']);
  fire('error');
  assert.equal(timers.length, 0, 'gives up after the retry budget');

  // A successful load resets the budget.
  fire('load');
  fire('error');
  assert.equal(timers.length, 1);

  // The same source was re-assigned elsewhere and loaded while the retry was
  // queued: the retry must not reload (and restart) the healthy image.
  fire('load');
  assert.equal(timers.length, 0, 'a successful load cancels the queued retry');
  assert.equal(assigned.length, 3);
  fire('error');
  assert.equal(timers.length, 1);

  // Something else changed the source meanwhile: leave it alone.
  art.attrs.src = 'drag.webp';
  timers.shift().fn();
  assert.equal(assigned.length, 3);

  // The button was torn down before the retry fired: no download for a
  // detached image.
  fire('load');
  fire('error');
  art.isConnected = false;
  timers.shift().fn();
  assert.equal(assigned.length, 3);
  delete art.isConnected;

  // The same source was re-assigned and is still downloading when the retry
  // fires: do not interrupt that download.
  fire('load');
  fire('error');
  art.complete = false;
  timers.shift().fn();
  assert.equal(assigned.length, 3);
  // Once it is broken again (complete === true) failures retry, and the
  // skipped retry did not use up any of the three attempts.
  art.complete = true;
  for (let i = 0; i < 3; i += 1) {
    fire('error');
    assert.equal(timers.length, 1, 'a skipped retry must not use up the retry budget');
    timers.shift().fn();
  }
  assert.equal(assigned.length, 6);
  fire('error');
  assert.equal(timers.length, 0);
  assert.ok(warnings.length >= 5);

  // Choose the happy fallback once, only when the mood image fails.
  const registry = context.window.NekoCatResourceRegistry;
  for (const slot of ['idle.cat1.sad', 'idle.cat1.angry']) {
    art.attrs.src = registry.getAppearance(slot).url + '?v=1';
    fire('error');
    // Keep the version query so idle owners still recognise their base image.
    assert.equal(art.attrs.src, registry.getAppearance('idle.cat1').url + '?v=1');
  }
  for (const slot of ['click.cat1.sad', 'click.cat1.angry']) {
    art.attrs.src = art.__nekoIdleHoverSrc = registry.getAppearance(slot).url + '?v=1';
    const fallback = registry.getAppearance('action.cat1.wag_2').url + '?v=1';
    let draws = 0;
    art.__nekoIdleHoverFallback = () => { draws++; return fallback; };
    fire('error');
    assert.equal(draws, 1);
    assert.equal(art.attrs.src, fallback);
    assert.equal(art.__nekoIdleHoverSrc, fallback);
    assert.equal(art.__nekoIdleHoverFallback, null);
  }
  art.attrs.src = art.__nekoIdleHoverSrc = registry.getAppearance('click.cat1.sad').url + '?v=1';
  fire('error');
  assert.equal(art.attrs.src, registry.getAppearance('click.cat1').url + '?v=1');
  assert.equal(timers.length, 0);
});

test('registry loads before core in every Avatar and chat template', () => {
  for (const relativePath of REGISTRY_TEMPLATES) {
    const source = expandInitDomains(fs.readFileSync(path.join(PROJECT_ROOT, relativePath), 'utf8'));
    if (relativePath === 'templates/index.html') {
      assert.equal(source.indexOf('/static/avatar/avatar-ui-buttons/'), -1,
        'templates/index.html must not load legacy avatar-ui-buttons scripts');
      const bundleMatch = source.match(
        /<script\s+src="\/static\/dist\/app-shell\/neko-pet-shell\.iife\.js\?v=\{\{\s*static_asset_version[^"]*"><\/script>/
      );
      const registryInitMatch = source.match(
        /<script\s+src="\/static\/dist\/app-shell\/init\.js\?v=\{\{\s*static_asset_version[^"]*"\s+data-init-domain="cat-resource-registry"><\/script>/
      );
      const homeExtrasInitMatch = source.match(
        /<script\s+src="\/static\/dist\/app-shell\/init\.js\?v=\{\{\s*static_asset_version[^"]*"\s+data-init-domain="avatar-ui-buttons-home-extras"><\/script>/
      );
      const baseInitMatch = source.match(
        /<script\s+src="\/static\/dist\/app-shell\/init\.js\?v=\{\{\s*static_asset_version[^"]*"\s+data-init-domain="avatar-ui-buttons-base"><\/script>/
      );
      assert.ok(bundleMatch, 'templates/index.html must load versioned neko-pet-shell.iife.js');
      assert.ok(registryInitMatch && registryInitMatch.index > bundleMatch.index,
        'templates/index.html must activate cat-resource-registry via versioned init.js after pet-shell');
      assert.ok(homeExtrasInitMatch && homeExtrasInitMatch.index > registryInitMatch.index,
        'templates/index.html must activate avatar-ui-buttons-home-extras after cat-resource-registry');
      assert.ok(baseInitMatch && baseInitMatch.index > homeExtrasInitMatch.index,
        'templates/index.html must activate avatar-ui-buttons-base after avatar-ui-buttons-home-extras');
    } else if (relativePath === 'templates/chat.html') {
      assert.equal(source.indexOf('avatar-ui-buttons/cat-resource-registry.js'), -1,
        'chat.html must use app-shell init for cat-resource-registry');
      assert.equal(source.indexOf('avatar-ui-buttons/core.js'), -1,
        'chat.html must remain a chat-only window');
      const bundleIndex = source.indexOf('neko-chat-shell.iife.js');
      const initMatch = source.match(
        /<script\s+src="\/static\/dist\/app-shell\/init\.js\?v=\{\{\s*static_asset_version[^"]*"\s+data-init-domain="cat-resource-registry"><\/script>/
      );
      assert.ok(bundleIndex >= 0, 'chat.html must load neko-chat-shell.iife.js');
      assert.ok(initMatch && initMatch.index > bundleIndex,
        'chat.html must activate cat-resource-registry via versioned init.js after chat-shell');
    } else {
      assert.equal(source.indexOf('/static/avatar/avatar-ui-buttons/'), -1,
        `${relativePath} must not load legacy avatar-ui-buttons scripts`);
      const bundleMatch = source.match(
        /<script\s+src="\/static\/dist\/app-shell\/neko-avatar-buttons-base\.iife\.js\?v=\{\{\s*static_asset_version[^"]*"><\/script>/
      );
      const initMatch = source.match(
        /<script\s+src="\/static\/dist\/app-shell\/init\.js\?v=\{\{\s*static_asset_version[^"]*"\s+data-init-domain="avatar-ui-buttons-base"><\/script>/
      );
      assert.ok(bundleMatch, `${relativePath} must load versioned neko-avatar-buttons-base.iife.js`);
      assert.ok(initMatch && initMatch.index > bundleMatch.index,
        `${relativePath} must activate avatar-ui-buttons-base via versioned init.js after bundle`);
    }
  }
});
