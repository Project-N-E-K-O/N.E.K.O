import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vitest/config';

const PACKAGE_ROOT = path.dirname(fileURLToPath(import.meta.url));
const SHARED_CONTRACTS_DIR = path.resolve(PACKAGE_ROOT, '../shared-contracts');

export default defineConfig({
  publicDir: false,
  resolve: {
    alias: {
      '@neko/shared-contracts': SHARED_CONTRACTS_DIR,
    },
  },
  test: {
    environment: 'node',
    globals: true,
    globalSetup: ['./test/global-setup.ts'],
    include: ['src/**/*.test.ts'],
  },
});
