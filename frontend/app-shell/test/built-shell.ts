import fs from 'node:fs';
import path from 'node:path';
import { inject } from 'vitest';
import type { AppShellTestBuild } from './global-setup';

export function appShellTestBuild(): AppShellTestBuild {
  return inject('appShellTestBuild');
}

export function readBuiltShell(fileName: string): string {
  return fs.readFileSync(path.join(appShellTestBuild().outDir, fileName), 'utf8');
}
