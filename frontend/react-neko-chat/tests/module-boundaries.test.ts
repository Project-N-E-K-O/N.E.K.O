import { readFileSync, readdirSync } from 'node:fs';
import { dirname, join, relative, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';
import { expect, it } from 'vitest';

const root = join(dirname(fileURLToPath(import.meta.url)), '..', 'src');

// Compact can reuse types from App without mounting its dispatcher. Follow
// executable imports and re-exports, including literal dynamic imports.
function runtimeImports(file: string, source: string) {
  const result = new Set<string>();
  const tree = ts.createSourceFile(file, source, ts.ScriptTarget.Latest);
  function visit(node: ts.Node) {
    let specifier: ts.Node | undefined;
    if (ts.isImportDeclaration(node)) {
      const clause = node.importClause;
      const names = clause?.namedBindings;
      if (clause?.isTypeOnly || (!clause?.name && names && ts.isNamedImports(names)
        && names.elements.length && names.elements.every(n => n.isTypeOnly))) return;
      specifier = node.moduleSpecifier;
    } else if (ts.isExportDeclaration(node)) {
      const names = node.exportClause;
      if (node.isTypeOnly || (names && ts.isNamedExports(names)
        && names.elements.length && names.elements.every(n => n.isTypeOnly))) return;
      specifier = node.moduleSpecifier;
    } else if (ts.isCallExpression(node) && (node.expression.kind === ts.SyntaxKind.ImportKeyword
      || (ts.isIdentifier(node.expression) && node.expression.text === 'require'))) {
      specifier = node.arguments[0];
    }
    if (specifier && ts.isStringLiteralLike(specifier)) result.add(specifier.text);
    ts.forEachChild(node, visit);
  }
  visit(tree);
  return [...result].filter(name => name.startsWith('.') && !name.endsWith('.css'));
}

it('distinguishes shared types from imports that load a surface', () => {
  expect(runtimeImports('sample.tsx', `
    import type { A } from './A';
    import { type B } from './B';
    export { type C } from './C';
    export { type D, open } from './D';
    import './E';
    async function load() { return import('./F'); }
  `)).toEqual(['./D', './E', './F']);
});

it('keeps the two chat surfaces independent and the runtime import graph acyclic', () => {
  const sources = readdirSync(root, { recursive: true })
    .map(file => file.split(sep).join('/'))
    .filter(file => /\.[jt]sx?$/.test(file) && !/\.test\.|\.d\.ts$|^test\//.test(file));
  const files = new Set(sources);
  const seen = new Set<string>();
  const stack: string[] = [];
  function visit(file: string) {
    if (seen.has(file)) return;
    if (stack.includes(file)) throw new Error(`Chat import cycle: ${[...stack, file].join(' -> ')}`);
    stack.push(file);
    const path = join(root, file);
    for (const request of runtimeImports(file, readFileSync(path, 'utf8'))) {
      const resolved = ts.resolveModuleName(request, path, { moduleResolution: ts.ModuleResolutionKind.Bundler }, ts.sys);
      if (!resolved.resolvedModule) throw new Error(`Unresolved import: ${file} -> ${request}`);
      const target = relative(root, resolved.resolvedModule.resolvedFileName).split(sep).join('/');
      if (target.startsWith('../')) continue;
      const edge = `${file} -> ${target}`;
      expect(files.has(target), edge).toBe(true);
      if (target.startsWith('compact/')) expect(file, edge).toMatch(/^(compact\/|App\.tsx$)/);
      if (target.startsWith('full/')) expect(file, edge).toMatch(/^(full\/|FullChatSurface\.tsx$)/);
      if (target === 'FullChatSurface.tsx') expect(file, edge).toBe('App.tsx');
      if (target === 'App.tsx') expect(['main.tsx', 'mount.tsx'], edge).toContain(file);
      visit(target);
    }
    stack.pop();
    seen.add(file);
  }
  for (const source of sources) visit(source);
});
