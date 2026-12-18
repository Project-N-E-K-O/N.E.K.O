import react from '@vitejs/plugin-react';
import { searchForWorkspaceRoot } from 'vite';
import { defineConfig } from 'vitest/config';

export default defineConfig({
  base: '/static/react/neko-chat/',
  plugins: [react()],
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: './src/test/setup.ts',
    // 样式契约测试通过 ?inline 读取 Vite 在开发环境展开 @import 后的 CSS。
    // 只让聊天样式入口走真实处理，其余 CSS 沿用 Vitest 的空模块。
    css: {
      include: [/styles\.css/],
    },
  },
  build: {
    lib: {
      entry: 'src/export.ts',
      name: 'NekoChatWindow',
      // Keep the public stylesheet name consumed by sync-css and the templates.
      cssFileName: 'style',
      formats: ['iife', 'es'],
      fileName: (format) => `neko-chat-window.${format}.js`,
    },
    outDir: '../../static/react/neko-chat',
    emptyOutDir: true,
    rollupOptions: {
      output: {
        intro: 'var process = (typeof globalThis !== "undefined" && globalThis.process) ? globalThis.process : { env: { NODE_ENV: "production" } };',
        assetFileNames: 'assets/[name]-[hash][extname]',
      },
    },
  },
  server: {
    host: '0.0.0.0',
    port: 5174,
    fs: {
      // 开发预览入口要读仓库里的样式库、共享图标（static/）与共享插件贴纸（../shared）
      allow: [searchForWorkspaceRoot('.'), '../../static', '../shared'],
    },
  },
});
