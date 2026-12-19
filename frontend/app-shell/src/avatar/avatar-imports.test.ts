// @vitest-environment node
import { readFileSync } from 'node:fs';
import { dirname, join, posix, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import ts from 'typescript';
import { expect, test } from 'vitest';

import manifest from '../../domain-sources.json';

const avatar = manifest.directories['static/avatar/avatar-ui-buttons'];
const repo = resolve(dirname(fileURLToPath(import.meta.url)), '../../../..');

/** Runtime edges only. Comments, type imports and lazy import() do not run at module load. */
function dependencies(path: string, source: string): string[] {
    const ast = ts.createSourceFile(path, source, ts.ScriptTarget.Latest);
    const dependencies: string[] = [];
    for (const statement of ast.statements) {
        if (ts.isImportDeclaration(statement)) {
            const clause = statement.importClause;
            if (clause?.isTypeOnly) continue;
            const bindings = clause?.namedBindings;
            if (!clause?.name && bindings && ts.isNamedImports(bindings) &&
                bindings.elements.length && bindings.elements.every(item => item.isTypeOnly)) continue;
        } else if (ts.isExportDeclaration(statement)) {
            if (statement.isTypeOnly) continue;
            const exports = statement.exportClause;
            if (exports && ts.isNamedExports(exports) && exports.elements.length &&
                exports.elements.every(item => item.isTypeOnly)) continue;
        } else {
            continue;
        }
        const spec = statement.moduleSpecifier;
        if (spec && ts.isStringLiteral(spec) && spec.text.startsWith('.')) {
            dependencies.push(posix.join(posix.dirname(path), spec.text));
        }
    }
    return dependencies;
}

function checkImports(sources: Map<string, string>): void {
    const stack: string[] = [];
    const checked = new Set<string>();
    function visit(path: string): void {
        if (checked.has(path)) return;
        const cycle = stack.indexOf(path);
        if (cycle !== -1) {
            throw new Error('Avatar import cycle: ' + [...stack.slice(cycle), path].join(' -> '));
        }
        stack.push(path);
        for (const dependency of dependencies(path, sources.get(path)!)) {
            const resolved = [dependency, dependency.replace(/\.js$/, '') + '.ts', dependency + '/index.ts']
                .find(candidate => sources.has(candidate));
            if (resolved) visit(resolved);
        }
        stack.pop();
        checked.add(path);
    }
    for (const path of sources.keys()) visit(path);
}

test('all avatar domain sources form an acyclic runtime graph', () => {
    const sources = new Map(avatar.sources.map(path => [path, readFileSync(join(repo, path), 'utf8')]));
    expect(sources.size).toBe(avatar.sources.length);
    checkImports(sources);
    const helpers = Object.values(avatar.companions).flat();
    expect(new Set(helpers).size).toBe(helpers.length);
    for (const helper of helpers) expect(sources.has(helper), helper).toBe(true);
});

test('detects an indirect cycle via a nested barrel, but allows type edges and deferred code', () => {
    const sources = new Map([
        ['core.ts', "import './idle';"],
        ['idle/index.ts', "export * from './walk.js';"],
        ['idle/walk.ts', "import type { State } from '../core'; export { type Config } from '../core';"],
    ]);
    checkImports(sources);
    sources.set('idle/walk.ts', "/* import '../core' */ const lazy = () => import('../core');");
    checkImports(sources);
    sources.set('idle/walk.ts', "import { type State, init } from '../core';");
    expect(() => checkImports(sources)).toThrow('core.ts -> idle/index.ts -> idle/walk.ts -> core.ts');
});
