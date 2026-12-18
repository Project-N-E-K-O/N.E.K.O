import { existsSync, readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';
import { expect, expectTypeOf, test } from 'vitest';
import { WS_EVENTS, type WsAction, type WsEventType, type WsFrame } from '@neko/shared-contracts/ws-events';
import type { HandledEvent } from './websocket/message-dispatcher';

const root = fileURLToPath(new URL('../../../', import.meta.url));
const tableDir = join(root, 'frontend/app-shell/src/websocket/handlers');

function visitSource(path: string, inspect: (node: ts.Node) => void) {
  const source = ts.createSourceFile(path, readFileSync(path, 'utf8'), ts.ScriptTarget.Latest);
  function visit(node: ts.Node) {
    inspect(node);
    ts.forEachChild(node, visit);
  }
  visit(source);
}

function registeredHandlers(): Set<string> {
  const result = new Set<string>();
  if (existsSync(tableDir)) {
    for (const name of readdirSync(tableDir).filter(file => file.endsWith('.ts'))) {
      visitSource(join(tableDir, name), node => {
        if (!ts.isSatisfiesExpression(node) || !ts.isTypeReferenceNode(node.type)
            || !ts.isIdentifier(node.type.typeName) || node.type.typeName.text !== 'WsHandlers'
            || !ts.isObjectLiteralExpression(node.expression)) return;
        for (const property of node.expression.properties) {
          if (property.name && (ts.isIdentifier(property.name) || ts.isStringLiteral(property.name))) {
            expect(result.has(property.name.text), 'duplicate handler ' + property.name.text).toBe(false);
            result.add(property.name.text);
          }
        }
      });
    }
  } else {
    // Keep the contract executable while the classic dispatcher migrates to the TS tables.
    visitSource(join(root, 'static/app/app-websocket.js'), node => {
      if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.EqualsEqualsEqualsToken
          && ts.isPropertyAccessExpression(node.left) && ts.isIdentifier(node.left.expression)
          && node.left.expression.text === 'response' && node.left.name.text === 'type'
          && ts.isStringLiteral(node.right)) result.add(node.right.text);
    });
  }
  return result;
}

test('the main dispatch table covers the chat events and no foreign wire protocol', () => {
  // Heartbeats need no UI callback. Cat motion travels through the generic visit_* relay.
  const withoutHandler = [
    'pong', 'visit_cat_pose', 'visit_cat_scene', 'visit_cat_world', 'visit_cat_world_intent',
  ] as const satisfies readonly WsEventType[];
  // A handler file can remain on disk after its factory is dropped from the dispatcher.
  expectTypeOf<HandledEvent>().toEqualTypeOf<Exclude<WsEventType, typeof withoutHandler[number]>>();
  const relayed = new Set<string>(withoutHandler);
  const expected = Object.keys(WS_EVENTS).filter(name => !relayed.has(name));
  expect([...registeredHandlers()].sort()).toEqual(expected.sort());
});

test('frames preserve wire keys and allow additional data without accepting misspelled events', () => {
  expectTypeOf<'browser_pairing'>().toExtend<WsAction>();
  expectTypeOf<'browser_pairing'>().toExtend<WsEventType>();
  expectTypeOf<'audio_chunck'>().not.toExtend<WsEventType>();
  expectTypeOf<{ type: 'audio_chunk' }>().not.toExtend<WsFrame>();
  expectTypeOf<{ type: 'audio_chunk'; speech_id: string; playback_gain: number }>().toExtend<WsFrame>();
  expectTypeOf<'credentials' | 'frame_ack'>().not.toExtend<WsEventType>();
});
