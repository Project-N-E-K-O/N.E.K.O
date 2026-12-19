import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import type { TestProject } from 'vitest/node';

interface BuildModule {
  readonly APP_SHELL_ENTRIES: ReadonlyArray<{ fileName: string }>;
  buildAllEntries(options: { outDir: string; logLevel: 'silent' }): Promise<string[]>;
}

export interface AppShellTestBuild {
  readonly outDir: string;
  readonly entries: readonly string[];
}

declare module 'vitest' {
  interface ProvidedContext {
    appShellTestBuild: AppShellTestBuild;
  }
}

// Build before Vitest starts the file workers. Concurrent commands never share
// an output directory, and no test owns the cleanup of another test's files.
export default async function setup(project: TestProject) {
  const url = new URL('../scripts/build.mjs', import.meta.url);
  const { APP_SHELL_ENTRIES, buildAllEntries } = (await import(url.href)) as BuildModule;
  const outDir = fs.mkdtempSync(path.join(os.tmpdir(), 'neko-app-shell-vitest-'));
  const cleanup = () => fs.rmSync(outDir, { recursive: true, force: true, maxRetries: 3 });
  const build = async () => {
    await buildAllEntries({ outDir, logLevel: 'silent' });
  };

  try {
    await build();
    project.provide('appShellTestBuild', {
      outDir,
      entries: APP_SHELL_ENTRIES.map(({ fileName }) => fileName),
    });
    project.onTestsRerun(build);
    return cleanup;
  } catch (error) {
    cleanup();
    throw error;
  }
}
