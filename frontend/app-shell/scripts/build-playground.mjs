// The design playground must open via file:// in a fresh checkout, without
// a web server, a TypeScript loader or a prior build of the application.
import { readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { build } from 'vite';
import { createEntryViteConfig, REPO_ROOT } from './build.mjs';

const page = 'docs/design/ui-overhaul/playground';
const fileName = 'settings.generated.js';
const target = path.join(REPO_ROOT, page, fileName);
const config = createEntryViteConfig({
  entry: 'scripts/playground-entry.ts',
  fileName,
  globalName: 'NekoPlaygroundSettings',
}, { logLevel: 'error' });

// Keep the demo out of the application distribution and leave dist untouched.
config.build.write = false;
const result = await build(config);
const outputs = [result].flat().flatMap(bundle => bundle.output);
const [chunk] = outputs;
if (outputs.length !== 1 || chunk.type !== 'chunk' || chunk.imports.length || chunk.dynamicImports.length) {
  throw new Error('The settings playground must be self-contained');
}
const text = '// Generated from the app-shell settings modules. Run npm run playground in frontend/app-shell.\n'
  + chunk.code.replace(/\r\n/g, '\n');
if (process.argv.includes('--check')) {
  const current = await readFile(target, 'utf8');
  const html = await readFile(path.join(REPO_ROOT, page, 'index.html'), 'utf8');
  const settings = html.indexOf('<script src="' + fileName + '"></script>');
  const fake = html.indexOf('tests/frontend/settings_fake_shell.js');
  if (current.replace(/\r\n/g, '\n') !== text || settings < 0 || fake < settings || html.includes('/static/app/')) {
    throw new Error('Check the offline settings entry and run npm run playground in frontend/app-shell');
  }
} else {
  await writeFile(target, text);
}
