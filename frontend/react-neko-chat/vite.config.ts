import react from '@vitejs/plugin-react';
import { dirname, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { defineConfig } from 'vitest/config';

const staticDir = resolve(dirname(fileURLToPath(import.meta.url)), '../../static');
// The standalone preview has no Python server for these absolute image URLs.
const previewImages = new Map([
  'icons/chat_icon.png',
  'icons/meme-image-load-failed-sticker.png',
  'assets/music/music-cover-placeholder.png',
  'assets/neko-idle/chat-minimized-yarn-ball-body.png',
].map(name => ['/static/' + name, resolve(staticDir, name)]));

const toolImages = resolve(staticDir, 'assets/avatar-tools');

function previewFile(url: string) {
  const tool = /^\/static\/assets\/avatar-tools\/([a-z0-9-]+)\/([a-z0-9-]+\.png)$/.exec(url);
  return tool ? resolve(toolImages, tool[1], tool[2]) : previewImages.get(url);
}

export default defineConfig({
  base: '/static/react/neko-chat/',
  plugins: [
    react(),
    {
      name: 'neko-chat-preview-images',
      apply: 'serve',
      configureServer({ config, middlewares }) {
        middlewares.use((req, _res, next) => {
          const file = previewFile(req.url?.split('?', 1)[0] ?? '');
          if (file && (req.method === 'GET' || req.method === 'HEAD')) {
            // Keep Vite's own file checks, content type and cache handling.
            const pathname = pathToFileURL(file).pathname.replace(/^\/(?=[A-Za-z]:\/)/, '');
            req.url = config.base + '@fs/' + pathname;
          }
          next();
        });
      },
    },
  ],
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
      cssFileName: 'neko-chat-window',
      formats: ['iife', 'es'],
      fileName: (format) => `neko-chat-window.${format}.js`,
    },
    outDir: '../../static/react/neko-chat',
    emptyOutDir: true,
    rolldownOptions: {
      output: {
        intro: 'var process = (typeof globalThis !== "undefined" && globalThis.process) ? globalThis.process : { env: { NODE_ENV: "production" } };',
        assetFileNames: asset => asset.names.includes('neko-chat-window.css')
          ? 'neko-chat-window.css'
          : 'assets/[name]-[hash][extname]',
      },
    },
  },
  server: {
    host: '0.0.0.0',
    port: 5174,
    fs: {
      // Limit the dev server to chat dependencies even in a root npm workspace.
      allow: [
        fileURLToPath(new URL('.', import.meta.url)),
        fileURLToPath(new URL('../shared/plugin-motifs', import.meta.url)),
        fileURLToPath(new URL('../shared-contracts', import.meta.url)),
        fileURLToPath(new URL('../../node_modules', import.meta.url)),
        resolve(staticDir, 'css/neko-ui.css'),
        resolve(staticDir, 'avatar/avatar-ui-icons.js'),
        resolve(staticDir, 'assets/ui/refract-day.webp'),
        toolImages,
        ...Array.from(previewImages.values()),
      ],
    },
  },
});
