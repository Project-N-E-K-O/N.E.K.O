import { existsSync, readFileSync, readdirSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';
import { describe, expect, expectTypeOf, it } from 'vitest';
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

const root = fileURLToPath(new URL('../../../', import.meta.url));
const hostNames = new Set(['window', 'win', 'w', 'global', 'globalThis', 'root']);
function isHost(node: ts.Node): boolean {
  if (ts.isAsExpression(node) || ts.isParenthesizedExpression(node) || ts.isNonNullExpression(node)) {
    return isHost(node.expression);
  }
  return ts.isIdentifier(node) && hostNames.has(node.text);
}

// Only inspect executable files. Declarations, comments, sample strings and
// the snapshot itself are not evidence that a bridge is actually installed.
function* pageFiles(): Generator<string> {
  for (const dir of ['frontend/app-shell/src', 'frontend/react-neko-chat/src', 'static/app']) {
    const base = path.join(root, dir);
    if (dir === 'static/app' && !existsSync(base)) continue;
    for (const name of readdirSync(base, { recursive: true, encoding: 'utf8' })) {
      if (/\.[jt]sx?$/.test(name) && !/\.(?:test|spec|d)\.[jt]sx?$/.test(name)) yield path.join(base, name);
    }
  }
  yield path.join(root, 'static/common_ui.js');
  yield path.join(root, 'static/tutorial/yui-guide/common.js');
}

function scanBindings() {
  const writes = new Set<string>();
  const reads = new Set<string>();
  const surfaceCalls = new Map<string, number>();
  const names = [...contract.windows.page, ...contract.windows.preload, ...Object.values(contract.surface.petHotkeys)];
  for (const file of pageFiles()) {
    const source = readFileSync(file, 'utf8');
    if (!names.some(name => source.includes(name))) continue;
    const ast = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, false);
    function visit(node: ts.Node) {
      if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.EqualsToken &&
          ts.isPropertyAccessExpression(node.left) && isHost(node.left.expression)) {
        writes.add(node.left.name.text);
      }
      if (ts.isPropertyAccessExpression(node) && isHost(node.expression)) reads.add(node.name.text);
      if (ts.isCallExpression(node) && ts.isPropertyAccessExpression(node.expression)) {
        const target = node.expression.expression;
        if (ts.isIdentifier(target) && target.text === 'surface' && file.endsWith('bootstrap-01-surface-protocol.ts')) {
          surfaceCalls.set(node.expression.name.text, node.arguments.length);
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

  it('keeps page exports, preload consumers and surface calls connected', () => {
    const { writes, reads, surfaceCalls } = scanBindings();
    expect(Object.values(contract.surface.petHotkeys).filter(name => !writes.has(name))).toEqual([]);
    expect(contract.windows.page.filter(name => !writes.has(name))).toEqual([]);
    expect(contract.windows.preload.filter(name => !reads.has(name))).toEqual([]);
    for (const [method, arity] of Object.entries(contract.surface.methods)) {
      expect(surfaceCalls.get(method), method).toBe(arity);
    }
  }, 30_000);
});
