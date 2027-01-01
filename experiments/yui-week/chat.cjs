'use strict';

// Bundle the production chat entry point into a separate, offline document.
const fs = require('node:fs');
const path = require('node:path');
const {lang, locale, name, practice} = require('./chat-controls-i18n/index.cjs');
const base = path.resolve(__dirname, '../../static');
const read = name => fs.readFileSync(path.join(base, name), 'utf8');
const data = name => 'data:image/' + path.extname(name).slice(1) + ';base64,' +
  fs.readFileSync(path.join(base, name)).toString('base64');
const inline = js => '<script>\n' + js.replace(/<\/script/gi, '<\\/script') + '\n</script>';

function frame() {
  const strings = Object.fromEntries(['chat','agent','browserPairing','common','instanceAccess','music',
    'proactiveCard','subtitle','theater','workNote'].map(key => [key,locale[key]]));
  const ui = read('css/neko-ui.css').replaceAll('../assets/ui/refract-day.webp', data('assets/ui/refract-day.webp'));
  // The lesson uses the system font preset and plain text. Omit custom webfonts.
  const css = read('react/neko-chat/neko-chat-window.css')
    .replace(/@font-face\s*\{[^}]+\}/g, '')
    .replaceAll('/static/assets/neko-idle/chat-minimized-yarn-ball-body.png',
      data('assets/neko-idle/chat-minimized-yarn-ball-body.png'));
  const component = read('react/neko-chat/neko-chat-window.iife.js')
    .replaceAll('/static/icons/chat_icon.png', data('icons/chat_icon.png'));
  return `<!doctype html><html lang="${lang}" data-neko-chat-font-preset="system"><head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; connect-src 'none'; form-action 'none'">
<style>${ui}\n${css}
html,body{background:transparent!important}
:root{--compact-surface-left:130px;--compact-surface-top:519px;--compact-surface-width:500px}
.compact-chat-surface-shell{position:fixed;left:var(--compact-surface-left);top:var(--compact-surface-top);margin:0}
.compact-chat-choice-anchor .composer-choice-option-text{white-space:normal;overflow-wrap:anywhere}
/* On the first exercise React restores a draft after its empty first render.
   Apply that initial state immediately, before showing the input and send paw. */
html[data-lesson-prefill] :is(.compact-chat-speech,.compact-input-tool-plus,.compact-input-tool-toggle,.compact-input-tool-toggle *){
  transition:none!important
}
html[data-lesson-prefill] .compact-chat-speech{visibility:hidden}
</style></head><body><div id="react-chat-window-root"></div>
${inline(`
for (const key of ['localStorage', 'sessionStorage']) {
  Object.defineProperty(window, key, { value: {
    length: 0, key: () => null, getItem: () => null, setItem() {}, removeItem() {}, clear() {}
  } });
}
for (const key of ['indexedDB','BroadcastChannel']) Object.defineProperty(window,key,{value:undefined});
window.i18next = {language:document.documentElement.lang};
window.__NEKO_MULTI_WINDOW__ = true;
const strings = ${JSON.stringify(strings)};
window.t = (key, options) => {
  const value = key.split('.').reduce((node,name) => node?.[name],strings);
  if (typeof value !== 'string') return typeof options === 'string' ? options : options?.defaultValue ?? key;
  return value.replace(/\\{\\{(\\w+)\\}\\}/g, (all,k) => options?.[k] ?? all);
};
`)}
${inline(read('avatar/avatar-ui-icons.js'))}
${inline(component)}
</body></html>`;
}

function bundleChat() {
  const setup = fs.readFileSync(path.join(__dirname, 'chat.js'), 'utf8');
  return inline('(() => { const chatDocument = ' + JSON.stringify(frame()) + ';\n' +
    'const practice = ' + JSON.stringify({...practice,name}) + ';\n' + setup + '\n})();');
}

bundleChat.frame = frame;
module.exports = bundleChat;
