import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vitest/config';

const PACKAGE_ROOT = path.dirname(fileURLToPath(import.meta.url));

export default defineConfig({
  publicDir: false,
  server: {
    // Workspace discovery also sees the Python services and local configuration.
    fs: { allow: [path.resolve(PACKAGE_ROOT, '..'), path.resolve(PACKAGE_ROOT, '../../node_modules')] },
  },
  test: {
    environment: 'node',
    globals: true,
    globalSetup: ['./test/global-setup.ts'],
    include: ['src/**/*.test.ts'],
  },
});
