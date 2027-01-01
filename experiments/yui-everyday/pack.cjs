'use strict';

// Offline review package. No files outside of the model manifest or the six
// rendering scripts are implicitly copied into the playable.
const fs = require('node:fs');
const path = require('node:path');

const root = path.resolve(__dirname, '../..');
const modelRoot = require('./paths.cjs').model;
const faceRoot = path.resolve(root, 'static/live2d/face');
const manifest = 'yui-lolita.model3.json';

function modelFiles() {
  const refs = JSON.parse(fs.readFileSync(path.join(modelRoot, manifest), 'utf8')).FileReferences;
  const filenames = new Set([
    manifest, refs.Moc, ...refs.Textures, refs.Physics, refs.DisplayInfo,
    ...refs.Expressions.map(entry => entry.File),
    ...Object.values(refs.Motions).flat().map(entry => entry.File),
  ]);
  const resources = {};
  for (const file of filenames) {
    const type = { '.json': 'application/json', '.png': 'image/png', '.moc3': 'application/octet-stream' }[path.extname(file)];
    if (!type || !/^[A-Za-z0-9._/-]+$/.test(file) || file.startsWith('/') || file.split('/').includes('..')) {
      throw new Error('Unexpected Yui model reference: ' + file);
    }
    resources[file] = [type, fs.readFileSync(path.join(modelRoot, file)).toString('base64')];
  }
  return resources;
}

// This function runs inside the exported page. Keep a single URL for each
// texture so that PIXI's texture cache works even after a scene restarts.
function installModel(files) {
  const urls = new Map();
  function asset(input) {
    if (input instanceof Request) input = input.url;
    const raw = String(input);
    if (/^(?:data|blob):/i.test(raw)) return null;
    let file;
    try {
      const url = new URL(raw, location.href);
      if (url.origin !== location.origin) return null;
      const pathname = decodeURIComponent(url.pathname);
      // On Windows a file URL can include a drive letter before /static.
      const prefix = '/static/yui-lolita/';
      const i = pathname.lastIndexOf(prefix);
      file = i >= 0 ? pathname.slice(i + prefix.length) :
        decodeURIComponent(raw.split(/[?#]/)[0]).replace(/^(?:\.\/)+/, '');
    } catch {
      return null;
    }
    if (!Object.hasOwn(files, file)) return null;
    if (!urls.has(file)) {
      const [type, encoded] = files[file];
      const raw = atob(encoded);
      const bytes = new Uint8Array(raw.length);
      for (let i = 0; i < raw.length; ++i) bytes[i] = raw.charCodeAt(i);
      urls.set(file, URL.createObjectURL(new Blob([bytes], { type })));
      files[file] = null;
    }
    return urls.get(file);
  }

  // Cubism loads the manifest through XHR. Keep browser-native response types,
  // aborts, events, and array buffers by pointing the request at the local blob.
  const open = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function(method, url, ...args) {
    const local = /^GET$/i.test(method) && asset(url);
    return open.call(this, method, local || url, ...args);
  };
  // NekoAdapter reads the parameter table, physics, expressions and motions.
  const fetch = window.fetch.bind(window);
  window.fetch = function(input, init) {
    const method = init?.method ?? input?.method ?? 'GET';
    const local = /^GET$/i.test(method) && asset(input);
    if (!local) return fetch(input, init);
    if (input instanceof Request) return fetch(new Request(local, input), init);
    return fetch(local, init);
  };
  // PIXI loads its textures through Image rather than XHR. Resolve at the
  // Live2D model boundary so unrelated image elements need no global patch.
  const settings = PIXI.live2d.ModelSettings.prototype;
  const resolve = settings.resolveURL;
  settings.resolveURL = function(file) {
    const url = resolve.call(this, file);
    return asset(url) || url;
  };
}

function bundle(html = fs.readFileSync(path.join(__dirname, 'index.html'), 'utf8'), { app = false } = {}) {
  const slot = '<!--BUNDLE-->';
  if (!html.includes(slot) || html.indexOf(slot) !== html.lastIndexOf(slot)) {
    throw new Error('Expected exactly one ' + slot + ' in index.html');
  }
  // A film can be rendered faster or slower than real time. Inject a clock
  // and a seeded random stream only into this copy of the face engine. PIXI,
  // page widgets and the browser keep their own clocks and randomness.
  const face = fs.readFileSync(path.join(faceRoot, 'neko-face.js'), 'utf8');
  const adapter = fs.readFileSync(path.join(faceRoot, 'neko-face-adapter.js'), 'utf8');
  const libraries = ['live2dcubismcore.min.js', 'live2d.min.js', 'pixi.min.js', 'index.min.js'];
  const scripts = app ? [] : libraries
    .map(name => path.join(root, 'static/libs', name))
    .map(file => fs.readFileSync(file, 'utf8').replace(/^\s*\/\/# sourceMappingURL=.*$/gm, ''));
  scripts.push(
    'window.yuiFaceClass = function(performance, Math, window = {}) {\n' +
    face + '\nreturn window.NekoFace;\n};\n' +
    'window.NekoFace = window.yuiFaceClass(window.performance, Math);',
    // Keep the adapter's calibration cache in this page only.
    '(function(localStorage) {\n' + adapter + '\n})({' +
    'cache:new Map(),getItem(k){return this.cache.get(k)},setItem(k,v){this.cache.set(k,v)}});'
  );
  if (!app) scripts.push('(' + installModel.toString() + ')(' + JSON.stringify(modelFiles()) + ');');
  const body = scripts.map(code =>
    '<script>\n' + code.replace(/<\/script/gi, '<\\/script') + '\n</script>'
  ).join('\n');
  // Desktop and web both serve the original model at the URL used by rig.js.
  const shared = app ? libraries.map(f => '<script src="/static/libs/' + f + '"></script>\n').join('') : '';
  return html.replace(slot, () => shared + body);
}

module.exports = { bundle };
