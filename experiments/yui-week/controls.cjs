'use strict';

// The real floating button factory, Live2D layout, menu, topic controls, CSS and
// icon registry. All assets are embedded for a file:// or an offline browser.
const fs = require('node:fs');
const path = require('node:path');
const {lang, locale, name} = require('./chat-controls-i18n/index.cjs');
const root = path.resolve(__dirname, '../../static');
const read = name => fs.readFileSync(path.join(root, name), 'utf8');
const script = source => '<script>\n' + source.replace(/<\/script/gi, '<\\/script') + '\n</script>';

function style(name) {
    const css = read('css/' + name + '.css').replace(/url\("\.\.\/(assets\/ui\/[\w.-]+\.webp)"\)/g, (_, asset) => {
        const data = fs.readFileSync(path.join(root, asset)).toString('base64');
        return 'url("data:image/webp;base64,' + data + '")';
    });
    return '<style>\n' + css + '\n</style>';
}

module.exports = () => {
    const drag = read('avatar/avatar-ui-drag.js');
    const first = drag.indexOf('window.updateChatModeStyle =');
    const last = drag.indexOf('window.createChatModeToggles =');
    if (first < 0 || last <= first) throw new Error('Home topic factory unavailable');
    const labels = Object.fromEntries(['settings','avatarMenu','buttons','speaker','common','microphone','voiceControl']
        .map(key => [key, locale[key]]));
    labels.subtitle = {settings:locale.subtitle.settings};
    labels.practice = {lang,name};
    labels.theater = {marketEnter: locale.theater.marketEnter};
    const voice = require('./controls-mic.cjs')(read);
    labels.app = {screenSource:locale.app.screenSource};
    const src = fs.readFileSync(path.join(__dirname, 'controls.js'), 'utf8')
        .replace('/* LABELS */ {}', () => JSON.stringify(labels))
        .replace('/* BUTTONS */', () => read('dist/app-shell/neko-avatar-buttons-base.iife.js'))
        .replace('/* LIVE2D */', () => read('live2d/live2d-ui-buttons.js'))
        .replace('/* VOICE */', () => voice.js)
        .replace('/* TOPICS */', () => drag.slice(first, last))
        .replace('/* MENU */', () => ['', '-app', '-power', '-hotkeys']
            .map(suffix => read('avatar/avatar-ui-menu' + suffix + '.js')).join('\n;\n'));
    return [
        ...['neko-ui','neko-avatar-menu','neko-avatar-menu-app'].map(style),
        script('if (!window.NekoIcons) {\n' + read('avatar/avatar-ui-icons.js') + '\n}'),
        script('if (!window.NekoUI) {\n' + read('neko-ui.js') + '\n}'),
        '<style>' + voice.css + '</style>',
        script(src)
    ].join('\n');
};
