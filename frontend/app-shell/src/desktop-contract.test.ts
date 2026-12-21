import { existsSync, readFileSync, readdirSync } from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';
import ts from 'typescript';
import { describe, expect, expectTypeOf, it } from 'vitest';
import { repoPath } from '../test/built-shell';
import contract from '@neko/shared-contracts/desktop-contract.v1.json';
import { createChatSurfaceProtocol } from './chat-host/bootstrap-01-surface-protocol';
import { LAUNCH_SOURCE_PRIORITY } from './chat-host/bootstrap-03-launch-coordinator';
import {
  type ChatRendererCommand, type ChatSurfaceSnapshot, type MinimizedImplementation,
  type ChatSurfaceCapabilities, type ChatLaunchSource, VALID_CHAT_SURFACE_MODES,
  CHAT_SURFACE_PROTOCOL_VERSION, CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT,
  CHAT_RENDERER_COMMAND_KINDS, CHAT_SURFACE_COMMAND_KINDS,
  CURRENT_MINIMIZED_IMPLEMENTATIONS, LEGACY_MINIMIZED_IMPLEMENTATIONS,
  VALID_COMPACT_CHAT_STATES, VALID_HOST_KINDS, VALID_MINIMIZED_IMPLEMENTATIONS,
  isValidMinimizedImplementation,
  VALID_SUPPRESSION_REASONS,
} from '@neko/shared-contracts/chat-surface-protocol';

const hostNames = new Set(['window', 'targetWindow', 'win', 'w', 'global', 'globalThis', 'root']);
const protocolFile = repoPath('frontend/app-shell/src/chat-host/bootstrap-01-surface-protocol.ts');

function unwrap(node: ts.Expression): ts.Expression {
  while (ts.isAsExpression(node) || ts.isParenthesizedExpression(node) || ts.isNonNullExpression(node)
    || ts.isTypeAssertionExpression(node) || ts.isSatisfiesExpression(node)) {
    node = node.expression;
  }
  return node;
}

function staticMember(node: ts.Node) {
  if (ts.isPropertyAccessExpression(node)) return { receiver: unwrap(node.expression), name: node.name.text };
  if (ts.isElementAccessExpression(node) && ts.isStringLiteralLike(node.argumentExpression)) {
    return { receiver: unwrap(node.expression), name: node.argumentExpression.text };
  }
}

function member(node: ts.Node) {
  const prop = staticMember(node);
  if (prop && ts.isIdentifier(prop.receiver)) return { receiver: prop.receiver.text, name: prop.name };
}

// Only inspect executable files. Declarations, comments, sample strings and
// the snapshot itself are not evidence that a bridge is actually installed.
function* pageFiles(): Generator<string> {
  for (const dir of ['frontend/app-shell/src', 'frontend/react-neko-chat/src', 'static/app']) {
    const base = repoPath(dir);
    if (dir === 'static/app' && !existsSync(base)) continue;
    for (const name of readdirSync(base, { recursive: true, encoding: 'utf8' })) {
      if (/\.[jt]sx?$/.test(name) && !/\.(?:test|spec|d)\.[jt]sx?$/.test(name)) yield path.join(base, name);
    }
  }
  yield repoPath('static/common_ui.js');
  yield repoPath('static/avatar/avatar-ui-popup.js');
  yield repoPath('static/js/voice-identity-readiness.js');
  yield repoPath('static/js/voice_identity.js');
  yield repoPath('static/tutorial/yui-guide/common.js');
}

function* pageSources() {
  for (const file of pageFiles()) yield [file, readFileSync(file, 'utf8')] as const;
}

function scanBindings(sources: Iterable<readonly [string, string]> = pageSources()) {
  const writes = new Set<string>();
  const reads = new Set<string>();
  const surfaceCalls = new Map<string, Set<number>>();
  const preloadCalls = new Map<string, Set<number>>();
  const commands = new Set<string>();
  const names = [...contract.windows.page, ...contract.windows.preload,
    ...Object.values(contract.surface.petHotkeys), ...contract.surface.commands];
  function recordCall(calls: Map<string, Set<number>>, name: string, count: number) {
    const arities = calls.get(name) ?? new Set<number>();
    arities.add(count);
    calls.set(name, arities);
  }
  for (const [file, source] of sources) {
    if (file !== protocolFile && !names.some(name => source.includes(name))) continue;
    const ast = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, false);
    // Follow direct bridge aliases in the current lexical scope.
    let aliases = new Map<string, { value?: string; getter?: string }>();
    function absent(expr: ts.Expression) {
      const node = unwrap(expr);
      return node.kind === ts.SyntaxKind.NullKeyword || (ts.isIdentifier(node) && node.text === 'undefined');
    }
    function bridgeName(expr: ts.Expression): string | undefined {
      const node = unwrap(expr);
      if (ts.isIdentifier(node)) return aliases.get(node.text)?.value;
      if (ts.isCallExpression(node) && !node.arguments.length && ts.isIdentifier(node.expression)) {
        return aliases.get(node.expression.text)?.getter;
      }
      if (ts.isConditionalExpression(node)) {
        if (absent(node.whenFalse)) return bridgeName(node.whenTrue);
        if (absent(node.whenTrue)) return bridgeName(node.whenFalse);
      }
      if (ts.isBinaryExpression(node)) {
        const op = node.operatorToken.kind;
        if (op === ts.SyntaxKind.AmpersandAmpersandToken || op === ts.SyntaxKind.EqualsToken) {
          return bridgeName(node.right);
        }
        if (op === ts.SyntaxKind.BarBarToken || op === ts.SyntaxKind.QuestionQuestionToken) {
          if (absent(node.right)) return bridgeName(node.left);
          if (absent(node.left)) return bridgeName(node.right);
        }
      }
      const prop = member(node);
      return prop && hostNames.has(prop.receiver) && contract.windows.preload.includes(prop.name)
        ? prop.name : undefined;
    }
    function bindAlias(id: ts.Identifier, value?: ts.Expression) {
      const key = value && bridgeName(value);
      if (key) aliases.set(id.text, { value: key });
      else aliases.delete(id.text);
    }
    function visit(node: ts.Node, access: 'read' | 'write' | 'update' | 'delete' = 'read') {
      // Only follow a local zero-argument getter with a single return and
      // an optional nullish catch (the legacy shell's getWindowBridge).
      if (ts.isFunctionDeclaration(node) && node.name) {
        aliases.delete(node.name.text);
        if (!node.parameters.length && node.body?.statements.length === 1) {
          let statement = node.body.statements[0];
          if (ts.isTryStatement(statement) && !statement.finallyBlock) {
            const fallback = statement.catchClause?.block.statements;
            if (fallback?.length === 1 && ts.isReturnStatement(fallback[0])
                && fallback[0].expression && absent(fallback[0].expression)
                && statement.tryBlock.statements.length === 1) {
              statement = statement.tryBlock.statements[0];
            }
          }
          if (ts.isReturnStatement(statement) && statement.expression) {
            const getter = bridgeName(statement.expression);
            if (getter) aliases.set(node.name.text, { getter });
          }
        }
      }
      if (ts.isBlock(node) || ts.isFunctionLike(node)) {
        const outer = aliases;
        aliases = new Map(outer);
        if (ts.isFunctionLike(node)) {
          for (const param of node.parameters) if (ts.isIdentifier(param.name)) aliases.delete(param.name.text);
        }
        ts.forEachChild(node, visit);
        aliases = outer;
        return;
      }
      if (ts.isVariableDeclaration(node) && ts.isIdentifier(node.name)) {
        bindAlias(node.name, node.initializer);
      }
      if (ts.isPropertyAssignment(node) && ts.isIdentifier(node.name) && node.name.text === 'kind'
          && ts.isStringLiteralLike(node.initializer) && contract.surface.commands.includes(node.initializer.text)) {
        commands.add(node.initializer.text);
      }
      if (ts.isBinaryExpression(node)) {
        const op = node.operatorToken.kind;
        if (op >= ts.SyntaxKind.FirstAssignment && op <= ts.SyntaxKind.LastAssignment) {
          // Only the immediate target of '=' is write-only. Its receiver and the RHS are reads.
          const target = unwrap(node.left);
          visit(target, op === ts.SyntaxKind.EqualsToken ? 'write' : 'update');
          visit(node.right);
          if (op === ts.SyntaxKind.EqualsToken && ts.isIdentifier(target)) bindAlias(target, node.right);
          return;
        }
      }
      if ((ts.isPrefixUnaryExpression(node) || ts.isPostfixUnaryExpression(node))
          && (node.operator === ts.SyntaxKind.PlusPlusToken || node.operator === ts.SyntaxKind.MinusMinusToken)) {
        visit(unwrap(node.operand), 'update');
        return;
      }
      if (ts.isDeleteExpression(node)) {
        visit(unwrap(node.expression), 'delete');
        return;
      }
      const binding = member(node);
      if (binding && hostNames.has(binding.receiver)) {
        if (access === 'write' || access === 'update') writes.add(binding.name);
        if (access === 'read' || access === 'update') reads.add(binding.name);
      }
      if (ts.isCallExpression(node)) {
        const callee = unwrap(node.expression);
        // Object.defineProperty(window, 'name', ...) publishes a page name as an accessor.
        const define = member(callee);
        const [definedOn, definedKey] = node.arguments;
        if (define?.receiver === 'Object' && define.name === 'defineProperty' && definedOn && definedKey) {
          const host = unwrap(definedOn);
          if (ts.isIdentifier(host) && hostNames.has(host.text) && ts.isStringLiteralLike(definedKey)) {
            writes.add(definedKey.text);
          }
        }
        // Collect independently of the expected methods. A misspelling at one
        // call site must still fail when a second site uses the correct name.
        const prop = staticMember(callee);
        const owner = prop && bridgeName(prop.receiver);
        const name = prop && owner ? owner + '.' + prop.name : bridgeName(callee);
        if (name) recordCall(preloadCalls, name, node.arguments.length);
        const method = member(callee);
        if (file === protocolFile && method?.receiver === 'surface') {
          recordCall(surfaceCalls, method.name, node.arguments.length);
        }
      }
      ts.forEachChild(node, visit);
    }
    visit(ast);
  }
  return { writes, reads, surfaceCalls, preloadCalls, commands };
}

describe('desktop contract v1', () => {
  it('matches both directions of chat surface protocol v1', () => {
    const { surface } = contract;
    type PetCommand = Extract<ChatRendererCommand, { kind: keyof typeof surface.petHotkeys }>;
    expectTypeOf<PetCommand>().toEqualTypeOf<{
      requestId: string;
    } & { kind: keyof typeof surface.petHotkeys; frameToken: string }>();
    type ComposerScreenshot = Extract<ChatRendererCommand, { kind: 'capture-composer-screenshot' }>;
    expectTypeOf<ComposerScreenshot>().toEqualTypeOf<{
      requestId: string;
    } & { kind: 'capture-composer-screenshot'; frameToken: string; documentId: string }>();
    expect(surface.version).toBe(CHAT_SURFACE_PROTOCOL_VERSION);
    expect(surface.channels.STATE_SNAPSHOT).toBe(CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT);
    expect(surface.commands).toEqual([...CHAT_SURFACE_COMMAND_KINDS]);
    expect(surface.rendererCommands).toEqual([...CHAT_RENDERER_COMMAND_KINDS]);
    expectTypeOf<ChatRendererCommand['kind']>().toEqualTypeOf<typeof CHAT_RENDERER_COMMAND_KINDS[number]>();
    expectTypeOf<ChatLaunchSource>().toEqualTypeOf<keyof typeof LAUNCH_SOURCE_PRIORITY>();
    expectTypeOf<ChatSurfaceSnapshot['displayId']>().toEqualTypeOf<string | null | undefined>();
    expectTypeOf<Readonly<typeof surface.capabilities>>().toEqualTypeOf<ChatSurfaceCapabilities>();
    expect(surface.launchSources).toEqual(Object.keys(LAUNCH_SOURCE_PRIORITY));
    const props = surface.snapshotSchema.properties;
    expect(props.protocolVersion.const).toBe(CHAT_SURFACE_PROTOCOL_VERSION);
    expect(props.displayId.type).toEqual(['string', 'null']);
    expect(props.hostKind.enum).toEqual(surface.hosts);
    expect(props.suppressions.items.enum).toEqual(surface.suppressionReasons);
    expect([...props.effectiveSurfaceMode.enum].sort()).toEqual([...VALID_CHAT_SURFACE_MODES].sort());
    expect([...props.minimizedImplementation.enum].sort()).toEqual([...VALID_MINIMIZED_IMPLEMENTATIONS].sort());
    for (const [declared, implemented] of [
      [surface.compactStates, VALID_COMPACT_CHAT_STATES],
      [surface.minimizedImplementations, CURRENT_MINIMIZED_IMPLEMENTATIONS],
      [surface.legacyMinimizedImplementations, LEGACY_MINIMIZED_IMPLEMENTATIONS],
      [surface.hosts, VALID_HOST_KINDS],
      [surface.suppressionReasons, VALID_SUPPRESSION_REASONS],
    ] as const) {
      expect([...declared].sort()).toEqual([...implemented].sort());
    }
  });

  it('accepts both current and older desktop v1 snapshots without accepting other carriers', () => {
    type Accepted = typeof CURRENT_MINIMIZED_IMPLEMENTATIONS[number]
      | typeof LEGACY_MINIMIZED_IMPLEMENTATIONS[number];
    expectTypeOf<MinimizedImplementation>().toEqualTypeOf<Accepted>();
    expectTypeOf<ChatSurfaceSnapshot['minimizedImplementation']>().toEqualTypeOf<Accepted | null | undefined>();
    const { minimizedImplementations, legacyMinimizedImplementations } = contract.surface;
    const accepted = [...minimizedImplementations, ...legacyMinimizedImplementations];
    expect(new Set(accepted).size).toBe(accepted.length);
    expect([...VALID_MINIMIZED_IMPLEMENTATIONS].sort()).toEqual(accepted.sort());
    for (const value of accepted) expect(isValidMinimizedImplementation(value), value).toBe(true);
    expect(isValidMinimizedImplementation('unknown-carrier')).toBe(false);
  });

  it('negotiates the PC capabilities, ingests the store sample and preserves older v1 clients', async () => {
    const { capabilities, hostedOverrides, snapshotExample, clientCapabilities } = contract.surface;
    for (const caps of [capabilities, { ...capabilities, ...hostedOverrides }]) {
      const sent: unknown[] = [];
      const api = createChatSurfaceProtocol({
        window: { nekoDesktopHost: { chatSurface: {
          capabilities: caps,
          dispatchCommand(command: unknown) {
            sent.push(command);
            return { accepted: true, snapshot: snapshotExample };
          },
        } } },
      });
      expect(api.getCapabilities()).toEqual(caps);
      await api.reportClientCapabilities();
      expect(sent).toEqual([expect.objectContaining({
        ...clientCapabilities, protocolVersion: contract.surface.version,
      })]);
      expect(api.getLatestSnapshot()).toEqual(snapshotExample);
      expect(api.isValidIncomingSnapshot({ ...snapshotExample, displayId: null })).toBe(true);
      for (const minimizedImplementation of contract.surface.legacyMinimizedImplementations) {
        expect(api.isValidIncomingSnapshot({ seq: 1, minimizedImplementation })).toBe(true);
      }
      expect(api.isValidIncomingSnapshot({ ...snapshotExample, protocolVersion: 2 })).toBe(false);
      api.destroy();
    }
    const legacy = createChatSurfaceProtocol({ window: {} });
    expect(legacy.isSupported()).toBe(false);
    expect((await legacy.reportClientCapabilities()).accepted).toBe(false);
    legacy.destroy();
  });

  it('distinguishes installations from reads, including nested targets and read-modify-write', () => {
    const { reads, writes } = scanBindings([[protocolFile, `
      window.nekoPet = api;
      ((win as Window).nekoAgentHud!) = root.nekoDesktopHost;
      globalThis['nekoPetDrag'] = window.nekoSubtitleWindow = factory();
      window.nekoWindowControl.enabled = true;
      window.nekoSpatialAudio ??= fallback;
      w.counter++;
      delete window.nekoPetPowerSave;
    `]]);
    expect(writes).toEqual(new Set([
      'nekoPet', 'nekoAgentHud', 'nekoPetDrag', 'nekoSubtitleWindow', 'nekoSpatialAudio', 'counter',
    ]));
    expect(reads).toEqual(new Set(['nekoDesktopHost', 'nekoWindowControl', 'nekoSpatialAudio', 'counter']));
  });

  it('retains an earlier wrong arity and ignores calls on other receivers or in other files', () => {
    const { surfaceCalls } = scanBindings([
      [protocolFile, `
        surface.getGeometry(unexpected);
        surface.getGeometry();
        (surface!).getGeometry?.();
        sameWindowApi.getGeometry(x, y);
        sameWindowApi.syncBounds(bounds, options);
        const method = surface.dispatchCommand;
      `],
      ['elsewhere.ts', 'window.nekoPet; surface.dispatchCommand(payload);'],
    ]);
    expect(surfaceCalls).toEqual(new Map([['getGeometry', new Set([1, 0])]]));
  });

  it('tracks call arities on the actual preload and never on a shadowed alias', () => {
    const { preloadCalls } = scanBindings([[protocolFile, `
      const preview = window.nekoMinimizedMessagePreview;
      preview.gesture('blur');
      preview!.gesture('layout', { height: 22 });
      function unrelated(preview) { preview.gesture(1, 2, 3); }
      { const preview = anotherObject; preview.action({}); }
      window.nekoChatHistory?.connect();
    `]]);
    expect(preloadCalls).toEqual(new Map([
      ['nekoMinimizedMessagePreview.gesture', new Set([1, 2])],
      ['nekoChatHistory.connect', new Set([0])],
    ]));
  });

  it('reports additions and spelling changes even when the registered call still exists', () => {
    const { preloadCalls } = scanBindings([[protocolFile, `
      const pet = window.nekoPet;
      pet.focusChatWindow({});
      targetWindow.nekoPet?.focusChatWidnow?.({});
      pet['focusChatWindow']();
      const chat = window.nekoChatWindow || null;
      chat?.prepareExpandedForTutorial();
      const preview = window.__nekoRequestAvatarPreview;
      preview();
      window.applicationLocal.render();
    `]]);
    expect(preloadCalls).toEqual(new Map([
      ['nekoPet.focusChatWindow', new Set([1, 0])],
      ['nekoPet.focusChatWidnow', new Set([1])],
      ['nekoChatWindow.prepareExpandedForTutorial', new Set([0])],
      ['__nekoRequestAvatarPreview', new Set([0])],
    ]));
  });

  it('counts accessors defined on the window with a literal name as page writes', () => {
    const { writes } = scanBindings([[protocolFile, `
      Object.defineProperty(window, 'createAssistantBubble', descriptor);
      Object.defineProperty(other, 'nekoPet', descriptor);
      Object.defineProperty(window, computedName, descriptor);
    `]]);
    expect(writes).toEqual(new Set(['createAssistantBubble']));
  });

  it('uses the current receiver after a nullable alias is reassigned', () => {
    const { preloadCalls } = scanBindings([[protocolFile, `
      const chat = window.nekoChatWindow ?? (null);
      chat?.prepareExpandedForTutorail();
      let bridge = window.nekoPet;
      bridge = window.nekoChatWindow;
      bridge.prepareExpandedForTutorial();
      bridge = localOnly();
      bridge.close();
    `]]);
    expect(preloadCalls).toEqual(new Map([
      ['nekoChatWindow.prepareExpandedForTutorail', new Set([0])],
      ['nekoChatWindow.prepareExpandedForTutorial', new Set([0])],
    ]));
  });

  it('counts guarded bridges and legacy getters without counting unrelated factories', () => {
    const { preloadCalls } = scanBindings([[protocolFile, `
      const same = targetWindow && targetWindow.__nekoSameWindowChat;
      same.syncBound({}, {});
      const handoff = hasWindow ? (window as any).__nekoDesktopCompactBallHandoff : null;
      handoff?.shouldHoldUnfol?.();
      function getBridge() {
        try { return targetWindow && targetWindow.nekoChatWindow ? targetWindow.nekoChatWindow : null; }
        catch { return null; }
      }
      const legacy = getBridge();
      legacy.setBounds(0, 0, 1, 2);
      legacy.setCompactChatBallTemporarilyHidden(true);
      function unrelated(getBridge) { getBridge().hide(); }
      const either = enabled ? window.nekoChatWindow : another;
      either.hide();
      const maybe = window.nekoPet ?? undefined;
      maybe?.focusChatWindow({});
    `]]);
    expect(preloadCalls).toEqual(new Map([
      ['__nekoSameWindowChat.syncBound', new Set([2])],
      ['__nekoDesktopCompactBallHandoff.shouldHoldUnfol', new Set([0])],
      ['nekoChatWindow.setBounds', new Set([4])],
      ['nekoChatWindow.setCompactChatBallTemporarilyHidden', new Set([1])],
      ['nekoPet.focusChatWindow', new Set([1])],
    ]));
  });

  it('keeps page exports, preload consumers and surface calls connected', () => {
    const { writes, reads, surfaceCalls, preloadCalls, commands } = scanBindings();
    const pageCommands = contract.surface.commands.filter(name => !contract.surface.desktopOnlyCommands.includes(name));
    expect(commands).toEqual(new Set(pageCommands));
    expect(new Set(preloadCalls.keys())).toEqual(new Set(Object.keys(contract.windows.preloadCalls)));
    for (const [name, arities] of Object.entries(contract.windows.preloadCalls)) {
      expect(preloadCalls.get(name), name).toEqual(new Set(arities));
    }
    expect(Object.values(contract.surface.petHotkeys).filter(name => !writes.has(name))).toEqual([]);
    expect(contract.windows.page.filter(name => !writes.has(name))).toEqual([]);
    expect(contract.windows.preload.filter(name => !reads.has(name))).toEqual([]);
    for (const [method, arity] of Object.entries(contract.surface.methods)) {
      expect(surfaceCalls.get(method), method).toEqual(new Set([arity]));
    }
  }, 30_000);
});

// An explicitly paired checkout adds an end-to-end protocol test. The normal
// one-repository suite above always exercises the locked wire example.
const pcRoot = process.env.NEKO_PC_ROOT?.trim();
if (pcRoot) {
  it('exchanges a real v1 handshake and mode change with the paired desktop store and preload', async () => {
    const pc = createRequire(path.resolve(pcRoot, 'package.json'));
    expect(pc('./test/fixtures/desktop-contract.v1.json')).toEqual(contract);
    const { createSurfaceStateStore } = pc('./src/main/chat/surface-state-store.js');
    const { mountDesktopHostChatSurface } = pc('./src/preload/bridges/chat/chat-window-bridge.js');
    const { CHAT_SURFACE_CHANNELS: chatSurfaceChannels } = pc('./src/ipc-channels.js');
    const store = createSurfaceStateStore({ runtimeCapabilities: { platform: 'win32' } });
    const sender = { senderId: 7, senderRole: 'compact-chat' };
    const target = {};
    const api = createChatSurfaceProtocol({ window: target });
    try {
      mountDesktopHostChatSurface({
        window: target,
        scope: { onIpc() {}, addCleanup() {} },
        chatSurfaceChannels,
        ipcRenderer: {
          invoke(channel: string, payload: unknown) {
            expect(channel).toBe(contract.surface.channels.COMMAND);
            return store.dispatchCommand(payload, sender);
          },
        },
      });
      expect(api.getCapabilities()).toEqual(contract.surface.capabilities);
      expect((await api.reportClientCapabilities()).accepted).toBe(true);
      expect(store.getClientCapabilities(sender.senderId, sender.senderRole)).toEqual({
        protocolVersionSupported: contract.surface.version, managesOwnAutoOpen: true, usesChatSurfaceGeometry: true,
      });
      const reply = await api.dispatchCommand({ kind: 'request-surface-mode', mode: 'minimized', source: 'user-button' });
      expect(reply.accepted).toBe(true);
      expect(api.getLatestSnapshot()?.effectiveSurfaceMode).toBe('minimized');
      expect(api.getLatestSnapshot()?.seq).toBe(store.getStateSnapshot().seq);
      const invalid = await api.dispatchCommand({ kind: 'unknown-command' });
      expect(invalid.accepted).toBe(false);
      expect(invalid.snapshot?.seq).toBe(store.getStateSnapshot().seq);
    } finally {
      api.destroy();
      store.dispose();
    }
  });
}
