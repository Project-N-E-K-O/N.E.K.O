import { existsSync, readFileSync, readdirSync } from 'node:fs';
import path from 'node:path';
import ts from 'typescript';
import { describe, expect, expectTypeOf, it } from 'vitest';
import { repoPath } from '../test/built-shell';
import contract from '@neko/shared-contracts/desktop-contract.v1.json';
import {
  type ChatRendererCommand, type ChatSurfaceSnapshot, type MinimizedImplementation,
  CHAT_SURFACE_PROTOCOL_VERSION, CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT,
  CHAT_RENDERER_COMMAND_KINDS, CHAT_SURFACE_COMMAND_KINDS,
  CURRENT_MINIMIZED_IMPLEMENTATIONS, LEGACY_MINIMIZED_IMPLEMENTATIONS,
  VALID_COMPACT_CHAT_STATES, VALID_HOST_KINDS, VALID_MINIMIZED_IMPLEMENTATIONS,
  isValidMinimizedImplementation,
  VALID_SUPPRESSION_REASONS,
} from '@neko/shared-contracts/chat-surface-protocol';

const hostNames = new Set(['window', 'win', 'w', 'global', 'globalThis', 'root']);
const protocolFile = repoPath('frontend/app-shell/src/chat-host/bootstrap-01-surface-protocol.ts');

function unwrap(node: ts.Expression): ts.Expression {
  while (ts.isAsExpression(node) || ts.isParenthesizedExpression(node) || ts.isNonNullExpression(node)
    || ts.isTypeAssertionExpression(node) || ts.isSatisfiesExpression(node)) {
    node = node.expression;
  }
  return node;
}

function member(node: ts.Node) {
  if (!ts.isPropertyAccessExpression(node) && !ts.isElementAccessExpression(node)) return;
  const receiver = unwrap(node.expression);
  if (!ts.isIdentifier(receiver)) return;
  if (ts.isPropertyAccessExpression(node)) return { receiver: receiver.text, name: node.name.text };
  if (ts.isStringLiteralLike(node.argumentExpression)) {
    return { receiver: receiver.text, name: node.argumentExpression.text };
  }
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
  yield repoPath('static/tutorial/yui-guide/common.js');
}

function* pageSources() {
  for (const file of pageFiles()) yield [file, readFileSync(file, 'utf8')] as const;
}

function scanBindings(sources: Iterable<readonly [string, string]> = pageSources()) {
  const writes = new Set<string>();
  const reads = new Set<string>();
  const surfaceCalls = new Map<string, Set<number>>();
  const names = [...contract.windows.page, ...contract.windows.preload, ...Object.values(contract.surface.petHotkeys)];
  for (const [file, source] of sources) {
    if (file !== protocolFile && !names.some(name => source.includes(name))) continue;
    const ast = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, false);
    function visit(node: ts.Node, access: 'read' | 'write' | 'update' | 'delete' = 'read') {
      if (ts.isBinaryExpression(node)) {
        const op = node.operatorToken.kind;
        if (op >= ts.SyntaxKind.FirstAssignment && op <= ts.SyntaxKind.LastAssignment) {
          // Only the immediate target of '=' is write-only. Its receiver and the RHS are reads.
          visit(unwrap(node.left), op === ts.SyntaxKind.EqualsToken ? 'write' : 'update');
          visit(node.right);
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
      if (file === protocolFile && ts.isCallExpression(node)) {
        const callee = member(unwrap(node.expression));
        if (callee?.receiver === 'surface') {
          const arities = surfaceCalls.get(callee.name) ?? new Set<number>();
          arities.add(node.arguments.length);
          surfaceCalls.set(callee.name, arities);
        }
      }
      ts.forEachChild(node, visit);
    }
    visit(ast);
  }
  return { writes, reads, surfaceCalls };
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

  it('keeps page exports, preload consumers and surface calls connected', () => {
    const { writes, reads, surfaceCalls } = scanBindings();
    expect(Object.values(contract.surface.petHotkeys).filter(name => !writes.has(name))).toEqual([]);
    expect(contract.windows.page.filter(name => !writes.has(name))).toEqual([]);
    expect(contract.windows.preload.filter(name => !reads.has(name))).toEqual([]);
    for (const [method, arity] of Object.entries(contract.surface.methods)) {
      expect(surfaceCalls.get(method), method).toEqual(new Set([arity]));
    }
  }, 30_000);
});
