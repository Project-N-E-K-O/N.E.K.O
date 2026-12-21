import { execFile } from 'node:child_process';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { it } from 'vitest';

// Vite starts esbuild in a Node process. This package's React setup runs in jsdom.
it('serves the chat preview assets without opening unrelated static paths', async () => {
  await promisify(execFile)(process.execPath, [
    join(dirname(fileURLToPath(import.meta.url)), 'dev-preview-probe.mjs'),
  ], { timeout: 15_000 });
}, 20_000);
