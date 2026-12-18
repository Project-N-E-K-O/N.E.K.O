import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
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
