'use strict';

// The product memory browser reads one fictional line. Its save request also
// terminates here, within the lifetime of this lesson's iframe.
const fs = require('node:fs');
const path = require('node:path');
const {lang,name,copy,photo,strings} = require('./memory-copy.cjs');
const root = path.resolve(__dirname, '../..');
const read = name => fs.readFileSync(path.join(root, name), 'utf8');
const asset = (name, type) => 'data:' + type + ';base64,' +
  fs.readFileSync(path.join(root, 'static', name)).toString('base64');
const inline = source => '<script>\n' + source.replace(/<\/script/gi, '<\\/script') + '\n</script>';

function isolate(strings, {name, before:original, after:revision, memo}) {
  const practice = [
    ['system', strings.memory.previousMemo.trimEnd()+' '+memo],
    ['human', original]
  ].map(([type, content]) => ({type, data: {type, content, additional_kwargs: {}, response_metadata: {}},
    metadata: {recent_memory_time: String(Date.now())}}));
  const fixtures = {
    '/api/storage/location/bootstrap': {
      current_root: '/study', recommended_root: '/study', legacy_sources: [],
      selection_required: false, migration_pending: false, recovery_required: false, blocking_reason: ''
    },
    '/api/memory/recent_files': {files: ['recent_' + name + '.json']},
    '/api/characters/current_catgirl': {current_catgirl: name},
    '/api/characters/card-metas': {metas: {[name]: {origin: 'self'}}},
    '/api/characters/card-faces': {faces: {}},
    '/api/memory/recent_file': {content: JSON.stringify(practice), fingerprint: 'practice', identity_token: 'demo'},
    '/api/memory/review_config': {enabled: false},
    '/api/memory/powerful_memory_config': {enabled: false},
    '/api/memory/insight_characters': {characters: []},
    ['/api/memory/overview/' + name]: {success: true, imprint: {stats: {companion_days:7, total_messages:1}}, profile: {}, character_name: name},
    ['/api/memory/star_map/' + name]: {success: true, clusters: [], points: []},
    ['/api/memory/snapshots/' + name]: {success: true, snapshots: []}
  };
  for (const key of ['localStorage', 'sessionStorage']) {
    Object.defineProperty(window, key, {value: {
      length: 0, key: () => null, getItem: k => k === 'neko.memory.switchSound' ? 'off' : null,
      setItem() {}, removeItem() {}, clear() {}
    }});
  }
  Object.defineProperty(window, 'BroadcastChannel', {value: undefined});
  window.fetch = async (input, init) => {
    const key = decodeURIComponent(String(input).split('?')[0]);
    if ((init?.method || 'GET') === 'GET' && Object.hasOwn(fixtures, key)) {
      return Response.json(fixtures[key]);
    }
    if (key === '/api/memory/recent_file/save' && init?.method === 'POST') {
      const body = JSON.parse(init.body);
      const file = fixtures['/api/memory/recent_file'];
      if (body.filename === 'recent_' + name + '.json' &&
          body.fingerprint === file.fingerprint && body.identity_token === file.identity_token &&
          !body.clear_dialogue && body.chat?.length === 2 &&
          body.chat[1].role === 'human' && body.chat[1].text === revision) {
        practice[1].data.content = revision;
        file.content = JSON.stringify(practice);
        file.fingerprint = 'practice-saved';
        return Response.json({success:true, fingerprint:file.fingerprint,
          identity_token:file.identity_token, need_refresh:false});
      }
    }
    return Response.json({success:false}, {status:403});
  };
  window.t = (key, data) => {
    const fallback = typeof data === 'string' ? data : (data?.defaultValue ?? key);
    const pattern = key.split('.').reduce((el,k) => el?.[k], strings) ?? fallback;
    return typeof pattern === 'string' ? pattern.replace(/\{\{(\w+)\}\}/g,(m,k) => data?.[k] ?? m) : fallback;
  };
  document.addEventListener('DOMContentLoaded', () => {
    for (const [suffix,attr] of [['',''],['-aria','aria-label'],['-title','title'],['-placeholder','placeholder']]) {
      const key = 'data-i18n'+suffix;
      for (const el of document.querySelectorAll('['+key+']')) {
        if(attr) el.setAttribute(attr, window.t(el.getAttribute(key),el.getAttribute(attr)));
        else if (!el.children.length) el.textContent = window.t(el.dataset.i18n, el.textContent);
      }
    }
  });
}

function memoryDocument(additionalFixture='') {
  const init = inline('(' + isolate.toString() + ')(' + JSON.stringify(strings) + ',' +
    JSON.stringify({name,before:copy.before,after:copy.after,memo:copy.memo}) + ');');
  const css = ['neko-ui','window_controls','neko-page','memory_browser',
    'memory_browser_imprint','memory_browser_profile','memory_browser_recent',
    'memory_browser_history','memory_browser_sheet','memory_browser_panels']
    .map(name => read('static/css/' + name + '.css')).join('\n')
    .replaceAll('../assets/ui/refract-day.webp', asset('assets/ui/refract-day.webp','image/webp'))
    .replaceAll('../assets/memory-nebula.svg', asset('assets/memory-nebula.svg','image/svg+xml'))
    .replace('url("../react/neko-chat/assets/Yozai-Medium.ttf") format("truetype")', 'local("Yozai"), local("悠哉字体")');
  const csp = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; img-src data:; font-src data:; form-action \'none\'">';
  const scripts = ['avatar/avatar-ui-icons','neko-ui','js/window_controls',
    'js/memory_browser/row-transitions','js/memory_browser/sheet','js/memory_browser/toggle-settings',
    'js/memory_browser/tutorial-settings','js/memory_browser/import-form','js/memory_browser',
    'js/memory_browser_star_map','js/memory_browser_imprint']
    .map(name => inline(read('static/' + name + '.js'))).join('\n');
  const doc = read('templates/memory_browser.html')
    .replace('<html lang="zh-CN">','<html lang="'+lang+'">')
    .replace(/\{%.*?%\}/g, '')
    .replace(/<link[^>]+>/g, '')
    .replace(/<script[^>]*src=[^>]+><\/script>/g, '')
    .replace(/<!-- 初始化 -->[\s\S]*?<\/script>/, '')
    .replace('</head>', () => csp + init + '<style>' + css + '</style>' + additionalFixture + '</head>')
    .replace('</body>', () => scripts + '</body>');
  return doc;
}
function bundleMemory() {
  return inline('(() => { const memoryDocument = ' + JSON.stringify(memoryDocument()) + ';\n'
    + 'const photo = window.weekPhoto = ' + JSON.stringify(photo) + ';\n'
    + read('experiments/yui-week/memory.js') + '\n})();');
}
bundleMemory.document = memoryDocument;
module.exports = bundleMemory;
