import fs from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { inject } from 'vitest';
import type { AppShellTestBuild } from './global-setup';

// Vitest reads these files from the checkout at runtime. They are not Vite build assets.
const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');

export function repoPath(...segments: string[]): string {
  return path.join(repoRoot, ...segments);
}

export function appShellTestBuild(): AppShellTestBuild {
  return inject('appShellTestBuild');
}

export function readBuiltShell(fileName: string): string {
  return fs.readFileSync(path.join(appShellTestBuild().outDir, fileName), 'utf8');
}

const requireTestModule = createRequire(import.meta.url);

export function readExpandedTemplate(template: string): string {
  const { expandInitDomains }: { expandInitDomains(html: string): string } =
    requireTestModule(repoPath('tests/support/shell-template.cjs'));
  return expandInitDomains(fs.readFileSync(repoPath('templates', template), 'utf8'));
}

// Read the actual markup in document order. Keep classic script boundaries
// alongside domain names so tests can pin the ordering across both kinds.
export function templateScriptSlots(template: string): string[] {
  const { JSDOM } = requireTestModule('jsdom');
  const fragment: DocumentFragment = JSDOM.fragment(readExpandedTemplate(template));
  return [...fragment.querySelectorAll('script[src]')].map(script => {
    const src = script.getAttribute('src')!.split(/[?#]/, 1)[0];
    if (src !== '/static/dist/app-shell/init.js') return src;
    const domain = script.getAttribute('data-init-domain');
    if (!domain || domain.includes(',')) throw new Error('Invalid activation slot in ' + template);
    return domain;
  });
}

// No HTML scripts run automatically and no resources are downloaded. The
// tests drive non-bubbling resource events on the original script nodes.
export function hostDocument(template: 'index.html' | 'chat.html', pathname: string): Document {
  const { JSDOM } = requireTestModule('jsdom');
  const html = fs.readFileSync(repoPath('templates', template), 'utf8')
    .replace(/\{\{\s*static_asset_version\s*\}\}/g, 'a%2Bb%26c')
    .replace(/\{\{\s*react_chat_asset_version\s*\}\}/g, 'react-build');
  return new JSDOM(html, { url: 'https://neko.test' + pathname }).window.document;
}

type ScriptCompletion = (script: Element, type?: 'load' | 'error') => void;

export function prepareHostInit(document: Document, initDomain: (name: string) => boolean) {
  const { scriptResourceEvents }: {
    scriptResourceEvents(doc: Document): { document: Document; complete: ScriptCompletion };
  } = requireTestModule('./script-resource-events.cjs');
  const resources = scriptResourceEvents(document);
  const window = {
    __NEKO_APP_SHELL__: { initDomain },
    __NEKO_REACT_CHAT_ASSET_VERSION__: 'react-build',
  };
  const entry = document.querySelector('script[data-init-domain]');
  if (!entry) throw new Error('Missing host entry in ' + document.URL);
  return {
    complete: resources.complete,
    run() {
      Object.defineProperty(document, 'currentScript', { configurable: true, value: entry });
      try {
        vm.runInNewContext(readBuiltShell('init.js'), {
          document: resources.document, URL, window,
        }, { filename: 'init.js' });
      } finally {
        Reflect.deleteProperty(document, 'currentScript');
      }
    },
  };
}
