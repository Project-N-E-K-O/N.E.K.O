import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createServer as createHttpServer } from 'node:http';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createServer } from 'vite';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const repo = resolve(root, '../..');
const vite = await createServer({
  root,
  appType: 'custom',
  server: { middlewareMode: true, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true, include: [] },
});
const http = createHttpServer(vite.middlewares);
try {
  await new Promise((ok, fail) => {
    http.once('error', fail);
    http.listen(0, '127.0.0.1', ok);
  });
  const origin = 'http://127.0.0.1:' + http.address().port;
  for (const url of ['/static/icons/chat_icon.png', '/static/assets/neko-idle/chat-minimized-yarn-ball-body.png']) {
    const response = await fetch(origin + url + '?v=fixture');
    assert.equal(response.status, 200, url);
    assert.match(response.headers.get('content-type'), /^image\/png/);
    assert.ok(Buffer.from(await response.arrayBuffer()).equals(readFileSync(resolve(repo, '.' + url))), url);
    const head = await fetch(origin + url, { method: 'HEAD' });
    assert.equal(head.status, 200, url);
    assert.equal(await head.text(), '');
  }
  assert.equal((await fetch(origin + '/static/icons/chat_picture.png')).status, 404);
  assert.equal((await fetch(origin + '/static/icons/chat_icon.png', { method: 'POST' })).status, 404);
  assert.equal(vite.config.server.fs.strict, true);
  const allow = vite.config.server.fs.allow.map(dir => resolve(dir));
  assert.ok(!allow.includes(repo) && !allow.includes(resolve(repo, 'static')));
} finally {
  http.closeAllConnections();
  if (http.listening) await new Promise(ok => http.close(ok));
  await vite.close();
}
